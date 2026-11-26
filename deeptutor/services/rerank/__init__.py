"""Optional rerank service; no default model and no implicit activation."""

from .config import (
    RERANK_PROTOCOLS,
    RerankConfigError,
    RerankResolution,
    resolve_rerank,
    resolve_rerank_profile,
)
from .service import RerankOutcome, RerankService

__all__ = [
    "RERANK_PROTOCOLS",
    "RerankConfigError",
    "RerankOutcome",
    "RerankResolution",
    "RerankService",
    "resolve_rerank",
    "resolve_rerank_profile",
]
