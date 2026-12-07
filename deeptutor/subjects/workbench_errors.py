"""Safe error boundary for SUB-R1 workbench routes.

The historical C02 table in :mod:`deeptutor.subjects.errors` is frozen.  New
workbench failures therefore use their own enum and fixed messages, projected
in the same HTTP envelope shape (``detail`` plus a structured ``error``).
Nothing from an exception's text, a provider response or a filesystem path is
ever copied into the public payload.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from typing import Any

from fastapi import HTTPException
from fastapi.responses import JSONResponse

_PREFIX = "workbench_"
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class WorkbenchCode(str, Enum):
    REVISION_CONFLICT = "revision_conflict"
    SOURCE_CHANGED = "source_changed"
    JOB_BUSY = "job_busy"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"
    MATERIAL_NOT_FOUND = "material_not_found"
    JOB_NOT_FOUND = "job_not_found"
    LECTURE_NOT_FOUND = "lecture_not_found"
    LESSON_NOT_FOUND = "lesson_not_found"
    LESSON_MEMBERSHIP_CONFLICT = "lesson_membership_conflict"
    LESSON_MIGRATION_CONFLICT = "lesson_migration_conflict"
    INVALID_INPUT = "invalid_input"
    SOURCE_UNAVAILABLE = "source_unavailable"
    LEGACY_REPAIR_REQUIRED = "legacy_repair_required"
    DEPENDENCY_UNAVAILABLE = "dependency_unavailable"
    INVALID_MODEL_OUTPUT = "invalid_model_output"
    OUTPUT_TRUNCATED = "output_truncated"
    EMPTY_MODEL_OUTPUT = "empty_model_output"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    STORAGE_ERROR = "storage_error"
    INTERNAL_ERROR = "internal_error"
    PROVIDER_AUTH = "provider_auth"
    BUDGET_EXHAUSTED = "budget_exhausted"
    QUALITY_REVIEW_REQUIRED = "quality_review_required"
    FORMULA_REVIEW_REQUIRED = "formula_review_required"
    # SUB-FIX1-B: stable, actionable categories. The public error shape stays
    # exactly code/message/retryable; these names drive the UI action mapping.
    EMBEDDING_CONFIG = "embedding_config"
    EMBEDDING_AUTH = "embedding_auth"
    RATE_LIMITED = "rate_limited"
    REQUEST_TIMEOUT = "request_timeout"
    PARSER_UNAVAILABLE = "parser_unavailable"
    PARSE_FAILED = "parse_failed"
    SOURCE_MISSING = "source_missing"
    ARTIFACT_INVALID = "artifact_invalid"
    VISION_UNAVAILABLE = "vision_unavailable"
    # DOC-R2 independent recognition. These keep the historical codes above
    # unchanged while giving the new flow the precise HTTP semantics in C12.
    DOC_NOT_FOUND = "doc_not_found"
    DOC_REVISION_CONFLICT = "doc_revision_conflict"
    DOC_SOURCE_CHANGED = "doc_source_changed"
    DOC_BUSY = "doc_busy"
    DOC_REVIEW_REQUIRED = "doc_review_required"
    DOC_UNSUPPORTED = "doc_unsupported"
    DOC_LIMIT_EXCEEDED = "doc_limit_exceeded"
    DOC_PARSER_UNAVAILABLE = "doc_parser_unavailable"
    DOC_ARTIFACT_INVALID = "doc_artifact_invalid"
    DOC_BUDGET_EXHAUSTED = "doc_budget_exhausted"
    DOC_NO_PROBLEM_PAGES = "doc_no_problem_pages"
    DOC_MIGRATION_REQUIRED = "doc_migration_required"
    COURSE_CONFLICT = "course_conflict"
    CONCEPT_CONFLICT = "concept_conflict"
    CONCEPT_AMBIGUOUS = "concept_ambiguous"
    CONCEPT_NOT_FOUND = "concept_not_found"
    QUESTION_INCOMPLETE = "question_incomplete"
    RELATION_CONFLICT = "relation_conflict"
    REVIEW_CONFLICT = "review_conflict"
    DOCUMENT_PAIR_NOT_FOUND = "document_pair_not_found"
    DOCUMENT_PAIR_CONFLICT = "document_pair_conflict"
    DOCUMENT_PAIR_PROJECT_CONFLICT = "document_pair_project_conflict"
    DOCUMENT_PAIR_SOURCE_UNAVAILABLE = "document_pair_source_unavailable"
    DOCUMENT_ALIGNMENT_STALE = "document_alignment_stale"
    DOCUMENT_ALIGNMENT_INVALID = "document_alignment_invalid"
    DOCUMENT_FUSION_NOT_READY = "document_fusion_not_ready"
    DOCUMENT_FUSION_STALE = "document_fusion_stale"
    DOCUMENT_FUSION_INVALID = "document_fusion_invalid"
    DOCUMENT_FUSION_KB_UNAVAILABLE = "document_fusion_kb_unavailable"
    DOCUMENT_FUSION_JOB_NOT_FOUND = "document_fusion_job_not_found"
    DOCUMENT_FUSION_JOB_BUSY = "document_fusion_job_busy"
    DOCUMENT_QUALITY_GAP = "document_quality_gap"
    DOCUMENT_QUALITY_PLAN_INVALID = "document_quality_plan_invalid"
    DOCUMENT_QUALITY_JOB_NOT_FOUND = "document_quality_job_not_found"
    DOCUMENT_QUALITY_JOB_BUSY = "document_quality_job_busy"


@dataclass(frozen=True)
class WorkbenchErrorSpec:
    status: int
    retryable: bool
    message: str


SPECS: dict[WorkbenchCode, WorkbenchErrorSpec] = {
    WorkbenchCode.REVISION_CONFLICT: WorkbenchErrorSpec(409, False, "资料已发生变化，请刷新后重试。"),
    WorkbenchCode.SOURCE_CHANGED: WorkbenchErrorSpec(409, True, "原件或索引源已变化，请重新检查后重试。"),
    WorkbenchCode.JOB_BUSY: WorkbenchErrorSpec(409, True, "该知识库已有索引任务进行中，请稍后重试。"),
    WorkbenchCode.IDEMPOTENCY_CONFLICT: WorkbenchErrorSpec(409, False, "同一请求编号对应了不同的请求内容。"),
    WorkbenchCode.MATERIAL_NOT_FOUND: WorkbenchErrorSpec(404, False, "当前科目中没有这份材料。"),
    WorkbenchCode.JOB_NOT_FOUND: WorkbenchErrorSpec(404, False, "当前科目中没有这个任务。"),
    WorkbenchCode.LECTURE_NOT_FOUND: WorkbenchErrorSpec(404, False, "当前科目中没有这份课堂录音。"),
    WorkbenchCode.LESSON_NOT_FOUND: WorkbenchErrorSpec(404, False, "当前科目中没有这个课时，请刷新课时列表。"),
    WorkbenchCode.LESSON_MEMBERSHIP_CONFLICT: WorkbenchErrorSpec(409, False, "录音的课时归属已变化，请刷新后使用移动操作调整归属。"),
    WorkbenchCode.LESSON_MIGRATION_CONFLICT: WorkbenchErrorSpec(409, False, "课时分组已在迁移后修改，不能直接回退；请查看迁移预览并保留当前编辑。"),
    WorkbenchCode.INVALID_INPUT: WorkbenchErrorSpec(400, False, "请求内容无效，请检查后重试。"),
    WorkbenchCode.SOURCE_UNAVAILABLE: WorkbenchErrorSpec(409, False, "原件不可用，无法执行该操作。"),
    WorkbenchCode.LEGACY_REPAIR_REQUIRED: WorkbenchErrorSpec(409, False, "旧资料副本不一致，请先查看修复预览。"),
    WorkbenchCode.DEPENDENCY_UNAVAILABLE: WorkbenchErrorSpec(503, False, "索引或文档解析依赖不可用。"),
    WorkbenchCode.INVALID_MODEL_OUTPUT: WorkbenchErrorSpec(502, True, "模型返回的结果无法校验。"),
    WorkbenchCode.OUTPUT_TRUNCATED: WorkbenchErrorSpec(502, True, "模型输出被截断，内容不完整。"),
    WorkbenchCode.EMPTY_MODEL_OUTPUT: WorkbenchErrorSpec(502, True, "模型返回空内容。"),
    WorkbenchCode.PROVIDER_UNAVAILABLE: WorkbenchErrorSpec(503, True, "索引服务暂时不可用，请重试。"),
    WorkbenchCode.STORAGE_ERROR: WorkbenchErrorSpec(500, True, "本地资料读写失败，请重试。"),
    WorkbenchCode.INTERNAL_ERROR: WorkbenchErrorSpec(500, True, "任务遇到未分类错误，请重试或查看诊断。"),
    WorkbenchCode.PROVIDER_AUTH: WorkbenchErrorSpec(503, False, "模型服务鉴权失败，请检查当前模型配置。"),
    WorkbenchCode.BUDGET_EXHAUSTED: WorkbenchErrorSpec(422, False, "本次任务的有界调用或输出预算已耗尽，请缩小范围后继续。"),
    WorkbenchCode.QUALITY_REVIEW_REQUIRED: WorkbenchErrorSpec(409, False, "PDF 页面存在乱码或缺失文本，需显式确认后才能继续学习提取。"),
    WorkbenchCode.FORMULA_REVIEW_REQUIRED: WorkbenchErrorSpec(409, False, "该教材仍是草稿，请在教材核对页面确认后发布。"),
    WorkbenchCode.EMBEDDING_CONFIG: WorkbenchErrorSpec(503, False, "嵌入端点、模型或协议不匹配，请检查嵌入设置。"),
    WorkbenchCode.EMBEDDING_AUTH: WorkbenchErrorSpec(503, False, "嵌入服务鉴权失败，请检查当前服务的密钥。"),
    WorkbenchCode.RATE_LIMITED: WorkbenchErrorSpec(429, True, "索引服务被限流，请稍后重试。"),
    WorkbenchCode.REQUEST_TIMEOUT: WorkbenchErrorSpec(504, True, "索引请求超时，请重试。"),
    WorkbenchCode.PARSER_UNAVAILABLE: WorkbenchErrorSpec(503, False, "文档解析器不可用或未就绪，请检查文档解析设置。"),
    WorkbenchCode.PARSE_FAILED: WorkbenchErrorSpec(422, False, "文档无法解析，请检查格式或更换解析引擎后重试。"),
    WorkbenchCode.SOURCE_MISSING: WorkbenchErrorSpec(409, False, "所选资料缺少可读取来源，请先解析/OCR 或重新选择资料。"),
    WorkbenchCode.ARTIFACT_INVALID: WorkbenchErrorSpec(500, True, "索引产物未通过校验，请重试索引。"),
    WorkbenchCode.VISION_UNAVAILABLE: WorkbenchErrorSpec(503, False, "视觉模型不可用，无法识别图片题目。"),
    WorkbenchCode.DOC_NOT_FOUND: WorkbenchErrorSpec(404, False, "当前科目中没有这份文档候选或资源。"),
    WorkbenchCode.DOC_REVISION_CONFLICT: WorkbenchErrorSpec(409, False, "文档版本或当前正文已变化，请刷新后重试。"),
    WorkbenchCode.DOC_SOURCE_CHANGED: WorkbenchErrorSpec(409, True, "原件字节已变化，未生成或采用候选。"),
    WorkbenchCode.DOC_BUSY: WorkbenchErrorSpec(409, True, "该材料正在识别或正文正在写入，请稍后重试。"),
    WorkbenchCode.DOC_REVIEW_REQUIRED: WorkbenchErrorSpec(409, False, "候选仍有关键质量告警，需要针对当前摘要明确确认。"),
    WorkbenchCode.DOC_UNSUPPORTED: WorkbenchErrorSpec(415, False, "当前解析方式不支持该格式或所选范围。"),
    WorkbenchCode.DOC_LIMIT_EXCEEDED: WorkbenchErrorSpec(413, False, "源文件、候选正文、资源或页数超出上限。"),
    WorkbenchCode.DOC_PARSER_UNAVAILABLE: WorkbenchErrorSpec(503, False, "文档解析器或所需依赖当前不可用。"),
    WorkbenchCode.DOC_ARTIFACT_INVALID: WorkbenchErrorSpec(422, False, "候选产物未通过摘要、封存或内容校验。"),
    WorkbenchCode.DOC_BUDGET_EXHAUSTED: WorkbenchErrorSpec(422, False, "本次识别请求超出允许的页数或资源预算。"),
    WorkbenchCode.DOC_NO_PROBLEM_PAGES: WorkbenchErrorSpec(422, False, "没有需要重新识别的问题页。"),
    WorkbenchCode.DOC_MIGRATION_REQUIRED: WorkbenchErrorSpec(
        409,
        False,
        "该材料已有权威识别版本，请从文档核对面板创建视觉候选；旧页 OCR 不会写入 overlay。",
    ),
    WorkbenchCode.COURSE_CONFLICT: WorkbenchErrorSpec(
        409,
        False,
        "目录节点仍有子节点或材料绑定，请显式重挂或解绑。",
    ),
    WorkbenchCode.CONCEPT_CONFLICT: WorkbenchErrorSpec(
        409,
        False,
        "概念已发生合并、拆分或撤销冲突，请刷新后重试。",
    ),
    WorkbenchCode.CONCEPT_AMBIGUOUS: WorkbenchErrorSpec(
        409,
        False,
        "该旧概念已拆分到多个概念，请先明确选择目标。",
    ),
    WorkbenchCode.CONCEPT_NOT_FOUND: WorkbenchErrorSpec(
        404,
        False,
        "当前科目中没有这个概念。",
    ),
    WorkbenchCode.QUESTION_INCOMPLETE: WorkbenchErrorSpec(
        409,
        False,
        "原题缺少可核验的必要条件，不能标记为完整。",
    ),
    WorkbenchCode.RELATION_CONFLICT: WorkbenchErrorSpec(
        409,
        False,
        "关系会形成循环或不满足端点约束，已拒绝。",
    ),
    WorkbenchCode.REVIEW_CONFLICT: WorkbenchErrorSpec(
        409,
        False,
        "审核批次成员或来源版本已变化，请重新预览后确认。",
    ),
    WorkbenchCode.DOCUMENT_PAIR_NOT_FOUND: WorkbenchErrorSpec(
        404, False, "当前科目中没有这个双格式配对，请刷新后重试。"
    ),
    WorkbenchCode.DOCUMENT_PAIR_CONFLICT: WorkbenchErrorSpec(
        409, False, "该来源已属于另一个配对，或配对版本已变化；请先解除原配对并刷新。"
    ),
    WorkbenchCode.DOCUMENT_PAIR_PROJECT_CONFLICT: WorkbenchErrorSpec(
        409, False, "两个来源的项目归属不一致。请先统一或移出资料项目，系统不会自动搬动项目成员。"
    ),
    WorkbenchCode.DOCUMENT_PAIR_SOURCE_UNAVAILABLE: WorkbenchErrorSpec(
        409, True, "配对来源已删除、替换或不可读；请更换来源或解除配对，系统不会静默改用另一种格式。"
    ),
    WorkbenchCode.DOCUMENT_ALIGNMENT_STALE: WorkbenchErrorSpec(
        409, True, "来源内容或对齐版本已变化，旧确认不能沿用；请刷新并重新生成或修正对齐。"
    ),
    WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID: WorkbenchErrorSpec(
        400, False, "对齐映射不完整或区域坐标不可核对，请检查后重试。"
    ),
    WorkbenchCode.DOCUMENT_FUSION_NOT_READY: WorkbenchErrorSpec(
        409, False, "统一正文还没有可融合的已确认对齐，请先核对页面/区域对应关系。"
    ),
    WorkbenchCode.DOCUMENT_FUSION_STALE: WorkbenchErrorSpec(
        409, True, "来源、对齐或已采用版本已变化，旧融合结果不能继续采用；请刷新后重新生成。"
    ),
    WorkbenchCode.DOCUMENT_FUSION_INVALID: WorkbenchErrorSpec(
        400, False, "融合请求不完整或候选已变化，请刷新后重试。"
    ),
    WorkbenchCode.DOCUMENT_FUSION_KB_UNAVAILABLE: WorkbenchErrorSpec(
        409, False, "主来源还没有可用的科目内知识库准备结果；请先准备主来源，系统不会另建跨科目存储。"
    ),
    WorkbenchCode.DOCUMENT_FUSION_JOB_NOT_FOUND: WorkbenchErrorSpec(
        404, False, "当前科目中没有这个融合补读任务。"
    ),
    WorkbenchCode.DOCUMENT_FUSION_JOB_BUSY: WorkbenchErrorSpec(
        409, True, "该融合资料已有补读任务进行中，请稍后重试。"
    ),
    WorkbenchCode.DOCUMENT_QUALITY_GAP: WorkbenchErrorSpec(
        409, True, "内容清单显示仍有缺漏或可疑短缺；请补齐或明确接受部分发布。"
    ),
    WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID: WorkbenchErrorSpec(
        400, False, "质量补读计划请求不完整或已过期，请刷新后重试。"
    ),
    WorkbenchCode.DOCUMENT_QUALITY_JOB_NOT_FOUND: WorkbenchErrorSpec(
        404, False, "质量审查任务不存在。"
    ),
    WorkbenchCode.DOCUMENT_QUALITY_JOB_BUSY: WorkbenchErrorSpec(
        409, True, "该材料或配对已有质量审查任务在进行中。"
    ),
}


class WorkbenchError(Exception):
    """One typed workbench failure; the cause stays server-side."""

    def __init__(
        self,
        code: WorkbenchCode,
        *,
        detail: str = "",
        retryable: bool | None = None,
        cause: BaseException | None = None,
    ) -> None:
        self.code = code
        self.spec = SPECS[code]
        self.detail = detail
        self.retryable = self.spec.retryable if retryable is None else bool(retryable)
        self.cause = cause
        super().__init__(f"{_PREFIX}{code.value}: {self.spec.message}")

    @property
    def status_code(self) -> int:
        return self.spec.status

    def public(self) -> dict[str, Any]:
        message = self.spec.message
        if (
            self.code in {
                WorkbenchCode.INVALID_INPUT,
                WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID,
                WorkbenchCode.DOCUMENT_PAIR_PROJECT_CONFLICT,
                WorkbenchCode.DOCUMENT_PAIR_CONFLICT,
                WorkbenchCode.DOCUMENT_FUSION_NOT_READY,
                WorkbenchCode.DOCUMENT_FUSION_INVALID,
                WorkbenchCode.DOCUMENT_FUSION_KB_UNAVAILABLE,
                WorkbenchCode.DOCUMENT_QUALITY_GAP,
                WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID,
            }
            # A whole-page exam action must name the rows it refused to
            # rebind.  Keep this exception narrow: ordinary revision conflicts
            # still expose only the fixed message.
            or (self.code == WorkbenchCode.REVISION_CONFLICT
                and (self.detail.startswith("整页操作无法安全保留")
                 or self.detail.startswith("本页仍有")
                 or self.detail.startswith("整页候选仍混入")))
        ) and self.detail:
            message = _single_line(self.detail)[:240] or message
        return {
            "detail": message,
            "error": {
                "code": f"{_PREFIX}{self.code.value}",
                "message": message,
                "retryable": self.retryable,
            },
        }

    def http(self) -> HTTPException:
        return HTTPException(status_code=self.status_code, detail=self.public())


def public_error(code: WorkbenchCode, *, retryable: bool | None = None) -> dict[str, Any]:
    spec = SPECS[code]
    return {
        "detail": spec.message,
        "error": {
            "code": f"{_PREFIX}{code.value}",
            "message": spec.message,
            "retryable": spec.retryable if retryable is None else bool(retryable),
        },
    }


def error_response(exc: WorkbenchError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=exc.public())


def _single_line(value: object) -> str:
    return _CONTROL.sub(" ", str(value or "")).strip()[:1000]


__all__ = [
    "SPECS",
    "WorkbenchCode",
    "WorkbenchError",
    "WorkbenchErrorSpec",
    "error_response",
    "public_error",
]


_TASK_CODE_MAP = {
    "embedding_config": WorkbenchCode.EMBEDDING_CONFIG,
    "embedding_configuration": WorkbenchCode.EMBEDDING_CONFIG,
    "embedding_protocol": WorkbenchCode.EMBEDDING_CONFIG,
    "graphrag_embedding_endpoint_failed": WorkbenchCode.EMBEDDING_CONFIG,
    "graphrag_model_incompatible": WorkbenchCode.EMBEDDING_CONFIG,
    "embedding_auth": WorkbenchCode.EMBEDDING_AUTH,
    "authentication_failed": WorkbenchCode.EMBEDDING_AUTH,
    "graphrag_model_authentication_failed": WorkbenchCode.EMBEDDING_AUTH,
    "rate_limited": WorkbenchCode.RATE_LIMITED,
    "graphrag_model_rate_limited": WorkbenchCode.RATE_LIMITED,
    "graphrag_embedding_rate_limited": WorkbenchCode.RATE_LIMITED,
    "request_timeout": WorkbenchCode.REQUEST_TIMEOUT,
    "timeout": WorkbenchCode.REQUEST_TIMEOUT,
    "parser_unavailable": WorkbenchCode.PARSER_UNAVAILABLE,
    "parse_failed": WorkbenchCode.PARSE_FAILED,
    "source_changed": WorkbenchCode.SOURCE_CHANGED,
    "source_missing": WorkbenchCode.SOURCE_MISSING,
    "source_unavailable": WorkbenchCode.SOURCE_UNAVAILABLE,
    "artifact_invalid": WorkbenchCode.ARTIFACT_INVALID,
    "artifact_verification_failed": WorkbenchCode.ARTIFACT_INVALID,
    "storage_error": WorkbenchCode.STORAGE_ERROR,
    "provider_unavailable": WorkbenchCode.PROVIDER_UNAVAILABLE,
    "provider_transport": WorkbenchCode.PROVIDER_UNAVAILABLE,
    "vision_unavailable": WorkbenchCode.VISION_UNAVAILABLE,
}


def failure_code_for_exception(exc: BaseException | None) -> str:
    """Return one stable internal code without reading untrusted exception text.

    This narrow function is shared by the KB reindex task (which stores the code
    in trusted task metadata) and the workbench worker. It deliberately never
    inspects a provider body, URL or traceback.
    """
    if isinstance(exc, WorkbenchError):
        return exc.code.value
    if exc is None:
        return WorkbenchCode.PROVIDER_UNAVAILABLE.value
    name = type(exc).__name__
    status = getattr(exc, "status", None)
    if not isinstance(status, int):
        status = getattr(exc, "status_code", None)
    if name == "EmbeddingConfigurationError" or name in {"ProtocolError"}:
        return WorkbenchCode.EMBEDDING_CONFIG.value
    if name in {"EmbeddingProviderError", "ProviderError", "LLMProviderError"}:
        if status in (401, 403):
            return WorkbenchCode.EMBEDDING_AUTH.value
        if status == 429:
            return WorkbenchCode.RATE_LIMITED.value
        if status in (408, 504):
            return WorkbenchCode.REQUEST_TIMEOUT.value
        if status in (400, 404, 422):
            return WorkbenchCode.EMBEDDING_CONFIG.value
        return WorkbenchCode.PROVIDER_UNAVAILABLE.value
    if name in {"ParserError", "DocumentExtractionError", "UnsupportedDocumentError"}:
        return WorkbenchCode.PARSER_UNAVAILABLE.value
    if name in {"CorruptDocumentError", "EmptyDocumentError"}:
        return WorkbenchCode.PARSE_FAILED.value
    if isinstance(exc, (TimeoutError,)):
        return WorkbenchCode.REQUEST_TIMEOUT.value
    if isinstance(exc, FileNotFoundError):
        return WorkbenchCode.SOURCE_MISSING.value
    if isinstance(exc, PermissionError):
        return WorkbenchCode.STORAGE_ERROR.value
    if isinstance(exc, OSError):
        return WorkbenchCode.STORAGE_ERROR.value
    if name in {"JSONDecodeError", "ValidationError"}:
        return WorkbenchCode.ARTIFACT_INVALID.value
    if status in (401, 403):
        return WorkbenchCode.EMBEDDING_AUTH.value
    if status == 429:
        return WorkbenchCode.RATE_LIMITED.value
    if status in (408, 504):
        return WorkbenchCode.REQUEST_TIMEOUT.value
    if name in {"LLMProviderTransportError", "ConnectionError"}:
        return WorkbenchCode.PROVIDER_UNAVAILABLE.value
    return WorkbenchCode.INTERNAL_ERROR.value


def failure_spec(
    exc: BaseException | None = None,
    *,
    task_error_code: str = "",
) -> tuple[WorkbenchCode, WorkbenchErrorSpec]:
    """Resolve a safe category from a trusted task code or a typed exception."""
    raw = str(task_error_code or "").strip()
    if raw.startswith(_PREFIX):
        raw = raw[len(_PREFIX):]
    if raw in _TASK_CODE_MAP:
        code = _TASK_CODE_MAP[raw]
    elif raw in {item.value for item in WorkbenchCode}:
        code = WorkbenchCode(raw)
    else:
        code = WorkbenchCode(failure_code_for_exception(exc))
    return code, SPECS[code]


def failure_message(
    exc: BaseException | None = None,
    *,
    task_error_code: str = "",
) -> tuple[str, str, bool]:
    """Return ``(public_code, fixed_message, retryable)`` for a job record."""
    code, spec = failure_spec(exc, task_error_code=task_error_code)
    return f"{_PREFIX}{code.value}", spec.message, spec.retryable


__all__ += [
    "failure_code_for_exception",
    "failure_message",
    "failure_spec",
]
