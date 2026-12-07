"""Immutable, content-addressed storage for server-assembled textbook revisions."""
import hashlib
import json
import re

from . import json_store

MAX_SEGMENT_BLOCKS = 128
TARGET_BYTES = 128 * 1024
MAX_SEGMENT_BYTES = 16 * 1024 * 1024
MAX_REVISION_BYTES = 64 * 1024 * 1024


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()


def _invalid(detail):
    return json_store.corrupt_error("material_text_revisions", detail)


def _segment_path(path, digest):
    return json_store.confined(path.parent, path.parent / "segments" / (digest + ".json"))


def _read(path, digest):
    storage = _segment_path(path, digest)
    if not storage.is_file() or storage.stat().st_size > MAX_SEGMENT_BYTES:
        raise _invalid("教材正文分段缺失或超过大小上限")
    raw = storage.read_bytes()
    obj = json_store._strict_loads(raw.decode("utf-8"), source=storage)
    if not isinstance(obj, list) or not 0 < len(obj) <= MAX_SEGMENT_BLOCKS:
        raise _invalid("教材正文分段块数量非法")
    if hashlib.sha256(_encode(obj)).hexdigest() != digest:
        raise _invalid("教材正文分段校验失败")
    return obj


def write(path, revision):
    refs = []
    stored_size = 0
    batch = []
    size = 2
    directory = json_store.confined(path.parent, path.parent / "segments")
    json_store.make_directory(directory)

    def flush():
        nonlocal stored_size
        if not batch:
            return
        data = _encode(batch)
        if len(data) > MAX_SEGMENT_BYTES:
            raise _invalid("教材正文块超过分段大小上限")
        digest = hashlib.sha256(data).hexdigest()
        target = _segment_path(path, digest)
        if target.exists():
            _read(path, digest)
        else:
            json_store.atomic_write_list(target, list(batch))
        stored_size += target.stat().st_size
        if stored_size > MAX_REVISION_BYTES:
            raise _invalid("教材正文分段总量超过上限")
        refs.append(digest)
        batch.clear()

    for block in revision["blocks"]:
        length = len(_encode(block)) + 1
        if batch and (len(batch) >= MAX_SEGMENT_BLOCKS or size + length > TARGET_BYTES):
            flush()
            size = 2
        batch.append(block)
        size += length
    flush()
    header = {key: value for key, value in revision.items() if key != "blocks"}
    json_store.atomic_write_object(path, {**header, "block_segments": refs})


def expand(path, header, *, max_blocks, max_characters):
    if not isinstance(header, dict) or "block_segments" not in header:
        return header
    refs = header["block_segments"]
    if ("blocks" in header or not isinstance(refs, list) or len(refs) > max_blocks
            or header.get("server_assembly") not in {"textbook_segments_v1", "teaching_figure_patch_v1"}):
        raise _invalid("教材正文分段目录非法")
    blocks = []
    size = chars = 0
    for digest in refs:
        if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            raise _invalid("教材正文分段摘要非法")
        segment = _read(path, digest)
        size += _segment_path(path, digest).stat().st_size
        chars += sum(len(b.get("text", "")) for b in segment if isinstance(b, dict) and isinstance(b.get("text"), str))
        if size > MAX_REVISION_BYTES or chars > max_characters:
            raise _invalid("教材正文分段总量超过上限")
        blocks.extend(segment)
        if len(blocks) > max_blocks:
            raise _invalid("教材正文块数量超过上限")
    return {**{key: val for key, val in header.items() if key != "block_segments"}, "blocks": blocks}
