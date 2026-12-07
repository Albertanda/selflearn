"""Local subprocess entry point for the optional, separately installed Paddle runtime."""

import json
from pathlib import Path
import sys


def main():
    tool, model, device, chart_runtime = sys.argv[1:]
    if tool == "chart_table" and chart_runtime:
        sys.path.insert(0, chart_runtime)
    inp = {"image": "/job/input/crop.png"}
    if tool == "caption_ocr":
        from paddleocr import DocVLM

        predictor = DocVLM(model_name="PaddleOCR-VL-1.6-0.9B", model_dir=model, device=device)
        inp["query"] = "OCR:"
    elif tool == "chart_table":
        from paddlex import create_predictor

        predictor = create_predictor("PP-Chart2Table", model_dir=model, device=device)
    else:
        raise ValueError("Unknown local task")
    result = next(iter(predictor.predict(inp, batch_size=1, max_new_tokens=768)))
    Path("/job/output/result.json").write_text(
        json.dumps(result["result"], ensure_ascii=False), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
