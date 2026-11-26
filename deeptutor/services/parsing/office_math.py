"""Office Math (OMML) parsing for the PPTX extraction paths.

The plain text extractors historically walked every descendant ``m:t`` and
concatenated it, turning ``a/b`` into ``ab`` and destroying superscripts,
radicals and matrix row/column relationships. This module renders the OMML
tree into a compact LaTeX-like notation *before* it reaches the IR:

* fractions -> ``\\frac{...}{...}``
* superscripts/subscripts -> ``{base}^{...}`` / ``{base}_{...}``
* radicals -> ``\\sqrt[...]{...}``
* matrices -> ``\\begin{matrix}...\\end{matrix}`` with ``&`` and ``\\\\``
* delimiters, n-ary operators, accents, bars and boxes similarly.

Unknown constructs are not silently flattened: their readable child text is
retained and the result is marked ``complete=False``. Callers surface that as
``needs_review``/``partial`` instead of reporting a fully parsed slide.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Iterable
import unicodedata

_UNRESOLVED_MARKER = "⟦公式未完整解析⟧"
_EMPTY_MARKER = "⟦空公式⟧"


def resolve_pptx_alternate_content(root: Any) -> Any:
    """Select a math-capable Choice once, rather than also reading its fallback."""
    for child in list(root):
        if _local_name(child.tag) != "AlternateContent":
            resolve_pptx_alternate_content(child)
            continue
        choices = [node for node in child if _local_name(node.tag) == "Choice"]
        selected = next(
            (
                node
                for node in choices
                if any(_local_name(desc.tag) in ("oMath", "oMathPara") for desc in node.iter())
            ),
            None,
        )
        if selected is None:
            selected = next((node for node in child if _local_name(node.tag) == "Fallback"), None)
        if selected is None and choices:
            selected = choices[0]
        index = list(root).index(child)
        root.remove(child)
        if selected is not None:
            for offset, item in enumerate(selected):
                copied = deepcopy(item)
                resolve_pptx_alternate_content(copied)
                root.insert(index + offset, copied)
    return root


# Local names that carry no visible math and should be skipped.  Property
# containers (``*Pr``) hold formatting only; control properties can contain
# fallback text that would otherwise be duplicated.
_SKIP_LOCAL = {
    "rPr",
    "ctrlPr",
    "fPr",
    "sSupPr",
    "sSubPr",
    "sSubSupPr",
    "radPr",
    "dPr",
    "mPr",
    "naryPr",
    "funcPr",
    "accPr",
    "barPr",
    "groupChrPr",
    "boxPr",
    "borderBoxPr",
    "phantPr",
    "argPr",
    "limLowPr",
    "limUppPr",
    "eqArrPr",
    "oMathParaPr",
}

_MATRIX_ENVS = {
    "m": "matrix",
    "eqArr": "aligned",
}


@dataclass(frozen=True)
class MathRender:
    text: str
    complete: bool = True

    def __str__(self) -> str:
        return self.text


def _local_name(tag: Any) -> str:
    if isinstance(tag, str) and "}" in tag:
        return tag.rsplit("}", 1)[-1]
    return tag if isinstance(tag, str) else ""


def _text(node: Any) -> str:
    value = getattr(node, "text", None)
    return value if isinstance(value, str) else ""


def math_token_text(text: str) -> str:
    """Encode literal Office/MathML tokens in math mode, retaining font intent."""
    # Longest style first: e.g. bold script differs from both bold and script.
    styles = {
        "BOLD SCRIPT": ("boldsymbol", "mathcal"), "BOLD ITALIC": ("boldsymbol", "mathit"),
        "BOLD FRAKTUR": ("boldsymbol", "mathfrak"), "DOUBLE-STRUCK": ("mathbb",),
        "SANS-SERIF BOLD ITALIC": ("boldsymbol", "mathsf", "mathit"),
        "SANS-SERIF BOLD": ("boldsymbol", "mathsf"), "SANS-SERIF ITALIC": ("mathsf", "mathit"),
        "SANS-SERIF": ("mathsf",), "MONOSPACE": ("mathtt",), "SCRIPT": ("mathcal",),
        "FRAKTUR": ("mathfrak",), "BOLD": ("mathbf",), "ITALIC": ("mathit",),
    }
    literal = {"\\": r"\backslash{}", "^": r'{\char"5E}', "~": r'{\char"7E}',
               "\u200b": r"\allowbreak{}", "″": r"{\prime\prime}"}
    parts = []
    for char in text:
        name = unicodedata.name(char, "")
        decomposition = unicodedata.decomposition(char)
        if name.startswith("MATHEMATICAL ") and decomposition.startswith("<font> "):
            # The direct Unicode mapping preserves epsilon/phi variants which
            # compatibility normalization would collapse a second time.
            base = chr(int(decomposition[7:], 16))
            for style, commands in styles.items():
                if name.startswith("MATHEMATICAL " + style + " "):
                    for command in reversed(commands):
                        base = "\\" + command + "{" + base + "}"
                    break
            else:
                base = char
            parts.append(base)
            continue
        parts.append(literal.get(char, "\\" + char if char in "{}$%&#_" else char))
    return "".join(parts)


def _children(node: Any) -> Iterable[Any]:
    if node is None:
        return []
    try:
        # ``defusedxml`` returns the stdlib Element type, which supports the
        # sequence protocol but does not expose ``__iter__`` in ``hasattr``.
        return list(node)
    except TypeError:
        return []


def _child(node: Any, local: str) -> Any | None:
    for child in _children(node):
        if _local_name(child.tag) == local:
            return child
    return None


def _prop_char(node: Any, child_name: str, attr: str = "val") -> str | None:
    """Read a character property from a ``*Pr`` child, if present."""
    for child in _children(node):
        if _local_name(child.tag) == child_name:
            for key, value in child.attrib.items():
                if _local_name(key) == attr:
                    return str(value)
        if _local_name(child.tag).endswith("Pr"):
            value = _prop_char(child, child_name, attr)
            if value is not None:
                return value
    return None


def _render_sequence(node: Any) -> MathRender:
    parts: list[str] = []
    complete = True
    for child in _children(node):
        local = _local_name(child.tag)
        if not local or local in _SKIP_LOCAL:
            continue
        rendered = _render_node(child)
        parts.append(rendered.text)
        complete = complete and rendered.complete
    return MathRender("".join(parts), complete)


def _child_sequence(node: Any, local: str) -> MathRender:
    child = _child(node, local)
    return _render_sequence(child) if child is not None else MathRender("", False)


def _render_node(node: Any) -> MathRender:
    local = _local_name(node.tag)
    if local == "t":
        # m:t contains literal glyphs, not executable TeX. In particular a
        # printed backslash next to a variable must not form a new command.
        return MathRender(math_token_text(_text(node)))
    if local in _SKIP_LOCAL:
        return MathRender("")
    if local in {"r", "e", "num", "den", "sup", "sub", "lim", "fName", "deg"}:
        # Structural containers are transparent: their children carry the
        # notation. They must not be treated as unknown constructs.
        return _render_sequence(node)
    if local == "f":
        num = _child_sequence(node, "num")
        den = _child_sequence(node, "den")
        return MathRender(
            f"\\frac{{{num.text}}}{{{den.text}}}",
            num.complete and den.complete,
        )
    if local == "sSup":
        base = _child_sequence(node, "e")
        sup = _child_sequence(node, "sup")
        return MathRender(f"{{{base.text}}}^{{{sup.text}}}", base.complete and sup.complete)
    if local == "sSub":
        base = _child_sequence(node, "e")
        sub = _child_sequence(node, "sub")
        return MathRender(f"{{{base.text}}}_{{{sub.text}}}", base.complete and sub.complete)
    if local == "sSubSup":
        base = _child_sequence(node, "e")
        sub = _child_sequence(node, "sub")
        sup = _child_sequence(node, "sup")
        return MathRender(
            f"{{{base.text}}}_{{{sub.text}}}^{{{sup.text}}}",
            base.complete and sub.complete and sup.complete,
        )
    if local == "sPre":
        base = _child_sequence(node, "e")
        sub = _child_sequence(node, "sub")
        sup = _child_sequence(node, "sup")
        return MathRender(
            f"{{}}_{{{sub.text}}}^{{{sup.text}}}{{{base.text}}}",
            base.complete and sub.complete and sup.complete,
        )
    if local == "rad":
        body = _child_sequence(node, "e")
        degree = _child_sequence(node, "deg")
        if degree.text:
            return MathRender(
                f"\\sqrt[{degree.text}]{{{body.text}}}", body.complete and degree.complete
            )
        return MathRender(f"\\sqrt{{{body.text}}}", body.complete)
    if local == "d":
        begin = _prop_char(node, "begChr")
        end = _prop_char(node, "endChr")
        separator = _prop_char(node, "sepChr")
        begin = "(" if begin is None else begin
        end = ")" if end is None else end
        separator = "|" if separator is None else separator
        bodies = [
            _render_sequence(child) for child in _children(node) if _local_name(child.tag) == "e"
        ]

        def escape(value):
            value = {"（": "(", "）": ")", "［": "[", "］": "]", "｛": "{", "｝": "}"}.get(value, value)
            return "\\" + value if value in ("{", "}") else value or "."

        return MathRender(
            f"\\left{escape(begin)}{separator.join(body.text for body in bodies)}\\right{escape(end)}",
            bool(bodies) and all(body.complete for body in bodies),
        )
    if local in _MATRIX_ENVS:
        env = _MATRIX_ENVS[local]
        rows: list[str] = []
        complete = True
        if local == "eqArr":
            for child in _children(node):
                if _local_name(child.tag) == "e":
                    rendered = _render_sequence(child)
                    rows.append(rendered.text)
                    complete = complete and rendered.complete
        for row in _children(node):
            if _local_name(row.tag) != "mr":
                continue
            cells: list[str] = []
            for cell in _children(row):
                if _local_name(cell.tag) != "e":
                    continue
                rendered = _render_sequence(cell)
                cells.append(rendered.text)
                complete = complete and rendered.complete
            rows.append(" & ".join(cells))
        body = " \\\\ ".join(rows)
        return MathRender(f"\\begin{{{env}}}{body}\\end{{{env}}}", complete and bool(rows))
    if local == "nary":
        op = _prop_char(node, "chr")
        sub = _child_sequence(node, "sub")
        sup = _child_sequence(node, "sup")
        body = _child_sequence(node, "e")
        prefix = op or _UNRESOLVED_MARKER
        if sub.text:
            prefix += f"_{{{sub.text}}}"
        if sup.text:
            prefix += f"^{{{sup.text}}}"
        return MathRender(
            f"{prefix} {body.text}",
            bool(op)
            and body.complete
            and (not sub.text or sub.complete)
            and (not sup.text or sup.complete),
        )
    if local == "func":
        name = _child_sequence(node, "fName")
        body = _child_sequence(node, "e")
        return MathRender(f"{name.text}\\left({body.text}\\right)", name.complete and body.complete)
    if local == "acc":
        body = _child_sequence(node, "e")
        char = _prop_char(node, "chr") or "^"
        command = {
            "^": "hat",
            "̂": "hat",
            "¯": "bar",
            "̄": "bar",
            "~": "tilde",
            "̃": "tilde",
            "→": "vec",
            "⃗": "vec",
            "˙": "dot",
            "̇": "dot",
        }.get(char)
        if command is None:
            return MathRender(f"{body.text} {char} {_UNRESOLVED_MARKER}", False)
        return MathRender(f"\\{command}{{{body.text}}}", body.complete)
    if local == "bar":
        body = _child_sequence(node, "e")
        position = _prop_char(node, "pos") or "bot"
        command = "underline" if position == "bot" else "overline"
        return MathRender(f"\\{command}{{{body.text}}}", body.complete)
    if local == "groupChr":
        body = _child_sequence(node, "e")
        char = _prop_char(node, "chr") or "⏟"
        command = "underbrace" if char in {"⏟", "_"} else "overbrace"
        return MathRender(f"\\{command}{{{body.text}}}", body.complete)
    if local == "box":
        body = _render_sequence_from_children(node, skip={"boxPr"})
        return MathRender(f"\\boxed{{{body.text}}}", body.complete)
    if local == "borderBox":
        body = _render_sequence_from_children(node, skip={"borderBoxPr"})
        return MathRender(f"\\boxed{{{body.text}}}", body.complete)
    if local == "phant":
        body = _render_sequence_from_children(node, skip={"phantPr"})
        return MathRender(f"\\phantom{{{body.text}}}", body.complete)
    if local == "limLow":
        base = _child_sequence(node, "e")
        limit = _child_sequence(node, "lim")
        return MathRender(f"{base.text}_{{{limit.text}}}", base.complete and limit.complete)
    if local == "limUpp":
        base = _child_sequence(node, "e")
        limit = _child_sequence(node, "lim")
        return MathRender(f"{base.text}^{{{limit.text}}}", base.complete and limit.complete)
    if local in {"oMath", "oMathPara"}:
        body = _render_sequence(node)
        if not body.text:
            return MathRender(_EMPTY_MARKER, False)
        return body
    # Containers such as ``e``/``num``/``den``/``sup``/``sub`` or unrecognized
    # extension nodes retain their readable content but mark the formula
    # incomplete. This is deliberately visible rather than silently dropping
    # the construct.
    rendered = _render_sequence(node)
    if not rendered.text:
        return MathRender(_UNRESOLVED_MARKER, False)
    return MathRender(f"{rendered.text} {_UNRESOLVED_MARKER}", False)


def _render_sequence_from_children(node: Any, *, skip: set[str]) -> MathRender:
    parts: list[str] = []
    complete = True
    for child in _children(node):
        local = _local_name(child.tag)
        if local in skip or local in _SKIP_LOCAL:
            continue
        rendered = _render_node(child)
        parts.append(rendered.text)
        complete = complete and rendered.complete
    return MathRender("".join(parts), complete)


def render_omml(node: Any) -> MathRender:
    """Render one ``m:oMath``/``m:oMathPara`` node without flattening.

    The returned ``text`` is self-contained LaTeX-like notation. ``complete`` is
    false for an empty or unrecognized construct, so the caller can label the
    source block ``needs_review``.
    """
    if node is None:
        return MathRender(_EMPTY_MARKER, False)
    result = _render_node(node)
    if (
        not result.complete
        and _UNRESOLVED_MARKER not in result.text
        and _EMPTY_MARKER not in result.text
    ):
        return MathRender(f"{result.text} {_UNRESOLVED_MARKER}", False)
    return result


def render_pptx_paragraph(paragraph_xml: Any) -> MathRender:
    """Render one DrawingML paragraph in reading order, including OMML.

    OMML subtrees are consumed by :func:`render_omml` and never revisited by the
    plain-text walk, which is what prevents both duplication and the historical
    ``a/b`` -> ``ab`` flattening.
    """
    parts: list[str] = []
    complete = True

    def walk(node: Any) -> None:
        nonlocal complete
        for child in _children(node):
            local = _local_name(child.tag)
            if local in {"oMath", "oMathPara"}:
                rendered = render_omml(child)
                parts.append(f"${rendered.text}$")
                complete = complete and rendered.complete
                continue
            if local == "t" and _is_drawing_text(child):
                parts.append(_text(child))
                continue
            if local == "tab":
                parts.append("\t")
                continue
            if local in {"br", "cr"}:
                parts.append("\n")
                continue
            if local in _SKIP_LOCAL:
                continue
            walk(child)

    walk(paragraph_xml)
    return MathRender("".join(parts).strip(), complete)


def _is_drawing_text(node: Any) -> bool:
    """DrawingML text only; ``m:t`` is handled inside the math renderer."""
    tag = node.tag if isinstance(node.tag, str) else ""
    return "drawingml" in tag or "presentationml" in tag or "wordprocessingml" in tag


def math_formula_status(text: str) -> str | None:
    """Return ``needs_review`` when rendered text contains an incomplete marker."""
    value = str(text or "")
    if _UNRESOLVED_MARKER in value or _EMPTY_MARKER in value:
        return "needs_review"
    return None


__all__ = [
    "MathRender",
    "math_formula_status",
    "render_omml",
    "render_pptx_paragraph",
]
