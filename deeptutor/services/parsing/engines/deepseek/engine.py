"""Native Office text / page recognition through the exportable tools API.

The Files API intentionally cannot export its parse result. Never substitute a
chat model's retelling for source text. Credentials stay out of artifacts and
signatures; choosing this engine is the only authorization to call it.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import io
import json
from pathlib import Path
import re
import zipfile

import httpx

from deeptutor.services.config import runtime_settings as rs
from deeptutor.services.parsing.base import ReadinessReport
from deeptutor.services.parsing.signature import ParserSignature
from deeptutor.services.parsing.types import ParserError

ENDPOINT = "https://api.deepseek.com/v1/tools/ocr"
PURPOSES = {"text_recognition", "rich_layout_recognition"}
MAX_BYTES = 100 * 1024 * 1024
# Legacy binary PPT cannot provide a reliable hidden-slide mapping locally.
FORMATS = frozenset({".pdf", ".pptx", ".docx", ".png", ".jpg", ".jpeg", ".webp"})
_REGION = re.compile(r"<｜ref｜>(.*?)<｜/ref｜><｜box｜>(.*?)<｜/box｜>", re.S)


@dataclass(frozen=True)
class DeepSeekConfig:
    api_token: str = field(default="", repr=False)
    purpose: str = "text_recognition"
    mode: str = "cloud"

    @property
    def model_version(self):
        return self.purpose


def resolve_config_readonly() -> DeepSeekConfig:
    path = rs.get_runtime_settings_service().path_for(rs.DOCUMENT_PARSING_SETTINGS_NAME)
    raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    settings = (raw.get("engines") or {}).get("deepseek") or {}
    purpose = settings.get("purpose", "text_recognition")
    if purpose not in PURPOSES:
        raise ParserError("DeepSeek 文档识别模式无效，请重新保存设置。")
    return DeepSeekConfig(api_token=str(settings.get("api_token") or "").strip(), purpose=purpose)


def prepare_upload(source: Path) -> tuple[bytes, int | None]:
    if source.stat().st_size > MAX_BYTES:
        raise ParserError("DeepSeek 文档大小不能超过 100 MiB，请拆分后重试。")
    data = source.read_bytes()
    expected = None
    if source.suffix.lower() == ".pdf":
        import pymupdf

        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass:
                raise ParserError("请先解除 PDF 密码保护。")
            expected = len(doc)
    elif source.suffix.lower() == ".pptx":
        from deeptutor.utils.document_images import pptx_ordered_slide_names

        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 256 * 1024 * 1024:
                raise ParserError("PPTX 解压后过大，请拆分后重试。")
            slides = pptx_ordered_slide_names(archive)
            if not slides or any(name is None for name in slides):
                raise ParserError("无法核对 PPTX 原始页序，请转换为 PDF 后重试。")
            expected = len(slides)
            # Work only on an in-memory copy. No slide or embedded object is
            # removed, and the original's hidden-page state remains untouched.
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
                for info in archive.infolist():
                    content = archive.read(info)
                    if info.filename in slides:
                        content = re.sub(
                            rb"(<(?:[\w.-]+:)?sld\b[^>]*\bshow\s*=\s*[\x22\x27])(?:0|false)([\x22\x27])",
                            rb"\g<1>1\2",
                            content,
                            count=1,
                        )
                    target.writestr(info, content)
            data = out.getvalue()
    elif source.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
        expected = 1
    if len(data) > MAX_BYTES or (expected is not None and expected > 1000):
        raise ParserError("DeepSeek 每次最多处理 100 MiB、1000 页，请拆分后重试。")
    return data, expected


def result_blocks(payload: dict, *, expected: int | None, pptx: bool) -> list[dict]:
    pages = payload.get("pages")
    if (
        not isinstance(pages, list)
        or not pages
        or len(pages) > 1000
        or type(payload.get("page_count")) is not int
        or payload["page_count"] != len(pages)
    ):
        raise ParserError("DeepSeek 返回的页数无效，未采用这次结果。")
    if expected is not None and len(pages) != expected:
        raise ParserError("DeepSeek 返回页数与原件不一致，未采用结果，避免页码错位。")
    if any(not isinstance(p, dict) or type(p.get("index")) is not int for p in pages) or sorted(
        p["index"] for p in pages
    ) != list(range(len(pages))):
        raise ParserError("DeepSeek 返回页序不完整，未采用这次结果。")
    blocks = []
    for page in sorted(pages, key=lambda p: p["index"]):
        if page.get("finish_reason") != "stop":
            raise ParserError(
                f"DeepSeek 第 {page['index'] + 1} 页输出未完成，请单页重试或使用视觉补读。"
            )
        text = page.get("text")
        if not isinstance(text, str):
            raise ParserError("DeepSeek 返回的正文格式无效。")
        # Do not silently fix LaTeX controls or delete inequalities as HTML.
        if any(ord(c) < 32 and c not in "\n\r\t" for c in text):
            raise ParserError(
                f"DeepSeek 第 {page['index'] + 1} 页含损坏的公式控制字符，请使用视觉补读。"
            )
        locator = {"slide_idx" if pptx else "page_idx": page["index"]}
        regions = list(_REGION.finditer(text))
        if not regions:
            blocks.append(
                {"type": "text" if text.strip() else "page_quality", "text": text, **locator}
            )
            continue
        prefix = text[: regions[0].start()].strip()
        if prefix:
            blocks.append({"type": "text", "text": prefix, **locator})
        for index, region in enumerate(regions):
            content = text[
                region.end() : regions[index + 1].start() if index + 1 < len(regions) else len(text)
            ].strip()
            kind = region[1].strip().lower()
            row = {
                "type": "image"
                if kind in {"image", "figure"}
                else "equation"
                if kind in {"equation", "formula"}
                else "text",
                "text": content,
                **locator,
            }
            if row["type"] == "image":
                row["image_caption"] = [content] if content else []
                # The API gives coordinates, not image bytes. This unresolved
                # image block remains visible to quality/vision fallback.
            try:
                box = json.loads(region[2])[0]
                if len(box) == 4 and all(type(n) in (int, float) and 0 <= n <= 1000 for n in box):
                    row["bbox"] = [n / 1000 for n in box]
            except (ValueError, TypeError, IndexError):
                pass
            blocks.append(row)
    return blocks


class DeepSeekParser:
    name = "deepseek"
    needs_local_models = False

    @classmethod
    def is_available(cls):
        return True

    resolve_config = staticmethod(resolve_config_readonly)
    resolve_config_readonly = staticmethod(resolve_config_readonly)

    def resolve_config_override(self, request):
        config = resolve_config_readonly()
        if isinstance(request, DeepSeekConfig):
            return request
        if request.get("engine") != self.name or request.get("model_version") not in PURPOSES:
            raise ParserError("DeepSeek 文档识别策略无效。")
        return replace(config, purpose=request["model_version"])

    def supported_formats(self):
        return FORMATS

    def signature(self, config):
        return ParserSignature.build(
            self.name,
            "export-v1",
            {"purpose": config.purpose, "endpoint": ENDPOINT, "hidden_slides": "include"},
        )

    def is_ready(self, config):
        return ReadinessReport(
            ready=bool(config.api_token),
            reason="" if config.api_token else "not_configured",
            message="" if config.api_token else "请在文档解析设置中填写 DeepSeek API Key。",
        )

    def parse(self, source_path, workdir, *, config, on_output=None):
        source = Path(source_path)
        if source.suffix.lower() not in FORMATS:
            raise ParserError("DeepSeek 当前适配器不支持此格式，请转换为 PDF 或 PPTX。")
        if not config.api_token or config.purpose not in PURPOSES:
            raise ParserError("请先配置 DeepSeek 文档识别密钥和模式。")
        data, expected = prepare_upload(source)
        if on_output:
            on_output("DeepSeek 文档识别中…")
        try:
            with httpx.Client(
                timeout=httpx.Timeout(210, connect=15), follow_redirects=False
            ) as client:
                response = client.post(
                    ENDPOINT,
                    headers={"Authorization": f"Bearer {config.api_token}"},
                    data={"purpose": config.purpose},
                    files={"file": (source.name, data)},
                )
                if response.status_code != 200:
                    explanations = {
                        401: "密钥无效",
                        402: "余额不足",
                        413: "文件过大",
                        429: "请求过多",
                        503: "服务繁忙",
                        504: "识别超时",
                    }
                    raise ParserError(
                        "DeepSeek 文档识别失败："
                        + explanations.get(response.status_code, f"HTTP {response.status_code}")
                        + "。"
                    )
                payload = response.json()
        except (httpx.HTTPError, ValueError):
            raise ParserError("DeepSeek 文档识别连接失败或响应无效，请稍后重试。") from None
        if not isinstance(payload, dict) or "error" in payload:
            raise ParserError("DeepSeek 未完成文档识别，请拆分文件或稍后重试。")
        blocks = result_blocks(payload, expected=expected, pptx=source.suffix.lower() == ".pptx")
        target = Path(workdir)
        target.mkdir(parents=True, exist_ok=True)
        (target / "result_content_list.json").write_text(
            json.dumps(blocks, ensure_ascii=False), encoding="utf-8"
        )
        (target / "result.md").write_text(
            "\n\n".join(b.get("text", "") for b in blocks), encoding="utf-8"
        )
        (target / "deepseek_response.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
