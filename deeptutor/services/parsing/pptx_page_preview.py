"""Sandboxed whole-slide preview for PPTX visual re-reading.

LibreOffice is invoked only as a narrowly constrained, offline converter inside
a private bwrap/prlimit/timeout sandbox.  The returned pixels are accepted only
after source SHA-256, slide-count and per-slide proof-marker order checks.
The proof strip is added only to a private copy and cropped out of returned
pixels. If the sandbox or any check is unavailable, callers receive a typed
error and must not send the original file to a model.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from lxml import etree
from typing import Any

import pymupdf

MAX_BYTES = 256 * 1024 * 1024
MAX_SLIDES = 300
MAX_LONG_EDGE = 2400
TIMEOUT_SECONDS = 120


class PptxPreviewError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tool_status() -> dict[str, Any]:
    tools = {name: shutil.which(name) for name in ("soffice", "bwrap", "prlimit", "timeout")}
    return {"available": all(tools.values()), "tools": tools}


def _verify_export_markers(markers: list[str], page_texts: list[str]) -> None:
    import re
    if len(markers) != len(page_texts):
        raise PptxPreviewError("page_count_mismatch", "export omitted a slide")
    for expected, text in zip(markers, page_texts):
        found = re.findall(r'SLPROOF[A-F0-9]{32}', re.sub(r'\s+', '', text))
        if found != [expected]:
            raise PptxPreviewError("slide_order_mismatch", "per-slide export marker mismatch")


def _instrument(source: Path, destination: Path) -> tuple[list[str], float, list[str]]:
    """Add an isolated proof strip outside the original canvas in a private copy.

    Markers prove exported order even for image-only/repeated/hidden slides.
    The strip is cropped off the returned image; original ZIP bytes stay intact.
    """
    from deeptutor.subjects.document_pair_sources import pptx_slide_structure
    structure = pptx_slide_structure(source)
    if not structure or len(structure) > MAX_SLIDES:
        raise PptxPreviewError("slide_count", "slide count is outside the bounded range")
    ns = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
          "a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    with zipfile.ZipFile(source) as zf:
        if sum(info.file_size for info in zf.infolist()) > MAX_BYTES * 4:
            raise PptxPreviewError("source_size", "expanded package exceeds the bounded range")
        presentation = etree.fromstring(zf.read("ppt/presentation.xml"), parser)
        size = presentation.find("p:sldSz", ns)
        if size is None or not size.get("cx") or not size.get("cy"):
            raise PptxPreviewError("missing_slide_canvas", "slide canvas dimensions are missing; provide a PDF exported from the original presentation")
        try:
            width, height = int(size.get("cx")), int(size.get("cy"))
        except (ValueError, TypeError) as exc:
            raise PptxPreviewError("slide_size", "invalid slide dimensions") from exc
        if min(width, height) <= 0 or max(width, height) > 100_000_000:
            raise PptxPreviewError("slide_size", "unsupported slide dimensions")
        gutter = 600_000
        size.set("cy", str(height + gutter))
        replacements = {"ppt/presentation.xml": etree.tostring(presentation, xml_declaration=True, encoding="UTF-8", standalone=True)}
        markers = []
        slide_ids = []
        for index, row in enumerate(structure):
            member = row.get("slide_id")
            if not member:
                # Source structure exposes the original OOXML member identity.
                member = row.get("unit_id")
            if not member or member not in zf.namelist():
                raise PptxPreviewError("slide_identity", "missing original slide member")
            slide_ids.append(member)
            marker = "SLPROOF" + uuid.uuid4().hex.upper()
            markers.append(marker)
            xml = etree.fromstring(zf.read(member), parser)
            tree = xml.find("p:cSld/p:spTree", ns)
            if tree is None:
                raise PptxPreviewError("slide_identity", "slide has no shape tree")
            ids = [int(v) for v in xml.xpath('//p:cNvPr/@id', namespaces=ns) if str(v).isdigit()]
            shape = etree.fromstring(f'''<p:sp xmlns:p="{ns['p']}" xmlns:a="{ns['a']}"><p:nvSpPr><p:cNvPr id="{max(ids or [0])+1}" name="Order proof"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm><a:off x="0" y="{height}"/><a:ext cx="{width}" cy="{gutter}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr sz="1200"><a:solidFill><a:srgbClr val="000000"/></a:solidFill><a:latin typeface="Liberation Sans"/></a:rPr><a:t>{marker}</a:t></a:r></a:p></p:txBody></p:sp>''', parser)
            tree.append(shape)
            replacements[member] = etree.tostring(xml, xml_declaration=True, encoding="UTF-8", standalone=True)
        with zipfile.ZipFile(destination, 'w', zipfile.ZIP_DEFLATED) as output:
            for info in zf.infolist():
                output.writestr(info, replacements.get(info.filename, zf.read(info.filename)))
    return markers, height / (height + gutter), slide_ids


PDF_FILTER = 'pdf:impress_pdf_Export:{"ExportHiddenSlides":{"type":"boolean","value":"true"},"ExportNotesPages":{"type":"boolean","value":"false"}}'


def _convert(local, out, status, limit, *, input_filter, output_filter):
    command = [status['tools']['prlimit'], '--as=3221225472', '--cpu=120', '--fsize=134217728', '--nofile=192', '--', status['tools']['bwrap'],
        '--unshare-all', '--new-session', '--die-with-parent', '--clearenv', '--ro-bind', '/usr', '/usr',
        '--proc', '/proc', '--dev', '/dev', '--size', '268435456', '--tmpfs', '/tmp',
        '--setenv', 'HOME', '/tmp', '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'LANG', 'C.UTF-8',
        '--setenv', 'SAL_USE_VCLPLUGIN', 'svp']
    for directory in ['/lib', '/lib64', '/bin', '/etc/fonts', '/etc/libreoffice', '/var/cache/fontconfig']:
        if Path(directory).exists():command += ['--ro-bind', directory, directory]
    command += ['--ro-bind', str(local), '/' + local.name, '--bind', str(out), '/out', '--chdir', '/tmp',
        status['tools']['timeout'], str(limit), status['tools']['soffice'], '-env:UserInstallation=file:///tmp/private',
        '--headless', '--nologo', '--norestore', '--infilter=' + input_filter, '--convert-to',
        output_filter,
        '--outdir', '/out', '/' + local.name]
    try:
        result = subprocess.run(command, capture_output=True, timeout=limit+15, env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'})
    except subprocess.TimeoutExpired as exc:
        raise PptxPreviewError('timeout','sandboxed renderer timed out') from exc
    pdf = out / (local.stem + '.' + output_filter.split(':')[0])
    if result.returncode != 0 or not pdf.is_file() or pdf.is_symlink():
        raise PptxPreviewError('render_failed','sandboxed renderer failed')
    if not 0 < pdf.stat().st_size <= 128 * 1024 * 1024:
        raise PptxPreviewError('output_size','renderer output exceeds limit')
    return pdf


def render_slides(source: Path, *, expected_sha256: str, output_root: Path,
                  timeout_seconds: int = TIMEOUT_SECONDS, page_numbers: list[int] | None = None, clean_pdf: Path | None = None) -> dict[str, Any]:
    source, output_root = Path(source), Path(output_root)
    if output_root.is_symlink() or any(parent.is_symlink() for parent in output_root.parents):
        raise PptxPreviewError("unsafe_output", "preview output root is a symlink")
    if not source.is_file() or source.is_symlink() or source.suffix.lower() != '.pptx':
        raise PptxPreviewError("invalid_source", "source is not a regular PPTX")
    if not 0 < source.stat().st_size <= MAX_BYTES:
        raise PptxPreviewError("source_size", "source size is invalid")
    actual_sha = _sha256(source)
    if actual_sha != expected_sha256:
        raise PptxPreviewError("source_changed", "source hash changed")
    status = tool_status()
    if not status['available']:
        raise PptxPreviewError("sandbox_unavailable", "sandboxed renderer tools are unavailable")
    output_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='pptx-preview-', dir=output_root) as temporary:
        private = Path(temporary); os.chmod(private, 0o700)
        local = private / 'source.pptx'; out = private / 'out'; out.mkdir(mode=0o700)
        markers, crop_ratio, slide_ids = _instrument(source, local)
        if _sha256(source) != actual_sha:
            raise PptxPreviewError("source_changed", "source changed during preparation")
        wanted = set(page_numbers or range(1, len(markers)+1))
        if any(type(n) is not int or n < 1 or n > len(markers) for n in wanted):
            raise PptxPreviewError("slide_number", "requested slide does not exist")
        limit = max(5, min(int(timeout_seconds), TIMEOUT_SECONDS))
        # Only runtime libraries/fonts and this one source/output are visible.
        # In particular, neither the user's home nor the host root is mounted.
        pdf = _convert(local, out, status, limit, input_filter="Impress MS PowerPoint 2007 XML", output_filter=PDF_FILTER)
        data = pdf.read_bytes(); images = [None] * len(markers); total_bytes = 0
        with pymupdf.open(stream=data, filetype='pdf') as document:
            if document.page_count != len(markers):
                raise PptxPreviewError('page_count_mismatch','original slide inventory and output pages differ')
            _verify_export_markers(markers, [page.get_text() for page in document])
            for index, page in enumerate(document):
                if clean_pdf is not None:
                    original = pymupdf.Rect(0, 0, page.rect.width, page.rect.height * crop_ratio)
                    strip = pymupdf.Rect(0, original.y1, page.rect.width, page.rect.height)
                    page.add_redact_annot(strip)
                    page.apply_redactions(images=0, graphics=0)
                    page.set_cropbox(original)
                    if "SLPROOF" in page.get_text():
                        raise PptxPreviewError("proof_removal", "export still contains a proof marker")
                    continue
                if index+1 not in wanted:continue
                clip = pymupdf.Rect(0,0,page.rect.width,page.rect.height * crop_ratio)
                scale = min(150/72, MAX_LONG_EDGE / max(clip.width, clip.height))
                image = page.get_pixmap(matrix=pymupdf.Matrix(scale,scale),clip=clip,alpha=False).tobytes('png')
                total_bytes += len(image)
                if total_bytes > 128*1024*1024:raise PptxPreviewError('output_size','preview images exceed limit')
                images[index] = image
            if clean_pdf is not None:
                document.save(clean_pdf, garbage=4, clean=True, deflate=True)
        if _sha256(source) != actual_sha:
            raise PptxPreviewError('source_changed','source changed while rendering')
        return {'source_sha256':actual_sha, 'pdf_sha256':hashlib.sha256(data).hexdigest(),
                'slide_count':len(markers), 'order_verified':True, 'slides':images, 'slide_ids':slide_ids,
                'renderer':'libreoffice-sandboxed-v2', 'order_evidence':'private-copy-per-slide-markers',
                'rendered_pages':sorted(wanted)}


__all__ = ['PptxPreviewError', 'render_slides', 'tool_status']


def font_audit(source, slide_ids):
    """Compare explicit typefaces on runs containing real text to locally installed family aliases."""
    from deeptutor.utils.document_images import _parse_xml

    try:
        listed = subprocess.run(["fc-list", "--format", "%{family}\n"], capture_output=True,
                                check=True, text=True, timeout=8)
        families = {alias.strip().casefold() for line in listed.stdout.splitlines()
                    for alias in line.split(",") if alias.strip()}
    except (OSError, subprocess.SubprocessError):
        families = set()
    out = {"version":2, "slides":{}, "comparison":"installed_family_aliases"}
    with zipfile.ZipFile(source) as archive:
        if sum(member.file_size for member in archive.infolist()) > MAX_BYTES:
            raise PptxPreviewError("source_size", "expanded package exceeds limit")
        for slide in slide_ids:
            node = _parse_xml(archive.read(slide))
            explicit = set()
            inherited = False
            for run in node.findall(".//{*}r"):
                if not any(t.text and t.text.strip() for t in run.findall("{*}t")):
                    continue
                props = run.find("{*}rPr")
                names = set() if props is None else {str(el.get("typeface")).strip() for el in props if el.get("typeface")}
                inherited |= not names or any(name.startswith("+") for name in names)
                explicit.update(name for name in names if name and not name.startswith("+"))
            missing = sorted(name for name in explicit if name.casefold() not in families)
            status = ("missing_explicit_fonts" if missing and families else "unverified"
                      if inherited or (explicit and not families) else "explicit_fonts_available"
                      if explicit else "no_explicit_text")
            out["slides"][slide] = {"explicit":sorted(explicit), "missing": missing if families else [],
                                     "inherited_or_theme": bool(inherited), "status":status}
    return out


def export_reference_pdf(source: Path, expected_sha: str, destination: Path) -> dict:
    """Export once to a private staged file, retaining vector geometry and selectable text."""
    if source.is_symlink() or _sha256(source) != expected_sha:
        raise PptxPreviewError("source_changed", "source hash changed")
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        root = Path(temp)
        local = source
        if source.suffix.lower() == ".ppt":
            with source.open("rb") as stream:
                if stream.read(8) != bytes.fromhex("d0cf11e0a1b11ae1"):
                    raise PptxPreviewError("invalid_source", "invalid binary presentation")
            if not 0 < source.stat().st_size <= MAX_BYTES:
                raise PptxPreviewError("source_size", "source exceeds limit")
            status = tool_status()
            if not status["available"]:
                raise PptxPreviewError("sandbox_unavailable", "converter unavailable")
            intermediate = root / "office"
            intermediate.mkdir()
            staged = root / "deck.ppt"
            shutil.copyfile(source, staged)
            local = _convert(staged, intermediate, status, TIMEOUT_SECONDS,
                             input_filter="MS PowerPoint 97", output_filter="pptx:Impress MS PowerPoint 2007 XML")
        proof = render_slides(local, expected_sha256=_sha256(local), output_root=root, clean_pdf=destination)
        if _sha256(source) != expected_sha:
            raise PptxPreviewError("source_changed", "source changed during export")
        return {"font_audit":font_audit(local,proof["slide_ids"]), "source_sha256": expected_sha, "pdf_sha256": _sha256(destination),
                "slide_ids": proof["slide_ids"], "page_count": proof["slide_count"],
                "identity_basis": "converted_slide_order" if source.suffix.lower() == ".ppt" else "original_slide_id"}
