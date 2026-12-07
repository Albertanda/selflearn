"""Read simple, explicit ChemDraw connections without inferring a structure from its name."""

from collections import defaultdict
import hashlib
import io
import re
import struct

from deeptutor.services.parsing import pptx_formula_objects as pptx

# CDX format constants, documented in the ChemDraw SDK (Open Babel chemdrawcdx.h).
_FRAGMENT, _ATOM, _BOND = 0x8003, 0x8004, 0x8005


def _connections(data):
    if not data.startswith(b"VjCD0100\x04\x03\x02\x01") or not 28 < len(data) <= 1024 * 1024:
        return None
    stack, records = [], {}
    offset = 28
    fragments = 0
    while offset + 2 <= len(data):
        tag = struct.unpack_from("<H", data, offset)[0]
        offset += 2
        if tag == 0:
            if stack:
                stack.pop()
            else:
                if any(data[offset:]):
                    return None
                offset = len(data)
                break
            continue
        if tag & 0x8000:
            if len(stack) >= 32 or offset + 4 > len(data):
                return None
            oid = struct.unpack_from("<I", data, offset)[0]
            offset += 4
            if tag == _FRAGMENT:
                fragments += 1
            if tag in {_ATOM, _BOND}:
                if not stack or stack[-1][0] != _FRAGMENT or oid in records or len(records) >= 512:
                    return None
                records[oid] = (tag, {})
            stack.append((tag, oid))
            continue
        if offset + 2 > len(data):
            return None
        size = struct.unpack_from("<H", data, offset)[0]
        offset += 2
        if size == 0xFFFF or offset + size > len(data):
            return None
        if (
            stack
            and stack[-1][0] in {_ATOM, _BOND}
            and tag
            in {0x0400, 0x0402, 0x0420, 0x0421, 0x0422, 0x0424, 0x042B, 0x0600, 0x0604, 0x0605}
        ):
            if size not in {1, 2, 4} or tag in records[stack[-1][1]][1]:
                return None
            records[stack[-1][1]][1][tag] = int.from_bytes(data[offset : offset + size], "little")
        offset += size
    if fragments != 1 or stack or offset != len(data):
        return None
    atoms, graph = {}, defaultdict(dict)
    for oid, (tag, props) in records.items():
        if tag == _ATOM:
            if props.get(0x0400, 1) not in {0, 1} or any(
                props.get(p) for p in (0x0420, 0x0421, 0x0422, 0x0424)
            ):
                return None
            atoms[oid] = props.get(0x0402, 6)
        else:
            a, b, order = props.get(0x0604), props.get(0x0605), props.get(0x0600, 1)
            if not a or not b or a == b or b in graph[a] or order not in (1, 2, 4):
                return None
            graph[a][b] = graph[b][a] = order
    if not atoms or set(atoms) != set(graph):
        return None
    for atom, element in atoms.items():
        if element == 6:
            valence = sum({1: 1, 2: 2, 4: 3}[order] for order in graph[atom].values())
            explicit_h = records[atom][1].get(0x042B)
            if valence > 4 or explicit_h is not None and explicit_h + valence != 4:
                return None
    seen, todo = set(), [next(iter(atoms))]
    while todo:
        node = todo.pop()
        if node not in seen:
            seen.add(node)
            todo.extend(n for n in graph[node] if n not in seen)
    return (atoms, graph) if seen == set(atoms) else None


def describe(data):
    result = _connections(data)
    if not result:
        return None
    atoms, graph = result
    degree = {a: len(bs) for a, bs in graph.items()}
    if sum(degree.values()) == 2 * (len(atoms) - 1) and all(e == 6 for e in atoms.values()):
        if max(degree.values()) <= 2:
            return "碳骨架为无支链的开链。", None
        branches = [a for a in graph if degree[a] >= 3]
        if len(branches) == 1 and degree[branches[0]] == 3:
            sides = graph[branches[0]]
            if sum(degree[n] == 1 and order == 1 for n, order in sides.items()) == 1:
                # A named methyl branch needs two longer or multiply bonded arms.
                return "碳骨架有分支，分支点通过单键连接一个末端碳（甲基支链）。", None
        return "开链碳骨架中有分支。", None
    # Restrict the ring statement to one explicit six-carbon alternating ring,
    # with at most two simple, singly bonded exocyclic atoms.
    ring = {a for a in atoms if degree[a] >= 2}
    if len(ring) != 6 or any(atoms[a] != 6 for a in ring):
        return None
    if any(sorted(o for n, o in graph[a].items() if n in ring) != [1, 2] for a in ring):
        return None
    positions = []
    for a in ring:
        for n, order in graph[a].items():
            if n not in ring:
                if degree[n] != 1 or order != 1 or atoms[n] not in {6, 8}:
                    return None
                positions.append(a)
    if len(positions) != 2 or positions[0] == positions[1]:
        return None
    start, end = positions
    distance, layer, visited = 0, {start}, {start}
    while end not in layer and distance < 3:
        layer = {n for a in layer for n in graph[a] if n in ring} - visited
        visited |= layer
        distance += 1
    if end not in layer:
        return None
    name = {1: "邻位", 2: "间位", 3: "对位"}[distance]
    return f"两个取代位置在六元环上最短相隔 {distance} 条环键（{name}）。", name


def from_frames(archive, slide, frames, canvas, rels):
    try:
        import olefile
    except ImportError:
        return []
    result = []
    for frame in frames[:128]:
        ole = frame.find(".//p:oleObj", pptx._NS)
        if ole is None or not ole.get("progId", "").casefold().startswith("chemdraw.document"):
            continue
        box = pptx._bbox([frame], canvas)
        rel = ole.get("{%s}id" % pptx._NS["r"])
        member = pptx._related(slide, rels.get(rel, ""), "ppt/embeddings", archive)
        if not box or not member or archive.getinfo(member).file_size > 2_000_000:
            continue
        try:
            with olefile.OleFileIO(io.BytesIO(pptx._read_member(archive, member))) as content:
                if not content.exists("CONTENTS") or content.get_size("CONTENTS") > 1024 * 1024:
                    continue
                payload = content.openstream("CONTENTS").read()
            statement = describe(payload)
        except (ValueError, OSError, KeyError, IndexError, struct.error):
            continue
        if statement:
            result.append(
                dict(
                    bbox=box,
                    text=statement[0],
                    position=statement[1],
                    source_sha256=hashlib.sha256(payload).hexdigest(),
                )
            )
    return result


def annotations(figure, native):
    source = native.get(figure.get("slide_id"), {})
    if not source.get("structures"):
        return []
    from deeptutor.subjects.courseware_figure_semantics import _page_box

    objects = {o["id"]: o for o in figure["objects"]}
    result = []
    for shape in source["structures"]:
        x, y, right, bottom = shape["bbox"]
        matches = []
        for o in objects.values():
            box = _page_box(figure, o)
            if box and box[0] <= (x + right) / 2 <= box[2] and box[1] <= (y + bottom) / 2 <= box[3]:
                area = (box[2] - box[0]) * (box[3] - box[1])
                if 0.3 <= area / ((right - x) * (bottom - y)) <= 3:
                    matches.append(o)
        if len(matches) != 1:
            continue
        obj = matches[0]
        adjacent = {
            r["from"] if r["to"] == obj["id"] else r["to"]
            for r in figure["relations"]
            if obj["id"] in (r["from"], r["to"])
        }
        labels = [
            objects[i]["label"]
            for i in adjacent
            if i in objects and objects[i]["label"] in source["printed_labels"]
        ]
        label = labels[0] if len(labels) == 1 else ""
        conflict = False
        for pattern, position in [
            (r"(?:\bp[-‐‑–]|\bpara\b|对位)", "对位"),
            (r"(?:\bm[-‐‑–]|\bmeta\b|间位)", "间位"),
            (r"(?:\bo[-‐‑–]|\bortho\b|邻位)", "邻位"),
        ]:
            if (
                shape["position"]
                and shape["position"] != position
                and re.search(pattern, label + " " + obj["label"], re.I)
            ):
                conflict = True
        prefix = f"页内标签「{label}」；" if label else ""
        text = prefix + "原生化学结构：" + shape["text"]
        if conflict:
            text += " 图中连接与名称或视觉读法存在冲突，需对照原件。"
        result.append(
            dict(
                text=text,
                uncertain=conflict,
                conflict=conflict,
                bbox=shape["bbox"],
                object_id=obj["id"],
                source_sha256=shape["source_sha256"],
            )
        )
    return result
