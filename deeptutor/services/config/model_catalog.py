from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
from typing import Any

from deeptutor.services.path_service import get_path_service

from .embedding_endpoint import normalize_embedding_endpoint_for_display

# Fallback only — frozen at admin scope at import time. Production code should
# enter through ``get_model_catalog_service()`` so the path is resolved from the
# current user's PathService on every call.
CATALOG_PATH = get_path_service().get_settings_file("model_catalog")

# A fixed placeholder is returned to settings clients instead of provider
# credentials. It is also accepted on write as "keep the stored value", so a
# load/edit/save round trip never sends a real secret to the browser.
CATALOG_SECRET_MASK = "***"
_SECRET_FIELD_HINTS = ("api_key", "apikey", "token", "secret", "password")
# Per-process HMAC key: the opaque revision must not be a plain hash that lets
# a browser test a guessed credential offline.  Restarting the process issues a
# fresh revision; clients re-read it before their next write.
_REVISION_KEY = secrets.token_bytes(32)


class CatalogRevisionConflict(RuntimeError):
    """The caller's saved-catalog revision is no longer current."""

    def __init__(self, current_revision: str):
        super().__init__("The saved model catalog changed. Reload and try again.")
        self.current_revision = current_revision


class InvalidCatalogError(RuntimeError):
    """An existing catalog cannot safely be used as the basis for a write."""


def _valid_catalog_structure(value: Any) -> bool:
    if not isinstance(value, dict) or not isinstance(value.get("services", {}), dict):
        return False
    for service in value.get("services", {}).values():
        if not isinstance(service, dict) or not isinstance(service.get("profiles", []), list):
            return False
        for profile in service.get("profiles", []):
            if not isinstance(profile, dict) or not isinstance(profile.get("models", []), list):
                return False
            if any(not isinstance(model, dict) for model in profile.get("models", [])):
                return False
    return True


def catalog_revision(catalog: dict[str, Any]) -> str:
    """Return an opaque revision for the complete normalized catalog."""

    payload = json.dumps(
        catalog,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    return hmac.new(_REVISION_KEY, payload, hashlib.sha256).hexdigest()[:32]


def _is_secret_field(name: str) -> bool:
    normalized = name.lower()
    return any(hint in normalized for hint in _SECRET_FIELD_HINTS)


def _redact_secret_value(value: Any) -> Any:
    if isinstance(value, str):
        return CATALOG_SECRET_MASK if value else value
    if isinstance(value, dict):
        return {key: _redact_secret_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_secret_value(item) for item in value]
    return value


def _redact_profile(profile: dict[str, Any]) -> None:
    for key, value in list(profile.items()):
        # Header values are credentials often enough that none of them should
        # cross the API boundary. This also covers JSON-string header maps.
        if key == "extra_headers" or _is_secret_field(key):
            profile[key] = _redact_secret_value(value)


def redact_catalog_secrets(catalog: dict[str, Any]) -> dict[str, Any]:
    """Return an API-safe catalog without mutating stored configuration."""

    redacted = deepcopy(catalog)
    for service in redacted.get("services", {}).values():
        if not isinstance(service, dict):
            continue
        for profile in service.get("profiles", []):
            if isinstance(profile, dict):
                _redact_profile(profile)
    return redacted


def _restore_secret_value(proposed: Any, current: Any) -> Any:
    if proposed == CATALOG_SECRET_MASK:
        return deepcopy(current)
    if isinstance(proposed, dict) and isinstance(current, dict):
        return {
            key: _restore_secret_value(value, current.get(key)) for key, value in proposed.items()
        }
    if isinstance(proposed, list) and isinstance(current, list):
        return [
            _restore_secret_value(value, current[index] if index < len(current) else None)
            for index, value in enumerate(proposed)
        ]
    return proposed


def _restore_profile_secrets(proposed: dict[str, Any], current: dict[str, Any]) -> None:
    for key, value in list(proposed.items()):
        if key == "extra_headers" or _is_secret_field(key):
            proposed[key] = _restore_secret_value(value, current.get(key))


def restore_catalog_secrets(
    proposed_catalog: dict[str, Any], current_catalog: dict[str, Any]
) -> dict[str, Any]:
    """Replace secret placeholders with stored values from the same profile."""

    restored = deepcopy(proposed_catalog)
    current_services = current_catalog.get("services", {})
    for service_name, proposed_service in restored.get("services", {}).items():
        if not isinstance(proposed_service, dict):
            continue
        current_service = current_services.get(service_name, {})
        current_profiles = {
            profile.get("id"): profile
            for profile in current_service.get("profiles", [])
            if isinstance(profile, dict) and profile.get("id")
        }
        for profile in proposed_service.get("profiles", []):
            if not isinstance(profile, dict):
                continue
            current_profile = current_profiles.get(profile.get("id"))
            if current_profile is not None:
                _restore_profile_secrets(profile, current_profile)
    return restored


def _service_shell() -> dict[str, Any]:
    return {
        "active_profile_id": None,
        "active_model_id": None,
        "profiles": [],
    }


def _search_shell() -> dict[str, Any]:
    return {
        "active_profile_id": None,
        "profiles": [],
    }


def _rerank_shell() -> dict[str, Any]:
    """Optional service: no active profile/model and explicitly disabled."""
    return {
        "enabled": False,
        "active_profile_id": None,
        "active_model_id": None,
        "profiles": [],
    }


def _default_catalog() -> dict[str, Any]:
    return {
        "version": 1,
        "services": {
            "llm": _service_shell(),
            "embedding": _service_shell(),
            "search": _search_shell(),
            "tts": _service_shell(),
            "stt": _service_shell(),
            "imagegen": _service_shell(),
            "videogen": _service_shell(),
            "vision": _service_shell(),
            "rerank": _rerank_shell(),
        },
    }


class ModelCatalogService:
    _instances: dict[str, "ModelCatalogService"] = {}

    def __init__(self, path: Path | None = None):
        self.path = path or CATALOG_PATH
        self._lock = threading.RLock()

    @classmethod
    def get_instance(cls, path: Path | None = None) -> "ModelCatalogService":
        resolved = (path or get_path_service().get_settings_file("model_catalog")).resolve()
        key = str(resolved)
        if key not in cls._instances:
            cls._instances[key] = cls(resolved)
        return cls._instances[key]

    def load(self) -> dict[str, Any]:
        """Project the saved catalog without writing defaults back.

        The previous implementation added missing service shells and then
        ``save``d the merged catalog from a GET. Adding an optional service (or
        normalizing an old file) must not rewrite the user's real catalog.
        ``save``/``update_checked`` remain the only persistence boundaries.
        """
        loaded = self._read_existing_catalog()
        if loaded:
            catalog = _default_catalog()
            catalog.update({k: v for k, v in loaded.items() if k != "services"})
            catalog["services"].update(loaded.get("services", {}))
            self._normalize(catalog)
            return catalog

        # A missing/corrupt file projects safe in-memory defaults. It is not
        # turned into a persisted empty catalog by a plain read.
        catalog = _default_catalog()
        self._normalize(catalog)
        return catalog

    def ensure(self) -> dict[str, Any]:
        """Create a missing catalog for startup, never rewrite an existing one.

        Read paths call ``load`` and are strictly non-persistent.  Startup may
        materialize the first-run defaults, but an existing (including
        corrupt) file is left byte-for-byte untouched.
        """
        with self._lock:
            if self.path.exists():
                return self.load()
            return self.save(self.load())

    def _read_existing_catalog(self) -> dict[str, Any]:
        if not self.path.exists() or self.path.stat().st_size == 0:
            return {}
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        return loaded if _valid_catalog_structure(loaded) else {}

    def _require_writable_existing(self) -> None:
        if not self.path.exists():
            return
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise InvalidCatalogError("The saved model catalog is invalid; it was not overwritten.") from None
        if not _valid_catalog_structure(value):
            raise InvalidCatalogError("The saved model catalog is invalid; it was not overwritten.")

    def save(self, catalog: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            # Probe persistence also calls save directly, outside update/apply.
            # Never replace a corrupt existing catalog with a read projection.
            self._require_writable_existing()
            normalized = deepcopy(catalog)
            self._normalize(normalized)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                dir=self.path.parent,
            )
            temp_path = Path(temp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    json.dump(normalized, handle, indent=2, ensure_ascii=False)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_path, self.path)
            finally:
                temp_path.unlink(missing_ok=True)
            return normalized

    def update(self, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        with self._lock:
            self._require_writable_existing()
            catalog = self.load()
            mutator(catalog)
            return self.save(catalog)

    def update_checked(
        self,
        expected_revision: str | None,
        builder: Callable[[dict[str, Any]], dict[str, Any] | None],
        *,
        validate: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Read, compare, build, validate and save under one lock.

        ``builder`` receives the current catalog and returns the proposed one
        (or mutates and returns ``None``).  ``validate`` runs while the same
        lock is held, so a normal catalog save and a default-reference patch
        can never validate one snapshot and overwrite another.
        """

        with self._lock:
            self._require_writable_existing()
            current = self.load()
            if expected_revision is not None:
                current_revision = catalog_revision(current)
                if not hmac.compare_digest(expected_revision, current_revision):
                    raise CatalogRevisionConflict(current_revision)
            working = deepcopy(current)
            proposed = builder(working)
            if proposed is None:
                proposed = working
            if validate is not None:
                validate(current, proposed)
            return self.save(proposed)

    def apply(self, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            self._require_writable_existing()
            current = self.save(catalog or self.load())
        return {"catalog_path": str(self.path), "services": list(current.get("services", {}))}

    def _normalize(self, catalog: dict[str, Any]) -> bool:
        services = catalog.setdefault("services", {})
        changed = False
        services.setdefault("llm", _service_shell())
        services.setdefault("embedding", _service_shell())
        services.setdefault("search", _search_shell())
        services.setdefault("tts", _service_shell())
        services.setdefault("stt", _service_shell())
        services.setdefault("imagegen", _service_shell())
        services.setdefault("videogen", _service_shell())
        services.setdefault("vision", _service_shell())
        services.setdefault("rerank", _rerank_shell())
        for service_name in (
            "llm",
            "embedding",
            "search",
            "tts",
            "stt",
            "imagegen",
            "videogen",
            "vision",
            "rerank",
        ):
            service = services[service_name]
            if service_name == "rerank":
                service["enabled"] = service.get("enabled") is True
            profiles = service.setdefault("profiles", [])
            for profile_index, profile in enumerate(profiles):
                profile.setdefault("id", f"{service_name}-profile-{profile_index + 1:02d}")
                profile.setdefault("name", "Untitled Profile")
                profile.setdefault("api_version", "")
                profile.setdefault("base_url", "")
                profile.setdefault("api_key", "")
                if service_name == "search":
                    profile.setdefault("provider", "brave")
                    profile.setdefault("proxy", "")
                    profile["models"] = []
                elif service_name == "rerank":
                    # The protocol is explicit on every profile. There is no
                    # OpenAI-compatible default and no implicit active model.
                    profile.setdefault("binding", "")
                    profile.setdefault("extra_headers", {})
                    models = profile.setdefault("models", [])
                    for model_index, model in enumerate(models):
                        model.setdefault("id", f"{service_name}-model-{profile_index + 1:02d}-{model_index + 1:02d}")
                        model.setdefault("name", model.get("model") or "Untitled Model")
                        model.setdefault("model", "")
                else:
                    profile.setdefault("binding", "openai")
                    profile.setdefault("extra_headers", {})
                    if service_name == "embedding":
                        models = profile.setdefault("models", [])
                        active_model_id = service.get("active_model_id")
                        active_model = next(
                            (item for item in models if item.get("id") == active_model_id),
                            models[0] if models else {},
                        )
                        before = str(profile.get("base_url") or "")
                        after = normalize_embedding_endpoint_for_display(
                            profile.get("binding"),
                            before,
                            model=active_model.get("model"),
                        )
                        if after != before:
                            profile["base_url"] = after
                            changed = True
                    else:
                        models = profile.setdefault("models", [])
                    for model_index, model in enumerate(models):
                        model.setdefault("id", f"{service_name}-model-{profile_index + 1:02d}-{model_index + 1:02d}")
                        model.setdefault("name", model.get("model") or "Untitled Model")
                        model.setdefault("model", "")
                        if service_name == "embedding":
                            # Empty default → test_runner auto-fills from the
                            # actual API response on first connection test.
                            model.setdefault("dimension", "")
                            # CSV of supported dims discovered during the last
                            # successful "Test connection" — drives the UI
                            # dropdown. Empty when the model is not in any
                            # adapter's MODELS_INFO map.
                            model.setdefault("supported_dimensions", "")
                        elif service_name == "tts":
                            # Provider/model-specific free-form voice string
                            # (e.g. "alloy", "autumn", "model:voice").
                            model.setdefault("voice", "")
                            model.setdefault("response_format", "wav" if profile.get("binding") == "deepseek" else "mp3")
                        elif service_name == "imagegen":
                            # Generation knobs; empty → provider default.
                            model.setdefault("size", "")
                            model.setdefault("quality", "")
                            model.setdefault("style", "")
                            model.setdefault("response_format", "")
                        elif service_name == "videogen":
                            model.setdefault("aspect_ratio", "")
                            model.setdefault("duration", "")
                            model.setdefault("resolution", "")
            profile_ids = {profile.get("id") for profile in profiles}
            if service_name != "rerank" and profiles and service.get("active_profile_id") not in profile_ids:
                service["active_profile_id"] = profiles[0]["id"]
                changed = True
            if service_name in {
                "llm",
                "embedding",
                "tts",
                "stt",
                "imagegen",
                "videogen",
                "vision",
            }:
                active_profile = self.get_active_profile(catalog, service_name)
                models = (active_profile or {}).get("models") or []
                model_ids = {model.get("id") for model in models}
                if models and service.get("active_model_id") not in model_ids:
                    service["active_model_id"] = models[0]["id"]
                    changed = True
        return changed

    def get_active_profile(
        self, catalog: dict[str, Any], service_name: str
    ) -> dict[str, Any] | None:
        service = catalog.get("services", {}).get(service_name, {})
        active_id = service.get("active_profile_id")
        for profile in service.get("profiles", []):
            if profile.get("id") == active_id:
                return profile
        profiles = service.get("profiles", [])
        # Rerank is optional and has no default model. A saved profile without
        # an explicit active reference must not become active by fallback.
        if service_name == "rerank":
            return None
        return profiles[0] if profiles else None

    def get_active_model(self, catalog: dict[str, Any], service_name: str) -> dict[str, Any] | None:
        if service_name == "search":
            return None
        service = catalog.get("services", {}).get(service_name, {})
        active_model_id = service.get("active_model_id")
        profile = self.get_active_profile(catalog, service_name)
        if not profile:
            return None
        for model in profile.get("models", []):
            if model.get("id") == active_model_id:
                return model
        models = profile.get("models", [])
        if service_name == "rerank":
            return None
        return models[0] if models else None


def get_model_catalog_service() -> ModelCatalogService:
    try:
        from deeptutor.multi_user.context import get_current_user
        from deeptutor.multi_user.paths import get_admin_path_service

        if not get_current_user().is_admin:
            return ModelCatalogService.get_instance(
                get_admin_path_service().get_settings_file("model_catalog")
            )
    except Exception:
        pass
    return ModelCatalogService.get_instance(get_path_service().get_settings_file("model_catalog"))


__all__ = [
    "CATALOG_PATH",
    "CATALOG_SECRET_MASK",
    "CatalogRevisionConflict",
    "ModelCatalogService",
    "catalog_revision",
    "get_model_catalog_service",
    "redact_catalog_secrets",
    "restore_catalog_secrets",
]
