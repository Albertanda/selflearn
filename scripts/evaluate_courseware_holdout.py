"""Reproduce the local courseware OCR experiment, without cloud calls or gold inputs."""

from __future__ import annotations

import argparse
import faulthandler
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import time


def digest(data):
    return hashlib.sha256(data).hexdigest()


def save(path, value):
    temporary = path.with_suffix(".pending")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def render(pdf_root, out):
    from PIL import Image
    import pymupdf

    from deeptutor.subjects.document_visual import _pdf_page_png

    rows = []
    for pdf in sorted(pdf_root.glob("*.pdf")):
        sha = digest(pdf.read_bytes())
        with pymupdf.open(pdf) as doc:
            for n in range(1, len(doc) + 1):
                image, width, height = _pdf_page_png(pdf, page=n, bbox=None)
                key = f"{pdf.stem}-{n}"
                suffix = Image.open(io.BytesIO(image)).format.lower()
                name = f"{key}.{suffix}"
                (out / name).write_bytes(image)
                rows.append(
                    dict(
                        id=key,
                        deck=pdf.stem,
                        source_page=n,
                        source_sha256=sha,
                        filename=name,
                        image_sha256=digest(image),
                        width=width,
                        height=height,
                    )
                )
    if not rows:
        raise ValueError("No PDF input")
    save(out / "pages.json", rows)


def decode(args):
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    engines = {}
    if args.backend == "paddle":
        import paddle
        import paddleocr
        from paddleocr import PaddleOCRVL
        import paddlex

        roots = [args.models / "PP-DocLayoutV3", args.models / "PaddleOCR-VL-1.6"]
        engines = dict(
            paddle=paddle.__version__,
            paddleocr=paddleocr.__version__,
            paddlex=paddlex.__version__,
            device=args.device,
            pipeline_version="v1.6",
            max_new_tokens_per_block=args.max_new_tokens,
            use_chart_recognition=True,
            use_ocr_for_image_block=True,
            layout_sha256=digest((roots[0] / "inference.pdiparams").read_bytes()),
            vl_sha256=file_digest(roots[1] / "model.safetensors"),
        )
        pipe = PaddleOCRVL(
            pipeline_version="v1.6",
            device=args.device,
            use_layout_detection=True,
            layout_detection_model_dir=str(roots[0]),
            vl_rec_model_dir=str(roots[1]),
            use_chart_recognition=True,
            use_ocr_for_image_block=True,
            use_queues=False,
        )
    else:
        engines = dict(
            engine=subprocess.check_output([args.tesseract, "--version"], text=True).splitlines()[
                0
            ],
            languages="eng+chi_sim",
        )
    checkpoint = args.out / "receipts.json"
    results = []
    by_id = {item["id"]: item for item in manifest}
    if len(by_id) != len(manifest):
        raise ValueError("non-unique physical page identities")
    if checkpoint.is_file():
        saved = json.loads(checkpoint.read_bytes())
        if saved["engine"] != engines:
            raise ValueError("model or configuration changed")
        for row in saved["pages"]:
            source = by_id.get(row["id"])
            if not source or any(row.get(k) != v for k, v in source.items()):
                raise ValueError("saved OCR refers to changed page")
            if digest(row["text"].encode()) != row["text_sha256"]:
                raise ValueError("damaged saved transcription")
            if args.backend == "paddle":
                layout = args.out / f"{row['id']}-layout.json"
                if not layout.is_file() or (
                    row.get("layout_sha256") and file_digest(layout) != row["layout_sha256"]
                ):
                    raise ValueError("missing or changed layout receipt")
            results.append(row)
    completed = {r["id"] for r in results}
    if len(completed) != len(results):
        raise ValueError("duplicate receipt")
    for item in manifest:
        path = args.manifest.parent / item["filename"]
        if not path.resolve().is_relative_to(args.manifest.parent.resolve()):
            raise ValueError("invalid image reference")
        if digest(path.read_bytes()) != item["image_sha256"]:
            raise ValueError("changed image")
        if item["id"] in completed:
            continue
        start = time.monotonic()
        if args.backend == "tesseract":
            text = subprocess.check_output(
                [args.tesseract, str(path), "stdout", "-l", "eng+chi_sim", "--psm", "3"],
                text=True,
                timeout=100,
                stderr=subprocess.PIPE,
            )
        else:
            if args.device.startswith("gpu"):
                paddle.device.cuda.reset_max_memory_allocated()
            print(f"Reading {item['id']}", flush=True)
            faulthandler.dump_traceback_later(75, repeat=True)
            try:
                chunks = list(pipe.predict(str(path), max_new_tokens=args.max_new_tokens))
            finally:
                faulthandler.cancel_dump_traceback_later()
            if len(chunks) != 1:
                raise ValueError("expected one result per source image")
            result = chunks[0]
            text = result.markdown["markdown_texts"]
            result.save_to_json(str(args.out / f"{item['id']}-layout.json"))
        receipt = dict(
            **item,
            text=text,
            seconds=round(time.monotonic() - start, 3),
            text_sha256=digest(text.encode("utf-8")),
        )
        if args.backend == "paddle" and args.device.startswith("gpu"):
            receipt["paddle_peak_allocated_bytes"] = int(paddle.device.cuda.max_memory_allocated())
        if args.backend == "paddle":
            receipt["layout_sha256"] = file_digest(args.out / f"{item['id']}-layout.json")
        results.append(receipt)
        save(args.out / "receipts.json", dict(engine=engines, pages=results))
        print(item["id"], len(text), receipt["seconds"], flush=True)


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    renderer = sub.add_parser("pixels")
    renderer.add_argument("pdf_root", type=Path)
    renderer.add_argument("out", type=Path)
    run = sub.add_parser("read")
    run.add_argument("--backend", choices=("paddle", "tesseract"), required=True)
    run.add_argument("--manifest", type=Path, required=True)
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--models", type=Path)
    run.add_argument("--device", default="gpu:0")
    run.add_argument("--tesseract", default="tesseract")
    run.add_argument(
        "--max-new-tokens", type=int, default=512, help="Maximum new tokens per layout block"
    )
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.mode == "pixels":
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        render(args.pdf_root, args.out)
    else:
        if args.backend == "paddle" and not args.models:
            parser.error("Paddle requires local --models")
        if args.max_new_tokens < 1:
            parser.error("positive decoding budget required")
        decode(args)


if __name__ == "__main__":
    main()
