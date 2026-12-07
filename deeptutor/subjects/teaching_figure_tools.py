"""Read-only local evidence tool registry. Source files and calibration come from the server."""

from __future__ import annotations

import hashlib
import io
import math
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from .teaching_figure_native import bounds, native_records
from .teaching_figure_specialists import TOOLS, VERSION, chart_cells, describe, image_png, recognize


def tool_readiness():
    opts = {key: describe(key) for key in TOOLS}
    chem = [p for p in ("openbabel", "molvec") if opts[p]["ready"]]
    return {
        **{
            name: dict(ready=True, version=VERSION)
            for name in ("native_shapes", "native_chart", "geometry_relations", "calibrated_curve")
        },
        "chemical_structure": dict(
            ready=bool(chem),
            version=VERSION + "-" + "/".join(str(opts[p]["version"]) for p in chem),
            adapters={p: opts[p] for p in ("openbabel", "molvec")},
        ),
        **{p: opts[p] for p in ("chart_table", "caption_ocr")},
    }


def _axis(ticks, limit):
    """Return linear scale only for three mutually consistent tick centers or more."""
    if not isinstance(ticks, list) or not 3 <= len(ticks) <= 256:
        raise ValueError("need_three_verified_linear_ticks_per_axis")
    points = sorted((float(t["pixel"]), float(t["value"])) for t in ticks)
    if any(not math.isfinite(v) or not 0 <= x < limit for x, v in points):
        raise ValueError("invalid_axis_ticks")
    (x, v), (end, w) = points[0], points[-1]
    if end <= x or v == w or any(b[0] <= a[0] for a, b in zip(points, points[1:])):
        raise ValueError("ambiguous_axis_ticks")
    k = (w - v) / (end - x)
    if any(abs((z - v) / k + x - p) > 1.5 for p, z in points):
        raise ValueError("nonlinear_or_inconsistent_axis")
    return x, v, k, end


def _curve(data, params):
    import numpy as np
    from PIL import Image

    if not params.get("calibration"):
        raise ValueError("verified_ticks_and_curve_mask_required")
    c = params["calibration"]
    if c.get("pixel_sha256") != hashlib.sha256(data or b"").hexdigest():
        raise ValueError("calibration_image_changed")
    pixels = np.array(Image.open(io.BytesIO(image_png(data))).convert("RGB"), dtype=np.int16)
    h, w, _ = pixels.shape
    left, x0, kx, right = _axis(c.get("x_ticks"), w)
    top, y0, ky, bottom = _axis(c.get("y_ticks"), h)
    rgb = c.get("series_rgb")
    if (
        not isinstance(rgb, list)
        or len(rgb) != 3
        or any(type(n) is not int or not 0 <= n <= 255 for n in rgb)
    ):
        raise ValueError("identified_series_colour_required")
    mask = np.max(np.abs(pixels - np.array(rgb)), axis=2) <= 18
    # Plot, legend, arrows, labels and other curves must be separated by a supplied
    # source-derived pixel mask; a rectangular box alone cannot distinguish them.
    spans = c.get("series_mask")
    if not isinstance(spans, list) or not 1 <= len(spans) <= 100000:
        raise ValueError("verified_series_mask_required")
    accepted = np.zeros((h, w), dtype=bool)
    for run in spans:
        if (
            not isinstance(run, (list, tuple))
            or len(run) != 3
            or any(type(v) is not int for v in run)
        ):
            raise ValueError("invalid_series_mask")
        y, a, b = run
        if not (0 <= y < h and 0 <= a <= b < w):
            raise ValueError("invalid_series_mask")
        accepted[y, a : b + 1] = True
    mask &= accepted
    requests = params.get("x_values")
    if not isinstance(requests, list) or not 1 <= len(requests) <= 256:
        raise ValueError("requested_x_values_required")
    rows = []
    for x in requests:
        x = float(x)
        if not math.isfinite(x):
            raise ValueError("invalid_requested_coordinate")
        col = round((x - x0) / kx + left)
        if not left <= col <= right:
            continue
        ys = np.flatnonzero(mask[:, col])
        ys = ys[(ys >= top) & (ys <= bottom)]
        if not ys.size or (np.diff(ys) > 2).any():
            continue
        lo, hi = sorted(
            (float(y0 + (ys[0] - 0.5 - top) * ky), float(y0 + (ys[-1] + 0.5 - top) * ky))
        )
        rows.append(
            dict(
                text=f"x={x:g}: y ≈ [{lo:g}, {hi:g}]",
                basis="calibrated_pixel_estimate",
                object_id=str(c.get("series_id") or "curve"),
                x=x,
                y_interval=[lo, hi],
                precision="read_from_pixels",
                bbox=[col / w, ys[0] / h, (col + 1) / w, (ys[-1] + 1) / h],
            )
        )
    return rows


def _molecular_observations(molecule, meta, *, raster):
    atoms, bonds = molecule["atoms"], molecule["bonds"]
    charges = {
        atom["id"]: {1: 3, 2: 2, 3: 1, 5: -1, 6: -2, 7: -3}.get(atom["charge_code"], 0)
        for atom in atoms
    }
    for line in molecule["properties"]:
        if line.startswith("M  CHG"):
            parts = line.split()[3:]
            for atom, value in zip(parts[::2], parts[1::2]):
                charges[int(atom)] = int(value)
    labels = {
        a["id"]: a["element"] + (f"({charges[a['id']]:+d})" if charges[a["id"]] else "")
        for a in atoms
    }
    common = dict(
        **meta,
        basis="machine_structure" if raster else "native_cdx",
        requires_review=raster,
        uncertainty="Image-based structure; check charge, bond order and stereochemistry on the source."
        if raster
        else "",
        position_precision="crop_only" if raster else "shape_envelope",
    )
    yield dict(
        **common, text=molecule["text"], atoms=atoms, bonds=bonds, properties=molecule["properties"]
    )
    orders = {1: "single", 2: "double", 3: "triple", 4: "aromatic"}
    for idx, b in enumerate(bonds):
        a, c = b["a"], b["b"]
        order = orders.get(b["order"], f"MDL order {b['order']}")
        stereo = {1: ", up", 4: ", either", 6: ", down"}.get(
            b["stereo"], "" if not b["stereo"] else f", stereo code {b['stereo']}"
        )
        yield {
            **common,
            "text": f"{labels[a]} #{a} — {labels[c]} #{c}: {order} bond{stereo}.",
            "object_id": f"{meta['object_id']}/bond/{idx + 1}",
            "bond": b,
            "endpoints": [a, c],
        }


def run_tool(name, *, source_path, page, bbox=None, image_bytes=None, params=None):
    params = params or {}
    kind = (
        "native_object"
        if name in {"native_chart", "native_shapes", "geometry_relations"}
        else "page_pixels"
    )
    result = dict(
        tool=name, version=VERSION, status="insufficient", evidence_kind=kind, observations=[]
    )
    try:
        if not (page is None and Path(source_path).suffix.lower() == ".docx") and (
            type(page) is not int or page < 1
        ):
            raise ValueError("invalid_physical_page")
        target = bounds(bbox) if bbox is not None else None
        if name in {"native_shapes", "native_chart", "geometry_relations"}:
            rows = native_records(name, source_path, page, target, params)
        elif name == "chemical_structure":
            rows = []
            available = tool_readiness()[name]["adapters"]
            if not any(v["ready"] for v in available.values()):
                return dict(result, status="unavailable", reason="molecular_tools_not_ready")
            structures = native_records(name, source_path, page, target, params)
            if structures and available["openbabel"]["ready"]:
                kind = "native_object"
                for entry in structures[:32]:
                    cdx = entry.pop("native_cdx")
                    parsed = recognize("openbabel", cdx)
                    rows.extend(
                        _molecular_observations(
                            parsed,
                            dict(
                                **entry,
                                tool_name="openbabel",
                                formula_source_sha256=hashlib.sha256(cdx).hexdigest(),
                            ),
                            raster=False,
                        )
                    )
            elif available["molvec"]["ready"] and image_bytes:
                parsed = recognize("molvec", image_bytes)
                rows = list(
                    _molecular_observations(
                        parsed, dict(bbox=target, object_id="crop", tool_name="molvec"), raster=True
                    )
                )
        elif name in {"chart_table", "caption_ocr"}:
            if not describe(name)["ready"]:
                return dict(result, status="unavailable", reason="local_model_not_ready")
            if name == "chart_table" and Path(source_path).suffix.lower() == ".pdf":
                # Numeric chart transcription must not silently project beyond a
                # measured path. Native marker evidence is handled by native_chart.
                import fitz

                from .teaching_figure_vector_chart import single_trace_support

                with fitz.open(source_path) as doc:
                    support = (
                        list(single_trace_support(doc[page - 1], target))
                        if 0 < page <= len(doc)
                        else []
                    )
                if support and not params.get("calibration"):
                    return dict(result, reason="trace_requires_axis_calibration")
            reading = recognize(name, image_bytes)
            if name == "chart_table":
                rows = [
                    dict(
                        **cell,
                        bbox=target,
                        object_id=f"crop/cell/{idx}",
                        basis="machine_chart_estimate",
                        position_precision="crop_only",
                        requires_review=True,
                        precision="unverified",
                        uncertainty="Model estimate; verify row, series and measured range on the source chart.",
                    )
                    for idx, cell in enumerate(chart_cells(reading["text"]))
                ]
            else:
                rows = [dict(**reading, bbox=target, object_id="crop")]
        elif name == "calibrated_curve":
            if not params.get("calibration") and Path(source_path).suffix.lower() == ".pdf":
                rows = native_records("native_chart", source_path, page, target, params)
                kind = "native_object"
                if not rows:
                    import fitz

                    from .teaching_figure_vector_chart import single_trace_support

                    with fitz.open(source_path) as doc:
                        rows = (
                            list(single_trace_support(doc[page - 1], target))
                            if 0 < page <= len(doc)
                            else []
                        )
                    kind = "page_pixels"
                    if not rows:
                        raise ValueError("verified_ticks_and_curve_mask_required")
            else:
                rows = _curve(image_bytes, params)
        else:
            return dict(result, status="unavailable", reason="unknown_tool")
        if not rows:
            return dict(result, reason="no_supported_observation", evidence_kind=kind)
        return dict(result, status="ok", evidence_kind=kind, observations=rows)
    except (
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        OverflowError,
        BadZipFile,
        ParseError,
        RuntimeError,
    ) as exc:
        reason = (
            str(exc)
            if isinstance(exc, ValueError) and str(exc).replace("_", "").isalnum()
            else "source_evidence_unavailable"
        )
        return dict(result, reason=reason)
