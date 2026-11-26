"""DL-01 public lesson shapes and command validation.

Grouping metadata never becomes teacher evidence. IDs identify recordings,
not transcript hashes: two recordings with identical text remain independent.
"""

from __future__ import annotations

from datetime import date as calendar_date
import hashlib
import json
import re
from typing import Any, Mapping

from deeptutor.subjects.material_presentation import MAX_NOTE, MAX_TITLE
from deeptutor.subjects.workbench_contracts import LECTURE_ID_RE, require_revision
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

SCHEMA_VERSION = 1
LESSON_ID_RE = re.compile(r"^lsn_[A-Za-z0-9_-]{1,100}$")
ACTIVITIES = frozenset({"teaching", "break", "quiz", "unspecified"})
LESSON_FIELDS = frozenset({
    "lesson_id", "subject_id", "revision", "title", "date", "note", "members",
    "created_at", "updated_at", "dissolved_at",
})
MEMBER_FIELDS = frozenset({"lecture_id", "order", "label", "note", "activity"})


def invalid(message: str) -> WorkbenchError:
    return WorkbenchError(WorkbenchCode.INVALID_INPUT, detail=message)


def text(value: Any, what: str, *, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        raise invalid(f"{what}须为文本，请检查后重试。")
    value = value.strip()
    if not value and not nullable:
        raise invalid(f"请填写{what}。")
    if len(value) > MAX_TITLE:
        raise invalid(f"{what}不能超过 {MAX_TITLE} 个字符，请缩短后重试。")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise invalid(f"{what}含有控制字符，请删除后重试。")
    return value or None


def note(value: Any) -> str:
    if not isinstance(value, str):
        raise invalid("备注须为文本，请检查后重试。")
    if len(value) > MAX_NOTE:
        raise invalid(f"备注不能超过 {MAX_NOTE} 个字符，请缩短后重试。")
    if any((ord(char) < 32 and char not in "\n\t") or ord(char) == 127 for char in value):
        raise invalid("备注含有控制字符，请删除后重试。")
    return value


def lesson_date(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
        raise invalid("日期须使用 YYYY-MM-DD 格式，请检查后重试。")
    try:
        calendar_date.fromisoformat(value)
    except ValueError:
        raise invalid("日期不存在，请检查后重试。") from None
    return value


def lecture_id(value: Any) -> str:
    if not isinstance(value, str) or LECTURE_ID_RE.fullmatch(value) is None:
        raise invalid("录音编号无效，请刷新来源列表后重新选择。")
    return value


def member(value: Any, *, order: int) -> dict:
    if not isinstance(value, Mapping) or set(value) - MEMBER_FIELDS:
        raise invalid("录音成员字段无效，请刷新后重新选择。")
    if "order" in value and (type(value["order"]) is not int or value["order"] != order):
        raise invalid("录音顺序须从 0 开始连续排列，请提交完整的新顺序。")
    activity = value.get("activity", "unspecified")
    if not isinstance(activity, str) or activity not in ACTIVITIES:
        raise invalid("活动类型无效，请选择授课、休息、测验或未指定。")
    return {
        "lecture_id": lecture_id(value.get("lecture_id")),
        "order": order,
        "label": text(value.get("label"), "录音标签", nullable=True),
        "note": note(value.get("note", "")),
        "activity": activity,
    }


def members(value: Any) -> list[dict]:
    if not isinstance(value, list):
        raise invalid("录音成员须为列表，请检查后重试。")
    result = [member(item, order=index) for index, item in enumerate(value)]
    ids = [item["lecture_id"] for item in result]
    if len(ids) != len(set(ids)):
        raise invalid("同一课时不能重复加入同一录音，请移除重复项。")
    return result


def lecture_ids(value: Any) -> list[str]:
    if not isinstance(value, list) or not value:
        raise invalid("请至少选择一份录音。")
    result = [lecture_id(item) for item in value]
    if len(result) != len(set(result)):
        raise invalid("录音编号重复，请移除重复项后重试。")
    return result


def lesson_changes(value: Any) -> dict:
    if not isinstance(value, Mapping) or not value or set(value) - {"title", "date", "note"}:
        raise invalid("请提交要修改的标题、日期或备注。")
    result = {}
    if "title" in value:
        result["title"] = text(value["title"], "课时标题")
    if "date" in value:
        result["date"] = lesson_date(value["date"])
    if "note" in value:
        result["note"] = note(value["note"])
    return result


def stable_lesson_id(subject_id: str, recording_id: str) -> str:
    return "lsn_" + hashlib.sha256(f"{subject_id}\0{recording_id}".encode()).hexdigest()[:32]


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def lesson_view(record: Mapping[str, Any], *, projection_only: bool = False) -> dict:
    """Whitelist public fields; neither receipts nor host paths cross this DTO."""
    out = {key: record.get(key) for key in LESSON_FIELDS}
    out["members"] = [dict(item) for item in record.get("members", [])]
    out["projection_only"] = projection_only
    validate_public_lesson(out)
    return out


def validate_public_lesson(value: Any) -> dict:
    if not isinstance(value, dict) or set(value) != LESSON_FIELDS | {"projection_only"}:
        raise invalid("课时记录字段不完整，请刷新后重试。")
    if not isinstance(value["lesson_id"], str) or LESSON_ID_RE.fullmatch(value["lesson_id"]) is None:
        raise invalid("课时编号无效，请刷新后重试。")
    require_revision(value["revision"])
    if not isinstance(value["subject_id"], str) or not value["subject_id"]:
        raise invalid("科目编号无效，请重新打开科目。")
    # Historical lecture titles permit 255 characters. Preserve their exact
    # title on the compatibility projection; newly authored metadata uses 200.
    title = value["title"]
    if not isinstance(title, str) or not title.strip() or len(title) > 255:
        raise invalid("课时标题无效，请检查后重试。")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", title):
        raise invalid("课时标题含有控制字符，请删除后重试。")
    lesson_date(value["date"])
    note(value["note"])
    if members(value["members"]) != value["members"]:
        raise invalid("课时成员字段不完整，请刷新后重试。")
    if type(value["projection_only"]) is not bool:
        raise invalid("课时兼容状态无效，请刷新后重试。")
    for field in ("created_at", "updated_at"):
        if not isinstance(value[field], str):
            raise invalid("课时时间字段无效，请刷新后重试。")
    if value["dissolved_at"] is not None and not isinstance(value["dissolved_at"], str):
        raise invalid("课时解散时间无效，请刷新后重试。")
    return value
