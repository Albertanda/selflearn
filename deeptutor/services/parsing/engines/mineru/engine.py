"""MinerU engine adapter implementing the ``Parser`` protocol.

Thin wrapper over ``parse_pdf_to_workdir`` (local CLI / cloud dispatch). The
readiness gate (``readiness.py``) enforces "no silent model download" before a
local parse runs.

Cloud and local do not have the same file capabilities: the hosted v4 API
accepts PDF and PPTX, while the local CLI path in this fork is exercised only
for PDF. The format check therefore takes the resolved config, not a static
suffix union.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from deeptutor.services.parsing.recognition_contracts import (
    RecognitionContractError,
    validate_engine_request,
)

from ...base import ReadinessReport
from ...signature import ParserSignature
from ...types import ParserError
from .._versions import package_version
from .config import (
    MINERU_MODE_CLOUD,
    MINERU_MODE_LOCAL,
    MinerUConfig,
    resolve_mineru_config,
    resolve_mineru_config_readonly,
)
from .readiness import mineru_readiness

MINERU_ADAPTER_VERSION = "doc-adapter-v1"
MINERU_NORMALIZER_VERSION = "doc-normalize-v1"
MINERU_QUALITY_VERSION = "doc-quality-v2"

CLOUD_FORMATS = frozenset({".pdf", ".pptx"})
LOCAL_FORMATS = frozenset({".pdf"})


class MinerUParser:
    """PDF/cloud-PPTX → multimodal ``content_list`` via CLI or cloud API."""

    name = "mineru"
    needs_local_models = True

    @classmethod
    def is_available(cls) -> bool:
        # MinerU is an external CLI (local) or hosted API (cloud); the adapter
        # has no hard Python import. It is always "available" — readiness gates
        # whether a parse can actually run.
        return True

    def resolve_config(self) -> MinerUConfig:
        return resolve_mineru_config()

    def resolve_config_readonly(self) -> MinerUConfig:
        return resolve_mineru_config_readonly()

    def supported_formats(self) -> frozenset[str]:
        """Historical static capability.

        ParseService always calls :meth:`supported_formats_for` with the
        resolved config. Keeping the static value PDF-only prevents a direct
        old caller from assuming local PPTX support.
        """

        return LOCAL_FORMATS

    def supported_formats_for(self, config: MinerUConfig) -> frozenset[str]:
        return CLOUD_FORMATS if config.is_cloud else LOCAL_FORMATS

    def resolve_config_override(self, override: Any) -> MinerUConfig:
        """Overlay a frozen per-call request onto credential/end-point config.

        An EngineRequest intentionally cannot carry a token, URL or CLI path.
        Those transport details come from the current resolved config; every
        output-affecting field comes from the frozen request. No settings file
        is written.
        """

        base = resolve_mineru_config_readonly()
        if isinstance(override, MinerUConfig):
            return override
        if not isinstance(override, Mapping):
            raise ParserError("MinerU per-call config must be a validated request")
        try:
            request = validate_engine_request(dict(override))
        except RecognitionContractError as exc:
            raise ParserError(f"Invalid MinerU recognition request: {exc}") from exc
        if request["engine"] != "mineru":
            raise ParserError("The frozen recognition request is not for MinerU.")
        backend = request["backend_mode"]
        if backend not in {MINERU_MODE_CLOUD, MINERU_MODE_LOCAL}:
            raise ParserError("MinerU requires a cloud or local backend mode.")
        model_version = request["model_version"] or base.model_version
        resolved = replace(
            base,
            mode=backend,
            model_version=model_version,
            language=request["language"],
            is_ocr=request["is_ocr"],
            enable_formula=request["enable_formula"],
            enable_table=request["enable_table"],
        )
        if request["parser_signature"] != self.signature(resolved).hash():
            raise ParserError("The frozen recognition configuration has changed.")
        expected_versions = {
            "adapter_version": MINERU_ADAPTER_VERSION,
            "normalizer_version": MINERU_NORMALIZER_VERSION,
            "quality_version": MINERU_QUALITY_VERSION,
        }
        if any(request[key] != value for key, value in expected_versions.items()):
            raise ParserError("The frozen recognition strategy is no longer supported.")
        return resolved

    def signature(self, config: MinerUConfig) -> ParserSignature:
        version = f"cloud:{config.api_base_url}" if config.is_cloud else package_version("mineru")
        return ParserSignature.build(
            "mineru",
            version,
            {
                "mode": config.mode,
                "model_version": config.model_version,
                "language": config.language,
                "enable_formula": config.enable_formula,
                "enable_table": config.enable_table,
                "is_ocr": config.is_ocr,
                "adapter_version": MINERU_ADAPTER_VERSION,
                "normalizer_version": MINERU_NORMALIZER_VERSION,
                "quality_version": MINERU_QUALITY_VERSION,
            },
        )

    def is_ready(self, config: MinerUConfig) -> ReadinessReport:
        return mineru_readiness(config)

    def parse(
        self,
        source_path: Path,
        workdir: Path,
        *,
        config: MinerUConfig,
        on_output: Optional[Callable[[str], None]] = None,
    ) -> None:
        from .backend import parse_pdf_to_workdir

        suffix = Path(source_path).suffix.lower()
        if suffix not in self.supported_formats_for(config):
            raise ParserError(
                f"MinerU {config.mode} mode doesn't support {suffix or 'this'} files."
            )
        # Writes ``<workdir>/<stem>/...`` (markdown + content_list + images);
        # ParseService loads the IR from ``workdir`` afterwards.
        parse_pdf_to_workdir(source_path, workdir, config=config, on_output=on_output)


__all__ = [
    "CLOUD_FORMATS",
    "LOCAL_FORMATS",
    "MINERU_ADAPTER_VERSION",
    "MINERU_NORMALIZER_VERSION",
    "MINERU_QUALITY_VERSION",
    "MinerUParser",
]
