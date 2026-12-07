"""Immutable text anchors for observations made in a delivered focused receipt."""

from __future__ import annotations

import hashlib
import re


def digest(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def quote(raw, intervals, context, *, paths=()):
    return {
        "receipt_sha256": digest(raw),
        "spans": [{"start": a, "end": b, "text": raw[a:b]} for a, b in intervals],
        "context": context,
        **({"json_paths": list(paths)} if paths else {}),
    }


class JsonAnchors:
    """Offsets in the actual wire string, including JSON escapes and optional fences.

    The normal receipt decoder has already rejected duplicates, extra text and malformed
    JSON. Index only requested paths, retaining offsets into raw rather than reserializing.
    """

    def __init__(self, raw, data):
        self.raw = raw
        self.data = data
        self.positions = {}
        tokens = iter(
            re.finditer(r'"(?:\\.|[^"\\])*"|[{}\[\]:,]|[^\s{}\[\]:,"]+', raw[raw.index("{") :])
        )
        offset = raw.index("{")

        def visit(path, value):
            start = tok = next(tokens)
            if isinstance(value, (dict, list)) and (len(path) >= 8 or len(value) > 32):
                # Schema paths terminate at observation records. Consume nested JSON
                # iteratively rather than recursively traversing arbitrary model data.
                depth = 1
                while depth:
                    tok = next(tokens)
                    depth += tok.group() in {"{", "["}
                    depth -= tok.group() in {"}", "]"}
            elif isinstance(value, dict):
                for i, (key, sub) in enumerate(value.items()):
                    if i:
                        next(tokens)  # comma
                    next(tokens)  # property name
                    next(tokens)  # colon
                    visit(path + (key,), sub)
                tok = next(tokens)
            elif isinstance(value, list):
                for i, sub in enumerate(value):
                    if i:
                        next(tokens)
                    visit(path + (i,), sub)
                tok = next(tokens)
            self.positions[path] = (offset + start.start(), offset + tok.end())

        visit((), data)

    def _label_span(self, path, label, selected):
        if (
            not isinstance(label, str)
            or not selected
            or label.count(selected) != 1
            or path not in self.positions
        ):
            return None
        start, end = self.positions[path]
        addr = label.index(selected)
        literal = self.raw[start + 1 : end - 1]
        if literal == label:
            return start + 1 + addr, start + 1 + addr + len(selected)
        # One Python Unicode codepoint per token, including JSON-escaped surrogate pairs.
        tokens = list(
            re.finditer(
                r"\\u[dD][89aAbB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}|\\u[0-9a-fA-F]{4}|\\.|[^\\]",
                literal,
            )
        )
        if len(tokens) != len(label):
            return None
        return start + 1 + tokens[addr].start(), start + 1 + tokens[addr + len(selected) - 1].end()

    def for_observation(self, question, observation, evidence=None):
        if "answers" in self.data:
            rows = [(("answers", i), obj) for i, obj in enumerate(self.data["answers"])]
        else:
            rows = [((question,), self.data.get(question))]
        for path, row in rows:
            if (
                not isinstance(row, dict)
                or row.get("question_id", None if "answers" in self.data else question) != question
            ):
                continue
            addresses = []
            observations = row.get("observations")
            if not isinstance(observations, list):
                continue
            for i, obj in enumerate(observations):
                if not isinstance(obj, dict):
                    continue
                # Normalization may join two uniquely bound one-role observations.
                if obj is observation or (
                    obj and all(observation.get(k) is v for k, v in obj.items())
                ):
                    addresses.append(path + ("observations", i))
            if not addresses:
                continue
            qualifier = row.get("uncertainty")
            context_paths = list(addresses)
            if qualifier:
                context_paths.append(path + ("uncertainty",))

            def pointer(parts):
                return "/" + "/".join(str(p).replace("~", "~0").replace("/", "~1") for p in parts)

            if (
                any(p not in self.positions for p in context_paths)
                or sum(self.positions[p][1] - self.positions[p][0] for p in context_paths) > 10000
            ):
                return None
            if evidence is None:
                # Manual excerpts refer to a single contiguous original observation.
                intervals = [self.positions[p] for p in addresses]
                used_paths = addresses
            else:
                # Highlight just the admitted labels, even when the same original row
                # mentioned an unrequested curve or a speculative explanation.
                intervals, used_paths = [], []
                for atom in evidence:
                    role = atom["role"]
                    matches = []
                    for base in addresses:
                        part = observations[base[-1]].get(role)
                        parts = enumerate(part) if isinstance(part, list) else [(None, part)]
                        for index, entry in parts:
                            key = base + (role,) + (() if index is None else (index,))
                            if isinstance(entry, dict):
                                key += ("label",)
                                label = entry.get("label")
                            elif isinstance(entry, str) and role == "direction":
                                label = entry
                            else:
                                continue
                            interval = self._label_span(key, label, atom.get("label"))
                            if interval and interval not in [span for _, span in matches]:
                                matches.append((key, interval))
                    if not matches and role == "panel" and atom.get("label") == "子图":
                        # This is the reader's layout label for a bounded panel.
                        # An unsolicited panel caption must not become a quote.
                        continue
                    if len(matches) != 1:
                        return None
                    key, interval = matches[0]
                    used_paths.append(key)
                    intervals.append(interval)
                if not intervals:
                    return None
            context = "\n".join(self.raw[slice(*self.positions[p])] for p in context_paths)
            result = quote(self.raw, intervals, context, paths=[pointer(p) for p in used_paths])
            result["context_json_paths"] = [pointer(p) for p in context_paths]
            if qualifier and isinstance(qualifier, str):
                key = path + ("uncertainty",)
                span = self._label_span(key, qualifier, qualifier)
                if span:
                    start, end = span
                    result["qualifier_span"] = {
                        "start": start, "end": end, "text": self.raw[start:end], "path": pointer(key)
                    }
            return result
        return None

    def for_legacy_claim(self, claim):
        """Bind an older exhibit's admitted values/objects without quoting unrelated relations."""
        paths, intervals, context_paths, object_ids = [], [], [], set()
        for entry in claim["evidence"]:
            field = "objects" if entry["role"] in {"interval", "peaks"} else "values"
            key = "label" if field == "objects" else "value"
            matches = []
            rows = self.data.get(field)
            for i, obj in enumerate(rows if isinstance(rows, list) else []):
                if not isinstance(obj, dict):
                    continue
                label = str(obj.get(key, "")).strip()
                unit = str(obj.get("unit") or "").strip()
                if entry["label"] not in {label, (label + " " + unit).strip()}:
                    continue
                if entry["role"] != "interval" and obj.get("bbox") != entry["bbox"]:
                    continue
                matches.append((i, obj))
            if len(matches) != 1:
                return None
            i, obj = matches[0]
            parent = (field, i)
            address = parent + (key,)
            if address not in self.positions:
                return None
            interval = self.positions[address]
            if isinstance(obj[key], str):
                interval = interval[0] + 1, interval[1] - 1
            paths.append(address)
            intervals.append(interval)
            if obj.get("unit") and parent + ("unit",) in self.positions:
                s, e = self.positions[parent + ("unit",)]
                intervals.append((s + 1, e - 1))
                paths.append(parent + ("unit",))
            context_paths.append(parent)
            if field == "objects" and isinstance(obj.get("id"), str):
                object_ids.add(obj["id"])
        if not intervals:
            return None
        # Relations connect the endpoint records. Expose their original declarations in
        # context; a compound legacy description must never become the adopted text.
        relations = self.data.get("relations")
        related = [
            ("relations", i)
            for i, r in enumerate(relations if isinstance(relations, list) else [])
            if isinstance(r, dict)
            and object_ids
            and object_ids.issubset(
                {
                    r.get("from") if isinstance(r.get("from"), str) else None,
                    r.get("to") if isinstance(r.get("to"), str) else None,
                }
            )
        ]
        context_paths.extend(p for p in related if p in self.positions)
        if sum(self.positions[p][1] - self.positions[p][0] for p in context_paths) > 10000:
            return None
        return quote(
            self.raw,
            intervals,
            "\n".join(self.raw[slice(*self.positions[p])] for p in context_paths),
            paths=["/" + "/".join(map(str, p)) for p in paths],
        )
