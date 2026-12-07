"""Read PPTX embedded formula objects and recover local MathML/text.

This module is deliberately read-only and bounded.  OOXML is inspected without
executing macros or OLE objects; OLE Compound File streams are read in memory.
The v3/v5 decoders are optional local dependencies and never call a model.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import io
import json
from pathlib import Path
import posixpath
import re
from typing import Any, Mapping
from xml.etree import ElementTree as ET
import zipfile

from defusedxml.ElementTree import fromstring as safe_xml

from deeptutor.services.parsing import office_math

LEGACY_EXTRACTOR_VERSION = "pptx-formula-objects-v2"
LIMITS_EXTRACTOR_VERSION = "pptx-formula-objects-v3"
EXTRACTOR_VERSION = "pptx-formula-objects-v4"
READABLE_VERSIONS = {LEGACY_EXTRACTOR_VERSION, LIMITS_EXTRACTOR_VERSION, EXTRACTOR_VERSION}
MAX_OBJECT_BYTES = 8 * 1024 * 1024
MAX_XML_DEPTH = 80
MAX_OBJECTS = 2000

_NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
}


def _local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) and "}" in tag else str(tag or "")


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _safe_member(name: str) -> str | None:
    name = posixpath.normpath(name.lstrip("/"))
    if not name.startswith("ppt/") or name.startswith("../") or "/../" in name:
        return None
    return name


def _rels(zf: zipfile.ZipFile, member: str) -> dict[str, str]:
    directory, filename = posixpath.split(member)
    rel_name = posixpath.join(directory, "_rels", filename + ".rels")
    try:
        root = safe_xml(_read_member(zf, rel_name))
    except Exception:
        return {}
    return {
        str(node.get("Id")): str(node.get("Target") or "")
        for node in root
        if node.get("Id") and str(node.get("TargetMode") or "").lower() != "external"
    }


def _ordered_slides(zf: zipfile.ZipFile) -> list[str | None]:
    from deeptutor.utils.document_images import pptx_ordered_slide_names

    return list(pptx_ordered_slide_names(zf))


def _version_from_stream(stream: bytes) -> tuple[str, str | None]:
    version = stream[28] if len(stream) > 28 else None
    return (f"mtef_v{version}", f"MTEF{version}") if version in (2, 3, 5) else ("unknown", None)


def _read_member(zf, name):
    info = zf.getinfo(name)
    if info.file_size > MAX_OBJECT_BYTES:
        raise ValueError("package member too large")
    return zf.read(info)


def _mathml_to_text(xml_text: str) -> tuple[str, bool]:
    try:
        root = safe_xml(xml_text)
    except Exception:
        return "", False
    complete = _local(root.tag) == "math"

    def render(node, depth=0):
        nonlocal complete
        tag = _local(node.tag)
        if depth > MAX_XML_DEPTH:
            complete = False
            return "⟦…⟧"
        children = [c for c in node if _local(c.tag) not in {"annotation", "annotation-xml"}]
        args = [render(c, depth + 1) for c in children]
        if tag in {"mi", "mn", "mo", "mtext", "ms"}:
            token = node.text or ""
            if not token.strip() or children or re.search(r"[\x00-\x1f\uFFFD\uE000-\uF8FF]", token):
                complete = False
            # Generated commands come only from known structures. Characters
            # in a token remain literal (especially braces in set notation).
            if tag in {"mtext", "ms"} and not token.isdecimal():
                escaped = "".join(
                    r"\textbackslash{}"
                    if c == "\\"
                    else r"\textasciicircum{}"
                    if c == "^"
                    else r"\textasciitilde{}"
                    if c == "~"
                    else "\\" + c
                    if c in "{}%$&#_"
                    else c
                    for c in token
                )
                return r"\text{" + escaped + "}"
            return office_math.math_token_text(token)
        if tag in {"math", "mrow", "semantics", "mtd", "mstyle", "mpadded"}:
            if tag in {"mstyle", "mpadded"} and node.attrib:
                complete = False
            return "".join(args)
        if tag == "mspace":
            return " "
        if tag == "mfenced":
            sep = "".join(node.get("separators", ",").split())

            def fence(c):
                return "\\" + c if c in {"{", "}"} else c

            return (
                fence(node.get("open", "("))
                + "".join(
                    (sep[min(i - 1, len(sep) - 1)] if i and sep else "") + a
                    for i, a in enumerate(args)
                )
                + fence(node.get("close", ")"))
            )
        if tag == "mtable" and args and all(_local(c.tag) == "mtr" for c in children):
            if len({len(c) for c in children}) != 1:
                complete = False
            return r"\begin{matrix}" + r" \\ ".join(args) + r"\end{matrix}"
        if tag == "mtr" and args and all(_local(c.tag) == "mtd" for c in children):
            return " & ".join(args)
        if tag == "msqrt" and any(args):
            return r"\sqrt{" + "".join(args) + "}"
        if len(args) == 2 and all(args):
            x, y = args
            if tag == "mroot":
                return rf"\sqrt[{y}]{{{x}}}"
            if tag == "mfrac":
                return rf"\frac{{{x}}}{{{y}}}"
            if tag in {"msub", "msup"}:
                return "{" + x + "}" + ("_" if tag == "msub" else "^") + "{" + y + "}"
            if tag in {"mover", "munder"}:
                return (r"\overset" if tag == "mover" else r"\underset") + "{" + y + "}{" + x + "}"
        if len(args) == 3 and all(args) and tag in {"msubsup", "munderover"}:
            x, y, z = args
            if tag == "munderover":
                return rf"\overset{{{z}}}{{\underset{{{y}}}{{{x}}}}}"
            return rf"{{{x}}}_{{{y}}}^{{{z}}}"
        complete = False
        return "⟦" + "".join(args) + "⟧"

    text = render(root).strip()
    return text, complete and bool(text)


def _v5_body_complete(payload):
    from mathtypejx.mtef.mathml import _skip_stream_header
    from mathtypejx.mtef.records5 import parse_equation
    from mathtypejx.mtef.stream import ByteStream

    reader = ByteStream(payload)
    _skip_stream_header(reader, 5)
    result = parse_equation(reader)
    # Check the declared end and inspect the actual record tree. An unknown
    # template may still have been flattened by the upstream stylesheet.
    body = result.get("equation")
    if not body or payload[reader.position :] != b"\0":
        return False
    pending = [body]
    while pending:
        record = pending.pop()
        if isinstance(record, list):
            pending.extend(record)
        elif isinstance(record, dict):
            if str(record.get("selector", "")).startswith("tmUNKNOWN"):
                return False
            pending.extend(v for v in record.values() if isinstance(v, (dict, list)))
    return True


def _decode_ole(blob: bytes) -> dict[str, Any]:
    try:
        import olefile
    except Exception:
        return {"kind": "ole_object", "status": "failed", "reason": "ole_reader_unavailable"}
    try:
        ole = olefile.OleFileIO(io.BytesIO(blob))
    except Exception:
        return {"kind": "ole_object", "status": "failed", "reason": "ole_invalid"}
    try:
        names = ["/".join(row) for row in ole.listdir()]
        stream_name = next(
            (
                name
                for name in names
                if name.split("/")[-1] in {"Equation Native", "EquationNative", "Equation"}
            ),
            None,
        )
        if stream_name is None:
            stream_name = next(
                (name for name in names if "Equation Native" in name.split("/")[-1]), None
            )
        if stream_name is None:
            return {
                "kind": "ole_object",
                "status": "not_formula",
                "reason": "no_equation_native_stream",
                "streams": names[:20],
            }
        stream = ole.openstream(stream_name).read()
    except Exception:
        return {"kind": "ole_object", "status": "failed", "reason": "ole_stream_unreadable"}
    finally:
        try:
            ole.close()
        except Exception:
            pass
    if len(stream) > MAX_OBJECT_BYTES:
        return {"kind": "ole_formula", "status": "failed", "reason": "object_too_large"}
    version, _marker = _version_from_stream(stream)
    declared = int.from_bytes(stream[8:12], "little") if stream[:2] == b"\x1c\x00" else 0
    if declared > len(stream) - 28:
        return {"kind": "ole_formula", "status": "failed", "reason": "mtef_truncated"}
    # A declared object length identifies container padding. Without one the
    # decoder must account for the whole stream, including any zero tail.
    payload = stream[28 : 28 + declared] if declared else stream[28:]
    clean_padding = not any(stream[28 + declared :]) if declared else True
    if version == "mtef_v5":
        try:
            from mathtypejx.mtef import mtef_to_mathml
        except Exception:
            return {
                "kind": "ole_formula",
                "status": "failed",
                "reason": "mtef_v5_decoder_unavailable",
                "mtef_version": 5,
            }
        try:
            mathml = mtef_to_mathml(blob)
        except Exception:
            mathml = None
        if not mathml:
            return {
                "kind": "ole_formula",
                "status": "failed",
                "reason": "mtef_v5_decode_failed",
                "mtef_version": 5,
            }
        text, complete = _mathml_to_text(mathml)
        try:
            consumed = _v5_body_complete(payload) and clean_padding
        except Exception:
            consumed = False
        complete = complete and consumed
        return {
            "kind": "ole_formula",
            "status": "verified" if complete else "partial",
            "reason": "" if complete else ("mtef_unconsumed" if not consumed else "mathml_partial"),
            "mtef_version": 5,
            "decoder_version": "mathtypejx@7d90e72",
            "render_text": text,
            "mathml": mathml[:200000],
        }
    if version in {"mtef_v3", "mtef_v2"}:
        try:
            from deeptutor.services.parsing.mtef3_limits import EquationNativeParser
        except Exception:
            return {
                "kind": "ole_formula",
                "status": "failed",
                "reason": "mtef_v3_decoder_unavailable",
                "mtef_version": 3 if version == "mtef_v3" else 2,
            }
        try:
            parser = EquationNativeParser(payload)
            result = parser.parse()
            mathml = str(getattr(result, "mathml_text", "") or "")
            parsed_bytes = int(getattr(result, "parsed_bytes", 0) or 0)
            payload_bytes = int(getattr(result, "mtef_payload_bytes", 0) or 0)
        except Exception:
            return {
                "kind": "ole_formula",
                "status": "failed",
                "reason": "mtef_v3_decode_failed",
                "mtef_version": 3,
            }
        if not mathml or parsed_bytes <= 0 or payload_bytes <= 0 or parsed_bytes > payload_bytes:
            return {
                "kind": "ole_formula",
                "status": "failed",
                "reason": "mtef_v3_incomplete",
                "mtef_version": 3,
            }
        text, complete = _mathml_to_text(mathml)
        consumed = parsed_bytes == payload_bytes and clean_padding
        complete = complete and consumed
        return {
            "kind": "ole_formula",
            "status": "verified" if complete else "partial",
            "reason": "" if complete else ("mtef_unconsumed" if not consumed else "mathml_partial"),
            "mtef_version": int(getattr(result, "mtef_version", 3) or 3),
            "corrected_limits": parser.corrected_limits,
            **({"corrected_square_roots": parser.corrected_square_roots} if getattr(parser, "corrected_square_roots", 0) else {}),
            "decoder_version": (
                "document-equation-migration@4024fe5+selflearn-roots-v1" if getattr(parser, "corrected_square_roots", 0) else
                "document-equation-migration@4024fe5+selflearn-limits-v1"
                if version == "mtef_v3" else "document-equation-migration@4024fe5"
            ),
            "render_text": text,
            "mathml": mathml[:200000],
        }
    return {
        "kind": "ole_formula",
        "status": "failed",
        "reason": "mtef_version_unknown",
        "mtef_version": None,
    }


def _related(member, target, folder, zf):
    if not target or "\\" in target or ":" in target:
        return None
    name = _safe_member(
        target if target.startswith("/") else posixpath.join(posixpath.dirname(member), target)
    )
    return name if name and name.startswith(folder + "/") and name in zf.NameToInfo else None


def _occurrences(root):
    """Choose one physical representation, while keeping its fallback picture."""

    def walk(node, path, parents, alternate=None):
        if len(parents) > MAX_XML_DEPTH:
            raise ValueError("slide XML too deep")
        tag = _local(node.tag)
        if tag == "AlternateContent":
            choices = list(node)
            for branch in choices:
                if any(
                    _local(child.tag) in {"oMath", "oMathPara", "oleObj", "OLEObject"}
                    for child in branch.iter()
                ):
                    yield from walk(branch, path + "/" + _local(branch.tag), parents + [node], node)
                    break
            return
        if tag in {"oMath", "oMathPara", "oleObj", "OLEObject"}:
            yield node, path, parents, alternate
            return
        counts = Counter()
        for child in node:
            name = _local(child.tag)
            counts[name] += 1
            yield from walk(child, f"{path}/{name}[{counts[name]}]", parents + [node], alternate)

    yield from walk(root, "/sld", [])


def _preview(node, alternate, member, rels, zf):
    rid = node.get("{%s}id" % _NS["r"])
    sources = [node]
    if alternate is not None:
        peers = [
            n
            for n in alternate.iter()
            if _local(n.tag) in {"oleObj", "OLEObject"} and n.get("{%s}id" % _NS["r"]) == rid
        ]
        sources += peers
        # A fallback containing a single picture of a single object.
        if all(
            sum(_local(n.tag) in {"oleObj", "OLEObject", "oMath"} for n in branch.iter()) <= 1
            for branch in alternate
        ):
            sources += [branch for branch in alternate if _local(branch.tag) == "Fallback"]
    refs = {
        _related(member, rels.get(child.get("{%s}embed" % _NS["r"])), "ppt/media", zf)
        for parent in sources
        for child in parent.iter()
        if _local(child.tag) == "blip"
    }
    refs.discard(None)
    return refs.pop() if len(refs) == 1 else None


def _bbox(parents, canvas):
    if not canvas or any(_local(parent.tag) == "grpSp" for parent in parents):
        return None
    for parent in reversed(parents):
        if _local(parent.tag) not in {"graphicFrame", "sp"}:
            continue
        xf = parent.find("p:xfrm", _NS)
        if xf is None:
            xf = parent.find("p:spPr/a:xfrm", _NS)
        if xf is None or any(
            xf.get(k) not in {None, "0", "false"} for k in ("rot", "flipH", "flipV")
        ):
            return None
        off, ext = xf.find("a:off", _NS), xf.find("a:ext", _NS)
        if off is None or ext is None:
            return None
        try:
            x, y = int(off.get("x")), int(off.get("y"))
            w, h = int(ext.get("cx")), int(ext.get("cy"))
            if 0 <= x < x + w <= canvas[0] and 0 <= y < y + h <= canvas[1]:
                return [x / canvas[0], y / canvas[1], (x + w) / canvas[0], (y + h) / canvas[1]]
        except (TypeError, ValueError):
            return None
        break
    return None


def collect_pptx_objects(path: str | Path) -> dict[str, Any]:
    """Inventory display occurrences. All package reads are local and bounded."""
    source = Path(path)
    slides, objects = [], []
    cache = {}
    total_bytes = 0
    output_bytes = 0
    # Hash and decode the same opened inode, including during an atomic source replacement.
    with source.open("rb") as data, zipfile.ZipFile(data) as zf:
        data.seek(0)
        source_sha = hashlib.file_digest(data, "sha256").hexdigest()
        for name in ("ppt/presentation.xml", "ppt/_rels/presentation.xml.rels"):
            if zf.getinfo(name).file_size > MAX_OBJECT_BYTES:
                raise ValueError("presentation metadata too large")
        try:
            presentation = safe_xml(_read_member(zf, "ppt/presentation.xml"))
        except ET.ParseError as exc:
            raise ValueError("invalid presentation metadata") from exc
        size = presentation.find("p:sldSz", _NS)
        canvas = (int(size.get("cx", 0)), int(size.get("cy", 0))) if size is not None else None
        ordered = _ordered_slides(zf)
        if not ordered:
            raise ValueError("could not establish physical slide sequence")
        for slide, member in enumerate(ordered, 1):
            rows = []
            reason = None
            try:
                if not member:
                    raise ValueError("missing slide")
                total_bytes += zf.getinfo(member).file_size
                if total_bytes > 128 * 1024 * 1024:
                    raise ValueError("package budget")
                root = safe_xml(_read_member(zf, member))
                rels = _rels(zf, member)
                for node, shape_path, ancestors, alternate in _occurrences(root):
                    if len(objects) + len(rows) >= MAX_OBJECTS:
                        raise ValueError("object count limit")
                    tag = _local(node.tag)
                    row = {
                        "slide": slide,
                        "order": len(rows) + 1,
                        "shape_path": shape_path,
                        "occurrence_id": "occ_"
                        + _sha(f"{source_sha}:{slide}:{shape_path}".encode())[:24],
                        "bbox": _bbox(ancestors, canvas)
                        if tag in {"oleObj", "OLEObject"}
                        else None,
                        "source_sha256": source_sha,
                        "preview_ref": _preview(node, alternate, member, rels, zf),
                    }
                    if row["preview_ref"]:
                        row["preview_scope"] = (
                            "shape" if tag in {"oMath", "oMathPara"} else "object"
                        )
                    if tag in {"oMath", "oMathPara"}:
                        rendered = office_math.render_omml(node)
                        ok = rendered.complete and bool(rendered.text.strip())
                        row.update(
                            kind="omml",
                            status="verified" if ok else "partial",
                            reason="" if ok else "omml_partial",
                            render_text=rendered.text,
                            decoder_version="office_math-render_omml",
                            payload_digest=_sha(ET.tostring(node)),
                        )
                    else:
                        rid = node.get("{%s}id" % _NS["r"])
                        target = _related(member, rels.get(rid), "ppt/embeddings", zf)
                        if target is None:
                            decoded = {"status": "failed", "reason": "ole_relation_missing"}
                        elif (node.get("progId") or "").lower().startswith(
                            ("excel.", "word.", "powerpoint.")
                        ) and target.lower().endswith((".xlsx", ".docx", ".pptx")):
                            decoded = {"status": "not_formula", "reason": "office_package"}
                        elif target in cache:
                            decoded = cache[target]
                        elif zf.getinfo(target).file_size > MAX_OBJECT_BYTES:
                            decoded = {"status": "failed", "reason": "object_too_large"}
                        else:
                            total_bytes += zf.getinfo(target).file_size
                            if total_bytes > 128 * 1024 * 1024:
                                raise ValueError("package budget")
                            blob = _read_member(zf, target)
                            decoded = {**_decode_ole(blob), "payload_digest": _sha(blob)}
                            cache[target] = decoded
                        row.update({k: v for k, v in decoded.items() if k != "streams"})
                        # A broken Equation.3 is still expected; a recognized
                        # spreadsheet is never counted as a missing equation.
                        prog = (node.get("progId") or "").lower()
                        if decoded.get("status") == "not_formula" and (
                            "equation" in prog or "mathtype" in prog
                        ):
                            row.update(status="failed", reason="no_equation_native_stream")
                        row["kind"] = (
                            "ole_object" if row["status"] == "not_formula" else "ole_formula"
                        )
                    output_bytes += len(json.dumps(row, ensure_ascii=False).encode())
                    if output_bytes > 16 * 1024 * 1024:
                        raise ValueError("inventory output limit")
                    rows.append(row)
            except (ValueError, KeyError, ET.ParseError, RecursionError, zipfile.BadZipFile):
                reason = "inventory_incomplete"
            objects.extend(rows)
            formulas = [row for row in rows if row["kind"] != "ole_object"]
            resolved = sum(row["status"] == "verified" for row in formulas)
            slides.append(
                {
                    "slide": slide,
                    "expected": len(formulas),
                    "resolved": resolved,
                    "unresolved": len(formulas) - resolved,
                    "non_formula": len(rows) - len(formulas),
                    "inventory_complete": reason is None,
                    "reason": reason,
                }
            )
    return {
        "schema_version": 1,
        "extractor_version": EXTRACTOR_VERSION,
        "source_sha256": source_sha,
        "slides": slides,
        "objects": objects,
        "counts": {
            k: sum(row[k] for row in slides)
            for k in ("expected", "resolved", "unresolved", "non_formula")
        },
    }


_MATH_SPAN = re.compile(
    r"(?<!\\)\$\$(.+?)(?<!\\)\$\$|(?<![\\$])\$(?!\$)(.+?)(?<!\\)\$(?!\$)|\\\((.+?)\\\)|\\\[(.+?)\\\]",
    re.S,
)


def align_slide(objects, blocks):
    """Only a unique, complete math span on the same slide proves a match."""
    from deeptutor.subjects.document_fidelity import formula_tokens

    def signature(value):
        return tuple(formula_tokens(str(value or "").strip()))

    slots = {}
    for block in blocks:
        text = str(block.get("text") or "").strip()
        spans = [
            next(x for x in m.groups() if x is not None).strip() for m in _MATH_SPAN.finditer(text)
        ]
        if not spans and (
            block.get("kind") == "formula" or block.get("formula_status") == "recognized"
        ):
            spans = [text]
        for span in spans:
            slots.setdefault(signature(span), []).append(block.get("block_id") or block.get("id"))
    repetitions = Counter(signature(obj.get("render_text")) for obj in objects if obj["kind"] != "ole_object")
    rows = []
    for obj in objects:
        if obj["kind"] == "ole_object":
            continue
        key = signature(obj.get("render_text"))
        matches = slots.get(key, []) if key else []
        status = "unresolved"
        if obj["status"] == "verified":
            status = (
                "missing"
                if not matches
                else "matched"
                if len(matches) == repetitions[key] == 1
                else "ambiguous"
            )
        rows.append(
            {
                **obj,
                "alignment": status,
                "source_block_ids": [matches[0]] if status == "matched" and matches[0] else [],
            }
        )
    return rows


def catalog_digest(value):
    return _sha(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    )


def objects_for_revision(
    subject_id: str, material_id: str, parse_revision: str
) -> dict[str, Any] | None:
    from deeptutor.subjects import document_state, json_store

    try:
        directory = document_state.revision_dir(subject_id, material_id, parse_revision)
    except Exception:
        return None
    path = json_store.confined(directory, directory / "formula_objects.json")
    text = json_store._read_text(path)
    if text is None:
        return None
    try:
        value = json_store._strict_loads(text, source=path)
    except Exception:
        return None
    if not isinstance(value, dict) or value.get("extractor_version") not in READABLE_VERSIONS:
        return None
    try:
        document = document_state.read_parse_revision(subject_id, material_id, parse_revision)
    except document_state.DocumentStateError:
        return None
    if value.get("source_sha256") != document["source_sha256"] or catalog_digest(
        value
    ) != document.get("formula_objects_sha256"):
        return None
    return value


def write_material_objects(
    subject_id: str, record: Mapping[str, Any], catalog: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Persist the versioned object inventory for a normal upload/parse."""
    from deeptutor.subjects import json_store, material_reader, store

    path = material_reader.resolve_material_file(subject_id, record)
    value = dict(catalog or collect_pptx_objects(path))
    if value.get("source_sha256") != record.get("sha256"):
        raise ValueError("formula catalog source changed")
    active = objects_for_material(subject_id, record)
    if active:
        previous = (active.get("previous_catalog_sha256") if active.get("extractor_version") == EXTRACTOR_VERSION
                    else catalog_digest(active))
        if previous and not value.get("previous_catalog_sha256"):
            value["previous_catalog_sha256"] = previous
    value.pop("catalog_sha256", None)
    value["catalog_sha256"] = catalog_digest(value)
    if value.get("extractor_version") != EXTRACTOR_VERSION:
        raise ValueError("formula catalog extractor version mismatch")
    root = store.subject_dir(subject_id) / "formula_objects"
    directory = json_store.confined(root, root / EXTRACTOR_VERSION)
    json_store.make_directory(directory)
    target = json_store.confined(directory, directory / f"{record['material_id']}-{record['sha256']}.json")
    json_store.atomic_write_object(target, value)
    return value


def objects_for_material(
    subject_id: str, record: Mapping[str, Any], *, catalog_sha256: str | None = None
) -> dict[str, Any] | None:
    """Select the active catalog or a source-bound archived version by digest."""
    from deeptutor.subjects import json_store, store

    root = store.subject_dir(subject_id) / "formula_objects"
    mid, source = record["material_id"], record["sha256"]
    paths = [
        (root / EXTRACTOR_VERSION / f"{mid}-{source}.json", EXTRACTOR_VERSION),
        (root / LIMITS_EXTRACTOR_VERSION / f"{mid}-{source}.json", LIMITS_EXTRACTOR_VERSION),
        (root / f"{mid}.json", LEGACY_EXTRACTOR_VERSION),
    ]
    for path, version in paths:
        path = json_store.confined(root, path)
        if not path.exists():
            continue
        value = _read_material_catalog(path, source, version)
        if catalog_sha256 is None:
            # A corrupt active generation must not silently reactivate the old decoder.
            return value
        if value and catalog_digest(value) == catalog_sha256:
            return value
    return None


def _read_material_catalog(path, source, version):
    from deeptutor.subjects import json_store

    text = json_store._read_text(path)
    if text is None:
        return None
    try:
        value = json_store._strict_loads(text, source=path)
    except Exception:
        return None
    if not isinstance(value, dict) or value.get("extractor_version") != version:
        return None
    if value.get("source_sha256") != source:
        return None
    digest = value.pop("catalog_sha256", None)
    if digest != catalog_digest(value):
        return None
    return value


def preview_png(path, record, obj):
    """Return normalized pixels only for the internal member bound to this occurrence."""
    from PIL import Image

    ref = obj.get("preview_ref")
    if not ref or not ref.startswith("ppt/media/") or _safe_member(ref) != ref:
        return None
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != record.get("sha256"):
            return None
        try:
            with zipfile.ZipFile(f) as archive:
                content = _read_member(archive, ref)
        except (KeyError, OSError, ValueError, zipfile.BadZipFile):
            return None
    extension = Path(ref).suffix.lower()
    if extension in {".wmf", ".emf"}:
        from .formula_vector_preview import rasterize

        return rasterize(content, extension)
    try:
        formats = ["PNG", "JPEG", "GIF", "BMP", "WEBP"]
        with Image.open(io.BytesIO(content), formats=formats) as im:
            if im.width * im.height > 8_000_000:
                return None
            im.thumbnail((1600, 1600))
            output = io.BytesIO()
            im.convert("RGBA").save(output, format="PNG")
            return output.getvalue()
    except (Image.DecompressionBombError, OSError, ValueError):
        return None


def objects_by_slide(catalog):
    out = {}
    for obj in catalog.get("objects", []):
        out.setdefault(obj["slide"], []).append(obj)
    return out


def with_block_alignment(catalog, blocks):
    """Attach evidence in precisely the block namespace of the given parse."""
    by_slide = {}
    for block in blocks:
        by_slide.setdefault(block.get("slide"), []).append(block)
    aligned = {}
    for slide, objects in objects_by_slide(catalog).items():
        for row in align_slide(objects, by_slide.get(slide, [])):
            aligned[row["occurrence_id"]] = row
    return {**catalog, "objects": [aligned.get(o["occurrence_id"], o) for o in catalog["objects"]]}


def alignment_issues(rows, incomplete=False):
    codes = {"formula_object_unresolved"} if incomplete else set()
    for row in rows:
        if row["alignment"] != "matched":
            codes.add(
                "formula_object_missing"
                if row["alignment"] == "missing"
                else "formula_object_unresolved"
            )
    return sorted(codes)
