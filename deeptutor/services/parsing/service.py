"""ParseService — the public entry to the document-parse bridge.

Resolves the active (or requested) engine, computes the content-addressed cache
key, returns a cached :class:`ParsedDocument` on hit, and on miss runs the
engine behind the model-download readiness gate, then caches and returns the IR.
Consumption is pull-based: callers ask for a parse when they need structured
content; nothing is parsed implicitly.

Two additions support the recognition workflow without changing historical
callers:

* ``config_override`` accepts a frozen per-call config (or the validated
  MinerU EngineRequest mapping). It is never written to global settings.
* :meth:`parse_into` writes one result to a caller-owned private directory. It
  does not inspect or publish the global cache, which is how a candidate job
  can intentionally bypass reuse while a normal ``parse`` keeps server-side
  cache semantics.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from deeptutor.services.config.runtime_settings import (
    _DEFAULT_DOCUMENT_PARSING_ENGINE,
    load_document_parsing_settings,
)

from . import cache
from .engines.factory import get_parser
from .types import ParsedDocument, ParserError

logger = logging.getLogger(__name__)


class ParseService:
    """Cache-aware, engine-pluggable document parsing."""

    def __init__(self, cache_root: Optional[Path] = None) -> None:
        self._cache_root_override = Path(cache_root) if cache_root else None

    def _cache_root(self) -> Path:
        if self._cache_root_override is not None:
            return self._cache_root_override
        # Resolve lazily per call so the cache root tracks the active
        # user/workspace (multi-user safety), like get_path_service().
        from deeptutor.services.path_service import get_path_service

        return get_path_service().get_parse_cache_root()

    def active_engine(self) -> str:
        return str(
            load_document_parsing_settings().get("engine") or _DEFAULT_DOCUMENT_PARSING_ENGINE
        )

    @staticmethod
    def _config_for(
        parser: Any,
        config_override: Any,
    ) -> Any:
        if config_override is None:
            return parser.resolve_config()
        resolver = getattr(parser, "resolve_config_override", None)
        if callable(resolver):
            return resolver(config_override)
        # Engines with no output-affecting settings (text-only) may accept an
        # empty override; anything else must use the engine's explicit hook.
        if isinstance(config_override, Mapping) and not config_override:
            return parser.resolve_config()
        return config_override

    @staticmethod
    def _supported_formats(parser: Any, config: Any) -> frozenset[str]:
        hook = getattr(parser, "supported_formats_for", None)
        if callable(hook):
            return frozenset(hook(config))
        return frozenset(parser.supported_formats())

    @staticmethod
    def _check_format(
        source_path: Path,
        engine_name: str,
        supported: frozenset[str],
    ) -> None:
        suffix = source_path.suffix.lower()
        if supported and suffix not in supported:
            raise ParserError(
                f"The '{engine_name}' parsing engine doesn't support {suffix or 'this'} "
                f"files. Choose a different engine in Settings → Document Parsing."
            )

    def _active_engine_readonly(self) -> str:
        from deeptutor.services.config import runtime_settings as rs

        path = rs.get_runtime_settings_service().path_for(rs.DOCUMENT_PARSING_SETTINGS_NAME)
        raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if not isinstance(raw, dict):
            raise ParserError("Document parsing settings must be an object.")
        return str(raw.get("engine") or _DEFAULT_DOCUMENT_PARSING_ENGINE).strip().lower()

    def document_capabilities(self) -> dict[str, Any]:
        """Describe the *actual* resolved backend formats without a parse.

        This is a read-only capability probe: it does not run the CLI, download
        models, call the cloud API or read credentials into the response.
        """

        engine_name = ""
        try:
            engine_name = self._active_engine_readonly()
            parser = get_parser(engine_name)
            readonly = getattr(parser, "resolve_config_readonly", None)
            if callable(readonly):
                config = readonly()
            elif engine_name == "text_only":
                config = {}
            else:
                # A parser without a readonly settings hook must not cause a
                # migration from capability probing. Other callers keep parse().
                raise ParserError("Readonly capabilities are unavailable for this engine.")
            formats = sorted(self._supported_formats(parser, config))
            mode = getattr(config, "mode", None)
            if not isinstance(mode, str):
                mode = "builtin" if engine_name == "text_only" else ""
            return {
                "available": True,
                "engine": engine_name,
                "backend_mode": mode,
                "formats": formats,
            }
        except Exception:
            return {
                "available": False,
                "engine": engine_name,
                "backend_mode": "",
                "formats": [],
            }

    def parse(
        self,
        source_path: str | Path,
        *,
        engine: Optional[str] = None,
        on_output: Optional[Callable[[str], None]] = None,
        config_override: Any = None,
    ) -> ParsedDocument:
        """Parse ``source_path`` with the active (or requested) engine.

        ``config_override`` is a per-call frozen config; it never mutates the
        process settings. Returns a cached result when one exists for the same
        bytes + resolved signature.
        """

        source_path = Path(source_path)
        if not source_path.is_file():
            raise ParserError(f"File to parse not found: {source_path}")

        engine_name = (engine or self.active_engine()).strip().lower()
        parser = get_parser(engine_name)
        config = self._config_for(parser, config_override)
        supported = self._supported_formats(parser, config)
        self._check_format(source_path, engine_name, supported)

        sig = parser.signature(config).hash()
        source_hash = cache.source_hash_from_path(source_path)
        cache_root = self._cache_root()

        hit = cache.lookup(cache_root, source_hash, sig)
        if hit is not None:
            logger.info("Parse cache hit for %s (%s/%s)", source_path.name, engine_name, sig)
            markdown, blocks, asset_dir = cache.load_ir(hit)
            return ParsedDocument(
                markdown=markdown,
                blocks=blocks,
                asset_dir=asset_dir,
                source_hash=source_hash,
                parser_signature=sig,
                engine=engine_name,
                workdir=hit,
            )

        report = parser.is_ready(config)
        if not report.ready:
            raise ParserError(report.message or f"The '{engine_name}' engine is not ready.")

        workdir = cache.reserve(cache_root, source_hash, sig)
        logger.info("Parsing %s with %s (signature %s)", source_path.name, engine_name, sig)
        try:
            parser.parse(source_path, workdir, config=config, on_output=on_output)
            markdown, blocks, asset_dir = cache.load_ir(workdir)
            if not markdown and not blocks:
                raise ParserError(
                    f"The '{engine_name}' engine produced no content for {source_path.name}."
                )
            cache.write_manifest(
                workdir,
                {
                    "engine": engine_name,
                    "signature": sig,
                    "source_hash": source_hash,
                    "source_name": source_path.name,
                    "backend_mode": getattr(config, "mode", None),
                    "model_version": getattr(config, "model_version", None),
                },
            )
            return ParsedDocument(
                markdown=markdown,
                blocks=blocks,
                asset_dir=asset_dir,
                source_hash=source_hash,
                parser_signature=sig,
                engine=engine_name,
                workdir=workdir,
            )
        except Exception:
            cache.cleanup_failed(workdir)
            raise

    def parse_into(
        self,
        source_path: str | Path,
        workdir: str | Path,
        *,
        engine: Optional[str] = None,
        on_output: Optional[Callable[[str], None]] = None,
        config_override: Any = None,
    ) -> ParsedDocument:
        """Parse once into a caller-owned directory, never the global cache.

        The caller is responsible for choosing a fresh private directory and
        for the lifetime of the result. This is the explicit "force local"
        channel for candidate generation: there is no lookup here, and the
        returned directory cannot be mistaken for an adopted revision.
        """

        source_path = Path(source_path)
        if not source_path.is_file():
            raise ParserError(f"File to parse not found: {source_path}")
        target = Path(workdir)
        if target.exists() and not target.is_dir():
            raise ParserError("The private parse path must be an empty directory.")
        if target.is_dir() and any(target.iterdir()):
            raise ParserError("The private parse directory must be empty.")
        target.mkdir(parents=True, exist_ok=True)

        engine_name = (engine or self.active_engine()).strip().lower()
        parser = get_parser(engine_name)
        config = self._config_for(parser, config_override)
        supported = self._supported_formats(parser, config)
        self._check_format(source_path, engine_name, supported)
        report = parser.is_ready(config)
        if not report.ready:
            raise ParserError(report.message or f"The '{engine_name}' engine is not ready.")

        source_hash = cache.source_hash_from_path(source_path)
        sig = parser.signature(config).hash()
        parser.parse(source_path, target, config=config, on_output=on_output)
        markdown, blocks, asset_dir = cache.load_ir(target)
        if not markdown and not blocks:
            raise ParserError(
                f"The '{engine_name}' engine produced no content for {source_path.name}."
            )
        cache.write_manifest(
            target,
            {
                "engine": engine_name,
                "signature": sig,
                "source_hash": source_hash,
                "source_name": source_path.name,
                "private": True,
            },
        )
        return ParsedDocument(
            markdown=markdown,
            blocks=blocks,
            asset_dir=asset_dir,
            source_hash=source_hash,
            parser_signature=sig,
            engine=engine_name,
            workdir=target,
        )


_service: Optional[ParseService] = None


def get_parse_service() -> ParseService:
    """Return the process-wide :class:`ParseService` singleton."""
    global _service
    if _service is None:
        _service = ParseService()
    return _service


__all__ = ["ParseService", "get_parse_service"]
