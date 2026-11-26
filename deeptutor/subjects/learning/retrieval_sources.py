"""Authorized subject-wide raw candidate fan-out (SL-06-01).

The subject query path must combine *raw* evidence from every authorized, ready
and current library. It must not ask each library's model to answer first, and
it must not turn a missing library into an implicit global search.

This module only orchestrates the existing read-only RAG seam:

* :func:`authorized_subject_kbs` enumerates **registered** subject libraries
  through :mod:`deeptutor.subjects.kb_scope` and drops anything that is not
  ready, with a safe reason;
* :func:`fetch_raw_candidates` calls the new
  :meth:`RAGService.raw_candidates` once per library with bounded concurrency,
  timeout, library count and candidate count;
* each candidate carries the server-owned subject scope, index generation and
  source revision; provider paths and raw errors never leave this module.

There is no LLM synthesis, embedding of newly uploaded material, index build,
parser call, migration or global-library fallback here.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
import time
from typing import Any, Callable, Mapping

from deeptutor.subjects import kb_scope, store
from deeptutor.subjects.errors import SubjectOperationError
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

MAX_KBS = 64
DEFAULT_CONCURRENCY = 4
DEFAULT_TIMEOUT_SECONDS = 8.0
MAX_CANDIDATES = 60
PER_KB_CANDIDATES = 15


@dataclass(frozen=True, slots=True)
class AuthorizedKb:
    """One authorized, ready subject library. Paths stay server-side."""

    kb_ref: str
    name: str
    base_dir: Path
    provider: str
    status: str

    def public(self) -> dict[str, Any]:
        return {
            "kb_ref": self.kb_ref,
            "name": self.name,
            "provider": self.provider,
        }


def _subject_exists(subject_id: str) -> None:
    if not store.is_valid_subject_id(subject_id):
        raise store.InvalidSubjectIdError(subject_id)
    if store.get_subject(subject_id) is None:
        raise store.SubjectNotFoundError(subject_id)


def _safe_reason(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code
    return "unavailable"


def authorized_subject_kbs(
    subject_id: str,
    *,
    max_kbs: int = MAX_KBS,
    require_ready: bool = True,
    allowed_kb_refs: set[str] | None = None,
) -> dict[str, Any]:
    """Enumerate and resolve ready subject libraries without any fallback.

    ``max_kbs`` is a hard fan-out bound. Libraries beyond it are reported as
    omitted; the caller must not present the result as a complete search.
    """
    _subject_exists(subject_id)
    if isinstance(max_kbs, bool) or not isinstance(max_kbs, int) or max_kbs < 1:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="max_kbs must be positive")
    max_kbs = min(max_kbs, MAX_KBS)
    names = kb_scope.subject_kb_names(subject_id)
    if allowed_kb_refs is not None:
        names = [name for name in names if kb_scope.encode_subject_kb_ref(subject_id, name) in allowed_kb_refs]
    rows: list[AuthorizedKb] = []
    excluded: list[dict[str, str]] = []
    reasons: list[str] = []
    for index, name in enumerate(names):
        if len(rows) >= max_kbs:
            excluded.append({"kb_name": name, "reason": "kb_limit"})
            continue
        try:
            status = kb_scope.subject_kb_warning_status(subject_id, name)
            from deeptutor.subjects import index_publications
            if require_ready and status != "ready" and not index_publications.entries(subject_id, kb_name=name):
                excluded.append({"kb_name": name, "reason": status or "not_ready"})
                continue
            ref = kb_scope.encode_subject_kb_ref(subject_id, name)
            resource = kb_scope.resolve_kb_ref(
                ref,
                expected_subject_id=subject_id,
                require_ready=require_ready,
            )
        except SubjectOperationError as exc:
            excluded.append({"kb_name": name, "reason": _safe_reason(exc)})
            continue
        except Exception:
            excluded.append({"kb_name": name, "reason": "unavailable"})
            continue
        rows.append(
            AuthorizedKb(
                kb_ref=resource.kb_ref,
                name=resource.name,
                base_dir=Path(resource.base_dir),
                provider=resource.provider,
                status=status if status else "ready",
            )
        )
    if len(names) > max_kbs:
        reasons.append(f"kb_limit:{max_kbs}")
    if not rows:
        reasons.append("no_ready_kb")
    else:
        reasons.extend(
            f"kb_unavailable:{row['kb_name']}:{row['reason']}" for row in excluded[:8]
        )
    return {
        "schema_version": 1,
        "subject_id": subject_id,
        "kbs": rows,
        "registered_kb_count": len(names),
        "authorized_kb_count": len(rows),
        "omitted_kb_count": max(0, len(names) - len(rows)),
        "excluded": excluded[:64],
        "degraded_reasons": list(dict.fromkeys(reasons))[:20],
    }


def _scope_for(
    subject_id: str,
    kb: AuthorizedKb,
    owner_scope: str,
) -> dict[str, Any]:
    return {
        "owner_scope": owner_scope,
        "subject_id": subject_id,
        "kb_ref": kb.kb_ref,
        "kb_name": kb.name,
    }


def _candidate_row(
    raw: Mapping[str, Any],
    *,
    scope: Mapping[str, Any],
    signature: str,
    generation: str,
    provider: str,
) -> dict[str, Any] | None:
    if raw.get("path") not in ("vector", "bm25"):
        return None
    rank = raw.get("rank")
    if isinstance(rank, bool) or not isinstance(rank, int) or rank < 1:
        return None
    text = raw.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    source_revision = str(raw.get("source_revision") or "").strip()
    if not source_revision:
        # Refuse to invent a citation version. The snapshot/context layer will
        # reject this candidate before it can become public evidence.
        return None
    return {
        **dict(raw),
        "scope": dict(scope),
        "provider": provider,
        "embedding_signature": signature,
        "generation": str(raw.get("generation") or generation or "unavailable"),
        "source_revision": source_revision,
    }


async def fetch_raw_candidates(
    subject_id: str,
    query: str,
    *,
    top_k: int = PER_KB_CANDIDATES,
    max_kbs: int = MAX_KBS,
    concurrency: int = DEFAULT_CONCURRENCY,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    require_ready: bool = True,
    service_factory: Callable[[str, str], Any] | None = None,
    allowed_kb_refs: set[str] | None = None,
    deadline_monotonic: float | None = None,
) -> dict[str, Any]:
    """Read raw candidates from all authorized libraries with explicit bounds.

    The default service factory constructs the existing ``RAGService``. Tests
    inject a deterministic double; production never substitutes an internet or
    global-library fallback. A timed-out library is reported as degraded, not
    silently treated as empty and not retried against another provider.
    """
    if not isinstance(query, str) or not query.strip():
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="query must be non-empty")
    if len(query) > 2_000:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="query is too long")
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency < 1:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="concurrency must be positive")
    concurrency = min(concurrency, DEFAULT_CONCURRENCY)
    top_k = max(1, min(PER_KB_CANDIDATES, int(top_k)))
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="timeout must be positive")

    listing = authorized_subject_kbs(subject_id, max_kbs=max_kbs, require_ready=require_ready, allowed_kb_refs=allowed_kb_refs)
    kbs: list[AuthorizedKb] = [kb for kb in listing["kbs"] if allowed_kb_refs is None or kb.kb_ref in allowed_kb_refs]
    reasons: list[str] = list(listing["degraded_reasons"])
    if not kbs:
        return {
            "schema_version": 1,
            "subject_id": subject_id,
            "query": query,
            "candidates": [],
            "kbs": [],
            "registered_kb_count": listing["registered_kb_count"],
            "authorized_kb_count": 0,
            "queried_kb_count": 0,
            "omitted_kb_count": listing["omitted_kb_count"],
            "degraded_reasons": reasons,
            "synthesis_calls": 0,
        }

    if service_factory is None:
        from deeptutor.services.rag.service import RAGService

        services: dict[tuple[str, str], Any] = {}

        def service_factory(base_dir: str, provider: str) -> Any:
            key = (base_dir, provider)
            if key not in services:
                services[key] = RAGService(kb_base_dir=base_dir, provider=provider)
            return services[key]

    owner_scope = ""
    try:
        from deeptutor.services.path_service import get_path_service
        from deeptutor.subjects.learning.pipeline_runs import owner_scope_for

        owner_scope = owner_scope_for(get_path_service())
    except Exception:
        # The query API has already authenticated and bound the subject. An
        # unavailable cache-scope label must not become a global fallback.
        owner_scope = "unresolved"

    semaphore = asyncio.Semaphore(concurrency)

    async def one(kb: AuthorizedKb) -> dict[str, Any]:
        async with semaphore:
            try:
                if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
                    return {"kb": kb, "status": "timeout", "reason": "retrieval_timeout", "rows": []}
                service = service_factory(str(kb.base_dir), kb.provider)
                options = {"deadline_monotonic": deadline_monotonic} if deadline_monotonic is not None else {}
                raw = await asyncio.wait_for(
                    service.raw_candidates(query, kb.name, top_k=top_k, **options),
                    timeout=float(timeout_seconds),
                )
            except asyncio.TimeoutError:
                return {"kb": kb, "status": "timeout", "reason": "retrieval_timeout", "rows": []}
            except SubjectOperationError as exc:
                return {"kb": kb, "status": "unavailable", "reason": _safe_reason(exc), "rows": []}
            except Exception:
                return {"kb": kb, "status": "unavailable", "reason": "retrieval_failed", "rows": []}
            if not isinstance(raw, Mapping):
                return {"kb": kb, "status": "unavailable", "reason": "retrieval_failed", "rows": []}
            status = str(raw.get("status") or "unavailable")
            signature = str(raw.get("signature") or "unavailable")
            generation = str(raw.get("generation") or "unavailable")
            provider = str(raw.get("provider") or kb.provider)
            rows = []
            for item in raw.get("candidates") or []:
                if not isinstance(item, Mapping):
                    continue
                row = _candidate_row(
                    item,
                    scope=_scope_for(subject_id, kb, owner_scope),
                    signature=signature,
                    generation=generation,
                    provider=provider,
                )
                if row is not None:
                    rows.append(row)
            return {
                "kb": kb,
                "status": status,
                "reason": "",
                "signature": signature,
                "generation": generation,
                "provider": provider,
                "rows": rows,
                "degraded_reasons": [
                    str(reason)[:256]
                    for reason in (raw.get("degraded_reasons") or [])
                    if isinstance(reason, str)
                ][:8],
            }

    results = await asyncio.gather(*(one(kb) for kb in kbs))
    candidates: list[dict[str, Any]] = []
    queried = 0
    public_kbs = []
    retryable_failure = False
    for result in results:
        kb: AuthorizedKb = result["kb"]
        public_kbs.append(
            {
                "kb_name": kb.name,
                **kb.public(),
                "status": result["status"],
                **({"signature": result["signature"]} if result.get("signature") else {}),
                **({"generation": result["generation"]} if result.get("generation") else {}),
                **({"reason": result["reason"]} if result.get("reason") else {}),
            }
        )
        failures = {result.get("reason"), *(result.get("degraded_reasons") or [])}
        if failures & {"retrieval_timeout", "retrieval_failed", "vector_unavailable", "bm25_unavailable", "provider_unavailable"}:
            retryable_failure = True
        if result["status"] in ("ok", "empty"):
            queried += 1
        if result["status"] not in ("ok", "empty"):
            reasons.append(f"kb_degraded:{kb.name}:{result['reason'] or result['status']}")
        for reason in result.get("degraded_reasons") or []:
            reasons.append(f"kb_degraded:{kb.name}:{reason}")
        candidates.extend(result["rows"])

    # Candidate budget is enforced after merging. Keep a bounded, deterministic
    # best-rank prefix and say so explicitly; never claim every candidate fit.
    candidates.sort(key=lambda row: (int(row.get("rank") or 0), str(row.get("path")), str(row.get("chunk_id"))))
    if len(candidates) > MAX_CANDIDATES:
        candidates = candidates[:MAX_CANDIDATES]
        reasons.insert(0, f"candidate_limit:{MAX_CANDIDATES}")
    if len({row["embedding_signature"] for row in candidates}) > 1:
        reasons.append("multiple_embedding_signatures")
    if any(row.get("provider") != "llamaindex" for row in candidates):
        reasons.append("non_llamaindex_raw")

    return {
        "schema_version": 1,
        "subject_id": subject_id,
        "query": query,
        "candidates": candidates,
        "kbs": public_kbs,
        "retryable_failure": retryable_failure,
        "registered_kb_count": listing["registered_kb_count"],
        "authorized_kb_count": len(kbs),
        "queried_kb_count": queried,
        "omitted_kb_count": listing["omitted_kb_count"],
        "degraded_reasons": list(dict.fromkeys(reasons))[:20],
        "synthesis_calls": 0,
    }


def public_candidate(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Safe projection for diagnostics/tests; no paths or provider errors."""
    allowed = {
        "path",
        "rank",
        "chunk_id",
        "text",
        "excerpt",
        "title",
        "material_id",
        "block_id",
        "material_revision",
        "text_revision",
        "source_revision",
        "generation",
        "embedding_signature",
        "provider",
        "page",
        "slide",
        "scope",
    }
    return {key: candidate[key] for key in allowed if key in candidate}


__all__ = [
    "AuthorizedKb",
    "MAX_CANDIDATES",
    "MAX_KBS",
    "PER_KB_CANDIDATES",
    "authorized_subject_kbs",
    "fetch_raw_candidates",
    "public_candidate",
]


def map_raw_candidates(
    snapshot: Mapping[str, Any], candidates: list[Mapping[str, Any]], allowed_ids: set[str],
) -> tuple[dict[str, list[str]], list[str]]:
    """Locate current raw chunks in exactly one authorized effective-text block."""
    paths: dict[str, list[str]] = {"vector": [], "keyword": []}
    if snapshot.get("raw_locator_complete") is False:
        return paths, ["raw_locator_incomplete"]
    reasons: list[str] = []
    materials = snapshot.get("materials") or {}
    units = snapshot.get("units") or []
    for raw in sorted(candidates, key=lambda row: int(row.get("rank") or 0)):
        scope = raw.get("scope") or {}
        material_id = str(raw.get("material_id") or "")
        material = materials.get(material_id) or {}
        if (not isinstance(scope, Mapping) or scope.get("subject_id") != snapshot.get("subject_id")
                or scope.get("owner_scope") != snapshot.get("owner_scope")
                or scope.get("kb_ref") != material.get("kb_ref")
                or scope.get("kb_name") != material.get("kb_name")):
            reasons.append("raw_scope_rejected")
            continue
        if any(not raw.get(key) or str(raw[key]) != str(material.get(key) or "")
               for key in ("material_revision", "text_revision", "effective_text_signature")):
            reasons.append("raw_stale_source")
            continue
        text = str(raw.get("text") or "").strip()
        block_id = str(raw.get("block_id") or "")
        # Check uniqueness across the entire current material, not only the
        # filtered subset: an identical chunk outside a chapter is ambiguous.
        locator_blocks = snapshot.get("raw_locator_blocks", units)
        matches = [block for block in locator_blocks
                   if str(block.get("material_id") or "") == material_id
                   and text and text in str(block.get("text") or "")
                   and (not block_id or str(block.get("block_id") or "") == block_id)]
        if len(matches) != 1:
            reasons.append("raw_locator_ambiguous")
            continue
        matching_units = [unit for unit in units if unit.get("material_id") == material_id
                          and unit.get("block_id") == matches[0].get("block_id")]
        if len(matching_units) != 1:
            continue
        unit_id = str(matching_units[0].get("unit_id") or "")
        if unit_id not in allowed_ids:
            continue
        path = {"vector": "vector", "bm25": "keyword"}.get(str(raw.get("path") or ""))
        if path and unit_id not in paths[path]:
            paths[path].append(unit_id)
    return paths, list(dict.fromkeys(reasons))
