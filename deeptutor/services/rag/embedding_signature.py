"""Embedding-signature helpers for RAG index version selection."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re
from typing import Any

from deeptutor.services.rag.index_versioning import EmbeddingSignature

logger = logging.getLogger(__name__)


def resolve_unique_index_config(kb_dir: Path, catalog: dict[str, Any]) -> tuple[Path | None, Any | None, str]:
    """Resolve only an unambiguous on-disk index and owner catalog identity."""
    from deeptutor.services.config.provider_runtime import resolve_embedding_runtime_config
    from deeptutor.services.embedding.config import EmbeddingConfig

    root = Path(kb_dir)
    if root.is_symlink() or not root.is_dir():
        return None, None, "index_identity_unavailable"
    versions: list[tuple[Path, dict[str, Any] | None]] = []
    def add(directory: Path, meta_path: Path) -> None:
        if directory.is_symlink() or not directory.is_dir() or meta_path.is_symlink():
            versions.append((directory, None))
            return
        if not (directory / "docstore.json").is_file() or (directory / "docstore.json").is_symlink():
            return
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                meta = None
        except (OSError, ValueError):
            meta = None
        versions.append((directory, meta))

    try:
        children = list(root.iterdir())
        if len(children) > 512:
            return None, None, "index_identity_ambiguous"
        for child in children:
            if re.fullmatch(r"version-\d+", child.name):
                add(child, child / "meta.json")
        nested = root / "index_versions"
        if nested.is_symlink():
            return None, None, "index_identity_ambiguous"
        if nested.is_dir():
            nested_children = list(nested.iterdir())
            if len(nested_children) > 128:
                return None, None, "index_identity_ambiguous"
            for child in nested_children:
                if child.is_symlink():
                    return None, None, "index_identity_ambiguous"
                if child.is_dir():
                    add(child / "llamaindex_storage", child / "meta.json")
        legacy = root / "llamaindex_storage"
        if legacy.exists() or legacy.is_symlink():
            add(legacy, legacy / "meta.json")
    except OSError:
        return None, None, "index_identity_unavailable"
    if len(versions) != 1:
        return None, None, "index_identity_ambiguous" if versions else "no_matching_index"
    directory, meta = versions[0]
    try:
        if meta is None or directory.resolve().parent != root.resolve() and directory.resolve().parent.parent.parent != root.resolve():
            raise ValueError
        expected = EmbeddingSignature(binding=meta["binding"], model=meta["model"], dimension=meta["dimension"], base_url=meta["base_url"], api_version=meta["api_version"])
        if not all(isinstance(x, str) for x in (expected.binding, expected.model, expected.base_url, expected.api_version)) or not expected.binding or not expected.model or not expected.base_url or isinstance(expected.dimension, bool) or not isinstance(expected.dimension, int) or expected.dimension < 1 or meta.get("signature") != expected.hash():
            raise ValueError
    except (KeyError, TypeError, ValueError, OSError):
        return None, None, "index_signature_unavailable"

    profiles = catalog.get("services", {}).get("embedding", {}).get("profiles", [])
    if not isinstance(profiles, list) or len(profiles) > 128:
        return directory, None, "embedding_identity_unavailable"
    matches = []
    for profile in profiles:
        if not isinstance(profile, dict) or not profile.get("id"):
            continue
        models = profile.get("models") or []
        if not isinstance(models, list) or len(models) > 256:
            return directory, None, "embedding_identity_unavailable"
        for model in models:
            if not isinstance(model, dict) or not model.get("id"):
                continue
            isolated = dict(catalog)
            isolated["services"] = dict(catalog.get("services") or {})
            isolated["services"]["embedding"] = {"profiles": [profile], "active_profile_id": profile["id"], "active_model_id": model["id"]}
            try:
                resolved = resolve_embedding_runtime_config(isolated)
                cfg = EmbeddingConfig(model=resolved.model, api_key=resolved.api_key, base_url=resolved.base_url, effective_url=resolved.effective_url, binding=resolved.binding, provider_name=resolved.provider_name, provider_mode=resolved.provider_mode, protocol=resolved.protocol, api_version=resolved.api_version, extra_headers=resolved.extra_headers, dim=resolved.dimension, send_dimensions=resolved.send_dimensions)
                if signature_from_config(cfg) == expected and cfg.effective_url and (cfg.provider_mode == "local" or cfg.api_key):
                    matches.append(cfg)
            except Exception:
                continue
    if len(matches) != 1:
        return directory, None, "embedding_identity_ambiguous" if matches else "embedding_identity_unavailable"
    return directory, matches[0], ""


def signature_from_config(config: Any) -> EmbeddingSignature:
    """Build a stable RAG index signature from an embedding config object."""
    return EmbeddingSignature(
        binding=(getattr(config, "binding", "") or "").strip().lower(),
        model=(getattr(config, "model", "") or "").strip(),
        dimension=int(getattr(config, "dim", 0) or 0),
        base_url=(
            getattr(config, "effective_url", None) or getattr(config, "base_url", None) or ""
        ).strip(),
        api_version=(getattr(config, "api_version", "") or "").strip(),
    )


def signature_from_embedding_config() -> EmbeddingSignature | None:
    """Compute the signature for the currently-active embedding config."""
    try:
        from deeptutor.services.embedding import get_embedding_config
    except Exception:  # pragma: no cover - import error
        return None

    try:
        return signature_from_config(get_embedding_config())
    except Exception as exc:
        logger.debug(f"Cannot resolve embedding signature: {exc}")
        return None


def embedding_meta_fields() -> dict[str, Any]:
    """Embedding identity fields to stamp into a version's ``meta.json``.

    LlamaIndex versions already record the full signature; the graph engines
    (GraphRAG/LightRAG) use a synthetic provider signature, so they stamp these
    extra fields at build time. The probe used when *linking* an external index
    reads them to verify the index was built with a compatible embedding model
    — without which graph engines fail retrieval silently on a mismatch.
    """
    signature = signature_from_embedding_config()
    if signature is None:
        return {}
    return {
        "embedding_signature": signature.hash(),
        "embedding_model": signature.model,
        "embedding_dim": signature.dimension,
    }
