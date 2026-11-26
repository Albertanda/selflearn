"""Unified embedding client backed by normalized provider runtime config."""

from __future__ import annotations

from contextlib import asynccontextmanager
import contextvars
import hashlib
import json
import logging
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional

from deeptutor.services.config.embedding_endpoint import (
    EMBEDDING_PROTOCOL_COMPATIBLE,
    dashscope_embedding_protocol,
    redact_embedding_endpoint_for_display,
)
from deeptutor.services.config.provider_runtime import (
    EMBEDDING_PROVIDERS,
    embedding_endpoint_validation_error,
)
from deeptutor.services.file_io import atomic_write_json

from .adapters import ADAPTER_BACKENDS, BaseEmbeddingAdapter, EmbeddingRequest
from .config import EmbeddingConfig, get_embedding_config
from .validation import validate_embedding_batch

EMBEDDING_CACHE_VERSION = "sl03-embedding-cache-v2"
#: Set only by the subject retrieval worker for its own indexing run.  A
#: provider-global cache would cross authorization scopes; a context variable
#: keeps the cache local to one subject/KB and one indexing job.
_INDEX_CACHE_ROOT: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
    "deeptutor_index_embedding_cache_root", default=None
)
_INDEX_CACHE_STATS: contextvars.ContextVar[dict[str, int] | None] = contextvars.ContextVar(
    "deeptutor_index_embedding_cache_stats", default=None
)


def set_index_embedding_cache(root: str | Path) -> tuple[contextvars.Token, contextvars.Token]:
    """Enable the scoped embedding cache for this task/thread context."""
    path = Path(root)
    stats = {
        "hits": 0,
        "misses": 0,
        "wire_batches": 0,
        "wire_texts": 0,
        "stored_vectors": 0,
    }
    return _INDEX_CACHE_ROOT.set(path), _INDEX_CACHE_STATS.set(stats)


def reset_index_embedding_cache(token: tuple[contextvars.Token, contextvars.Token]) -> None:
    root_token, stats_token = token
    _INDEX_CACHE_ROOT.reset(root_token)
    _INDEX_CACHE_STATS.reset(stats_token)


def current_index_embedding_cache_path() -> Path | None:
    return _INDEX_CACHE_ROOT.get()


def index_embedding_cache_stats() -> dict[str, int]:
    stats = _INDEX_CACHE_STATS.get()
    return dict(stats or {})


def _digest(value: Any) -> str:
    encoded = json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _cache_namespace(config: EmbeddingConfig, input_type: str | None) -> str:
    from deeptutor.services.rag.embedding_signature import signature_from_config

    # Custom gateways may route by header or credential. Persist only the opaque digest.
    return _digest([EMBEDDING_CACHE_VERSION, signature_from_config(config).hash(),
                    config.provider_name, config.protocol, config.send_dimensions, input_type,
                    config.api_key, config.extra_headers])


def _vector_path(root: Path, namespace: str, key: str) -> Path:
    from deeptutor.subjects.json_store import confined

    return confined(root, root / namespace / key[:2] / f"{key}.json")


def _load_vector(path: Path, key: str, expected_dim: int | None) -> list[float] | None:
    try:
        if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
            return None
        row = json.loads(path.read_text(encoding="utf-8"))
        vector, = validate_embedding_batch([row["vector"]], expected_count=1)
        if ((expected_dim and len(vector) != expected_dim)
                or row["checksum"] != _digest([key, vector])):
            return None
        return vector
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None


class EmbeddingConfigurationError(ValueError):
    """Typed pre-request configuration/protocol failure.

    The message is for server logs; workbench projections use a fixed public
    category and never copy this text.
    """


def _resolve_adapter_class(binding: str) -> type[BaseEmbeddingAdapter]:
    provider = (binding or "").strip().lower()
    spec = EMBEDDING_PROVIDERS.get(provider)
    if spec is None:
        supported = sorted(EMBEDDING_PROVIDERS.keys())
        raise ValueError(
            f"Unknown embedding binding: '{binding}'. Supported: {', '.join(supported)}"
        )
    cls = ADAPTER_BACKENDS.get(spec.adapter)
    if cls is None:
        raise ValueError(
            f"No adapter registered for backend '{spec.adapter}' (binding='{binding}')"
        )
    return cls


def _resolve_configured_adapter_class(
    binding: str, protocol: str
) -> type[BaseEmbeddingAdapter]:
    """Resolve provider identity plus its wire protocol.

    The one-argument ``_resolve_adapter_class`` remains the provider lookup
    seam used by existing tests and callers. Aliyun's compatible protocol is a
    separate route, not a different provider: it uses the OpenAI-compatible
    adapter while ``binding``/``provider_name`` stay ``aliyun``.
    """
    provider = (binding or "").strip().lower()
    if provider == "aliyun" and protocol == EMBEDDING_PROTOCOL_COMPATIBLE:
        cls = ADAPTER_BACKENDS.get("openai_compat")
        if cls is not None:
            return cls
    return _resolve_adapter_class(binding)


class EmbeddingClient:
    """Unified embedding client for RAG and retrieval services."""

    # Process-wide posting throttle (ported from upstream v1.5.17). LlamaIndex
    # reindexes from a thread pool and each thread runs its own event loop, so
    # the lock has to be a threading lock: an asyncio.Lock is bound to the loop
    # it was created on and neither excludes nor survives across loops.
    _spacing_lock: Any = None
    _last_request_monotonic: float = 0.0
    #: Guard for the lazy ``_spacing_lock`` creation, built **once at class
    #: definition time**. Creating it inside the first call let two racing
    #: threads hold two different guards, so both could pass the double-check
    #: and install two different "global" locks — after which the throttle no
    #: longer excluded anything.
    _thread_guard: Any = threading.Lock()

    @classmethod
    def _global_spacing_lock(cls):
        if cls._spacing_lock is None:
            with cls._thread_guard:
                if cls._spacing_lock is None:
                    cls._spacing_lock = threading.Lock()
        return cls._spacing_lock

    @staticmethod
    @asynccontextmanager
    async def _hold_spacing_lock():
        """Acquire the cross-thread posting lock without blocking the loop.

        The lock is a ``threading.Lock`` shared by every thread and every event
        loop in this process; it is always released in ``finally``, so an
        exception or a cancellation inside the guarded section cannot leave the
        throttle permanently held. ``batch_delay == 0`` means "no *extra*
        configured delay" — the post is still serialized by this lock.
        """
        import asyncio

        lock = EmbeddingClient._global_spacing_lock()
        while not lock.acquire(blocking=False):
            await asyncio.sleep(0.05)
        try:
            yield
        finally:
            lock.release()

    def __init__(self, config: Optional[EmbeddingConfig] = None):
        self.config = config or get_embedding_config()
        self.logger = logging.getLogger(__name__)
        endpoint = self.config.effective_url or self.config.base_url
        protocol = self.config.protocol
        if self.config.binding == "aliyun" and endpoint:
            protocol = dashscope_embedding_protocol(endpoint, provider=self.config.binding)
        problem = embedding_endpoint_validation_error(
            self.config.binding, endpoint, self.config.model
        )
        if problem:
            displayed_endpoint = redact_embedding_endpoint_for_display(endpoint)
            raise EmbeddingConfigurationError(
                f"{problem} Current Settings endpoint is {displayed_endpoint!r}. "
                "DeepTutor sends embedding requests to the Settings URL exactly; "
                "update the visible Endpoint URL instead of relying on hidden path appending."
            )
        adapter_class = _resolve_configured_adapter_class(
            self.config.binding, protocol
        )
        self.adapter = adapter_class(
            {
                "api_key": self.config.api_key,
                "base_url": self.config.effective_url or self.config.base_url,
                "api_version": self.config.api_version,
                "model": self.config.model,
                "dimensions": self.config.dim,
                "send_dimensions": self.config.send_dimensions,
                "request_timeout": self.config.request_timeout,
                "extra_headers": self.config.extra_headers or {},
            }
        )
        self.logger.info(
            f"Initialized embedding client with {self.config.binding} provider "
            f"using the {protocol} protocol (model: {self.config.model}, "
            f"dimensions: {self.config.dim})"
        )

    async def embed(
        self,
        texts: List[str],
        progress_callback=None,
        *,
        input_type: str | None = None,
        cache: bool = True,
    ) -> List[List[float]]:
        """Embed text batches, optionally identifying their retrieval role.

        The scoped indexing cache avoids a provider call for byte-identical
        chunks that were already validated under the same model/dimension/
        algorithm.  Query embeddings are never cached.  A cache read or write
        failure degrades to a normal provider call; it never turns into a
        successful result on its own.
        """
        if not texts:
            return []

        # Only adapters that opted in receive the role. Forwarding it to every
        # backend would change the request Jina has always sent (no `task`) and
        # silently invalidate the indexes built from it.
        role = input_type if getattr(self.adapter, "SUPPORTS_INPUT_TYPE", False) else None

        import asyncio

        # Clamp configured batch size against the provider's per-request item
        # cap. SiliconFlow Qwen3 family caps at 32; DashScope at 20; others
        # have generous defaults. Without this clamp, indexing a doc with many
        # chunks fails on the second batch even when "Test connection" passes.
        spec = EMBEDDING_PROVIDERS.get(self.config.binding)
        provider_max = spec.max_batch_items if spec else 256
        batch_size = max(1, min(self.config.batch_size, provider_max))
        if batch_size < self.config.batch_size:
            self.logger.info(
                f"Clamped batch_size {self.config.batch_size} -> {batch_size} "
                f"(provider '{self.config.binding}' max={provider_max})"
            )
        batch_delay = self.config.batch_delay

        # The connectivity probe must always reach the provider: a cached
        # "OK" would hide a now-unreachable endpoint.  Existing test doubles
        # also implement the historical ``embed(texts, ...)`` signature only.
        is_connectivity_probe = texts == ["connectivity test"]
        cache_root = (
            _INDEX_CACHE_ROOT.get()
            if cache and not is_connectivity_probe and input_type != "search_query"
            else None
        )
        stats = _INDEX_CACHE_STATS.get() if cache_root else None
        namespace = _cache_namespace(self.config, input_type) if cache_root else None
        expected_dim = (self.config.dim or None) if cache_root else None
        result: list[list[float] | None] = [None] * len(texts)
        misses: list[tuple[int, str, str]] = []
        positions: dict[str, list[int]] = {}
        for index, text in enumerate(texts):
            if cache_root is None:
                misses.append((index, "", text))
                continue
            key = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if key in positions:
                positions[key].append(index)
                continue
            positions[key] = [index]
            cached = _load_vector(_vector_path(cache_root, namespace, key), key, expected_dim)
            if cached is None:
                misses.append((index, key, text))
            else:
                expected_dim = len(cached)
                result[index] = cached
                stats["hits"] += 1

        total_batches = (len(misses) + batch_size - 1) // batch_size
        if stats is not None:
            stats["misses"] = int(stats.get("misses") or 0) + len(misses)
        for i, start in enumerate(range(0, len(misses), batch_size)):
            batch_rows = misses[start : start + batch_size]
            batch = [row[2] for row in batch_rows]
            request = EmbeddingRequest(
                texts=batch,
                model=self.config.model,
                dimensions=self.config.dim or None,
                input_type=role,
            )
            try:
                # Process-wide posting throttle: a thread-level lock serializes
                # "wait out the interval + post" across threads *and* across
                # event loops. LlamaIndex reindexes from a thread pool, each
                # thread running its own loop, and an asyncio.Lock is bound to
                # the loop it was created on — across loops it neither excludes
                # nor survives. Non-blocking polling avoids same-loop callers
                # deadlocking on acquire().
                from time import monotonic as _mono

                async with EmbeddingClient._hold_spacing_lock():
                    if batch_delay > 0:
                        elapsed = _mono() - EmbeddingClient._last_request_monotonic
                        if elapsed < batch_delay:
                            await asyncio.sleep(batch_delay - elapsed)
                    EmbeddingClient._last_request_monotonic = _mono()
                    if stats is not None:
                        stats["wire_batches"] = int(stats.get("wire_batches") or 0) + 1
                        stats["wire_texts"] = int(stats.get("wire_texts") or 0) + len(batch)
                    response = await self.adapter.embed(request)
            except Exception as exc:
                # Capture batch context so the task log stream / KB diagnostics
                # show actionable info instead of a bare exception string.
                import traceback

                first_chunk_chars = len(batch[0]) if batch else 0
                longest_chunk_chars = max((len(t) for t in batch), default=0)
                self.logger.error(
                    f"Embedding batch failed "
                    f"(binding={self.config.binding}, model={self.config.model}, "
                    f"batch_index={i + 1}/{total_batches}, batch_items={len(batch)}, "
                    f"first_chunk_chars={first_chunk_chars}, "
                    f"longest_chunk_chars={longest_chunk_chars}): {exc}\n"
                    f"{traceback.format_exc()}"
                )
                raise
            validated = validate_embedding_batch(
                response.embeddings,
                expected_count=len(batch),
                binding=self.config.binding,
                model=self.config.model,
                batch_index=i + 1,
                total_batches=total_batches,
                start_index=start,
            )
            batch_dim = len(validated[0]) if validated else 0
            if expected_dim is None:
                expected_dim = batch_dim
            elif batch_dim != expected_dim:
                raise ValueError(
                    "Embedding provider returned inconsistent vector dimensions "
                    f"across batches (binding={self.config.binding}, "
                    f"model={self.config.model}): expected {expected_dim}, "
                    f"got {batch_dim} in batch {i + 1}/{total_batches}. "
                    "Use a single embedding model/dimension and re-index the knowledge base."
                )
            for (index, key, _text), vector in zip(batch_rows, validated):
                result[index] = vector
                if cache_root is not None:
                    path = _vector_path(cache_root, namespace, key)
                    try:
                        atomic_write_json(path, {"vector": vector, "checksum": _digest([key, vector])})
                        stats["stored_vectors"] += 1
                    except OSError:
                        self.logger.warning("Could not persist scoped embedding vector", exc_info=True)

            # Report progress after each batch
            if progress_callback:
                try:
                    progress_callback(i + 1, total_batches)
                except Exception:
                    pass

            # Delay between batches to avoid rate limiting
            if i < total_batches - 1 and batch_delay > 0:
                await asyncio.sleep(batch_delay)

        for indices in positions.values():
            for index in indices[1:]:
                result[index] = result[indices[0]]
        completed = [row for row in result if row is not None]
        if len(completed) != len(texts):
            raise ValueError("Embedding provider returned an incomplete result set")
        self.logger.debug(
            f"Generated {len(completed)} embeddings using "
            f"{self.config.binding} (batch_size={batch_size})"
        )
        return completed

    def supports_multimodal_contents(self) -> bool:
        """Return whether the configured adapter/model accepts multimodal contents."""
        try:
            info = self.adapter.get_model_info()
            if "multimodal" in info:
                return bool(info.get("multimodal"))
        except Exception:
            pass

        spec = EMBEDDING_PROVIDERS.get(self.config.binding)
        return bool(spec and spec.multimodal)

    async def embed_contents(
        self,
        contents: List[Dict[str, Any]],
        *,
        progress_callback=None,
    ) -> List[List[float]]:
        """Embed provider-agnostic multimodal content items.

        ``contents`` uses the same simple contract as ``EmbeddingRequest``:
        ``[{"text": "..."}, {"image": "data:...|url"}, {"video": "..."}]``.
        """
        if not contents:
            return []
        if not self.supports_multimodal_contents():
            raise ValueError(
                "Configured embedding provider/model does not support multimodal contents."
            )

        import asyncio

        spec = EMBEDDING_PROVIDERS.get(self.config.binding)
        provider_max = spec.max_batch_items if spec else 256
        batch_size = max(1, min(self.config.batch_size, provider_max))
        all_embeddings: List[List[float]] = []
        total_batches = (len(contents) + batch_size - 1) // batch_size

        for i, start in enumerate(range(0, len(contents), batch_size)):
            batch = contents[start : start + batch_size]
            request = EmbeddingRequest(
                texts=[],
                model=self.config.model,
                dimensions=self.config.dim or None,
                contents=batch,
                enable_fusion=False,
            )
            response = await self.adapter.embed(request)
            validated = validate_embedding_batch(
                response.embeddings,
                expected_count=len(batch),
                binding=self.config.binding,
                model=self.config.model,
                batch_index=i + 1,
                total_batches=total_batches,
                start_index=start,
            )
            all_embeddings.extend(validated)

            if progress_callback:
                try:
                    progress_callback(i + 1, total_batches)
                except Exception:
                    pass

            if i < total_batches - 1 and self.config.batch_delay > 0:
                await asyncio.sleep(self.config.batch_delay)

        return all_embeddings

    def embed_sync(self, texts: List[str]) -> List[List[float]]:
        import asyncio

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.embed(texts))

        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor() as executor:
            future = executor.submit(asyncio.run, self.embed(texts))
            return future.result()


_client: Optional[EmbeddingClient] = None


def get_embedding_client(config: Optional[EmbeddingConfig] = None) -> EmbeddingClient:
    global _client
    try:
        resolved_config = config or get_embedding_config()
    except EmbeddingConfigurationError:
        raise
    except ValueError as exc:
        raise EmbeddingConfigurationError(str(exc)) from exc
    if _client is None or _client.config != resolved_config:
        _client = EmbeddingClient(resolved_config)
    return _client


def reset_embedding_client() -> None:
    global _client
    _client = None
