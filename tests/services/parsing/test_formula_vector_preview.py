"""Exercise the optional local renderer with an independently constructed WMF."""

from functools import reduce
from io import BytesIO
import operator
import shutil
import struct
import subprocess

from PIL import Image
import pytest

from deeptutor.services.parsing.formula_vector_preview import rasterize


def _line_wmf(draw_line: bool) -> bytes:
    def record(function, *coordinates):
        return struct.pack(
            "<IH" + "h" * len(coordinates), len(coordinates) + 3, function, *coordinates
        )

    records = [record(0x020B, 0, 0), record(0x020C, 1000, 1000)]
    if draw_line:
        records.extend([record(0x0214, 50, 50), record(0x0213, 950, 950)])
    records.append(record(0))
    body = b"".join(records)
    placeable = struct.pack("<IHhhhhHI", 0x9AC6CDD7, 0, 0, 0, 1000, 1000, 1000, 0)
    checksum = reduce(operator.xor, struct.unpack("<10H", placeable))
    header = struct.pack("<HHHIHIH", 1, 9, 0x300, 9 + len(body) // 2, 1, 5, 0)
    return placeable + struct.pack("<H", checksum) + header + body


def test_mismatched_format_never_starts_converter(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name, **kwargs: "/usr/bin/" + name)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected converter"))
    assert rasterize(_line_wmf(True), ".emf") is None
    assert rasterize(b"PK\x03\x04", ".wmf") is None


def test_confined_draw_preserves_line_orientation_and_rejects_empty_vector():
    if not all(shutil.which(t) for t in ("soffice", "bwrap", "prlimit")):
        pytest.skip("optional restricted Draw renderer not installed")
    if subprocess.run(
        ["bwrap", "--unshare-all", "--ro-bind", "/", "/", "--", "/usr/bin/true"],
        capture_output=True,
        timeout=6,
    ).returncode:
        pytest.skip("user namespaces unavailable")
    pixels = rasterize(_line_wmf(True), ".wmf")
    assert pixels
    with Image.open(BytesIO(pixels)) as img:
        ink = img.convert("L").point(lambda v: 255 if v < 180 else 0)
        w, h = ink.size
        assert w > 20 and h > 20
        assert ink.crop((0, 0, w // 3, h // 3)).getbbox()
        assert ink.crop((w * 2 // 3, h * 2 // 3, w, h)).getbbox()
        assert not ink.crop((w * 2 // 3, 0, w, h // 3)).getbbox()
    assert rasterize(_line_wmf(False), ".wmf") is None
