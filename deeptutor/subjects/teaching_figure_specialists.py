"""Offline optional recognizers. Tools, models and GPU access are operator-configured."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from PIL import Image

TOOLS = {
    "openbabel": ("Open Babel CDX", "native", "SELFLEARN_OBABEL"),
    "molvec": ("MolVec", "pixels", "SELFLEARN_MOLVEC_JAR"),
    "chart_table": ("PP-Chart2Table", "pixels", "SELFLEARN_CHART_MODEL"),
    "caption_ocr": ("PaddleOCR-VL", "pixels", "SELFLEARN_CAPTION_MODEL"),
}
VERSION = "figure-specialist-1"


def _setting(key):
    return os.environ.get(key.upper(), "")


def _file(value):
    p = Path(value) if value else None
    return p.resolve() if p and p.is_absolute() and p.is_file() else None


def _program(key, default=None):
    return _file(_setting(key) or (shutil.which(default) if default else None))


def _paddle_python(tool):
    return _setting(
        "selflearn_chart_python" if tool == "chart_table" else "selflearn_caption_python"
    ) or _setting("selflearn_paddle_python")


def _config(tool):
    if tool == "openbabel":
        return [_program("selflearn_obabel", "obabel")]
    if tool == "molvec":
        return [_program("selflearn_figure_java", "java"), _file(_setting("selflearn_molvec_jar"))]
    python = _file(_paddle_python(tool))
    d = Path(_setting(TOOLS[tool][2]))
    weights = (
        d.resolve()
        if d.is_absolute()
        and d.is_dir()
        and any(p.suffix in {".pdparams", ".safetensors"} for p in d.glob("*"))
        else None
    )
    return [python, weights]


def _chart_runtime():
    value = _setting("selflearn_chart_paddlex_dir")
    if value:
        p = Path(value)
        if p.is_absolute() and (p / "paddlex/__init__.py").is_file():
            return p.resolve()
    return None


def _fingerprint(tool, paths):
    h = hashlib.sha256((tool + VERSION).encode())
    for module in [Path(__file__), Path(__file__).with_name("teaching_figure_paddle_worker.py")]:
        stamp = module.stat()
        h.update(f"{stamp.st_size}:{stamp.st_mtime_ns}".encode())
    for p in paths:
        for f in [p] if p.is_file() else sorted(x for x in p.iterdir() if x.is_file()):
            st = f.stat()
            h.update(f"{f}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}\n".encode())
    if tool in {"chart_table", "caption_ocr"}:
        h.update((_paddle_python(tool) + _setting("selflearn_figure_device")).encode())
        site = Path(_paddle_python(tool)).parent.parent / "lib"
        metadatas = list(site.glob("python*/site-packages/paddl*.dist-info/METADATA"))
        if tool == "chart_table" and _chart_runtime():
            metadatas += list(_chart_runtime().glob("paddlex-*.dist-info/METADATA"))
        for file in sorted(metadatas):
            h.update(str(file).encode())
            h.update(str(file.stat().st_mtime_ns).encode())
    return h.hexdigest()


def _receipt_dir():
    return Path(
        _setting("selflearn_figure_probe_dir") or (Path.home() / ".cache/selflearn/figure-tools")
    )


def describe(tool):
    paths = _config(tool)
    row = dict(
        display_name=TOOLS[tool][0],
        configured=all(paths),
        ready=False,
        version=None,
        reason="missing_local_dependency",
    )
    if all(paths) and shutil.which("bwrap") and shutil.which("prlimit"):
        row.update(version=_fingerprint(tool, paths), reason="self_test_required")
        try:
            receipt = json.loads((_receipt_dir() / (tool + ".json")).read_text())
        except (OSError, ValueError):
            receipt = {}
        if receipt.get("version") == row["version"]:
            row.update(
                ready=receipt.get("passed") is True,
                reason=None
                if receipt.get("passed") is True
                else receipt.get("reason", "self_test_failed"),
            )
    return row


def image_png(data):
    if not data or len(data) > 24 * 1024 * 1024:
        raise ValueError("missing_or_oversize_image")
    with Image.open(io.BytesIO(data)) as im:
        if im.width * im.height > 16_000_000 or im.width < 2 or im.height < 2:
            raise ValueError("image_dimensions")
        rgb = im.convert("RGB")
        buffer = io.BytesIO()
        rgb.save(buffer, "PNG")
        return buffer.getvalue()


def _sandbox(tool, paths, work, argv):
    cmd = [
        "bwrap",
        "--unshare-all",
        "--new-session",
        "--die-with-parent",
        "--clearenv",
        "--tmpfs",
        "/tmp",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--setenv",
        "HOME",
        "/tmp",
        "--setenv",
        "TMPDIR",
        "/tmp",
        "--setenv",
        "PATH",
        "/usr/bin:/bin",
        "--setenv",
        "LANG",
        "C.UTF-8",
    ]

    def bind(p):
        if Path(p).exists():
            cmd.extend(["--ro-bind", str(p), str(p)])

    for p in (
        "/usr",
        "/lib",
        "/lib64",
        "/bin",
        "/etc/ld.so.cache",
        "/etc/fonts",
        "/etc/alternatives",
        "/etc/java-21-openjdk",
        "/etc/java-17-openjdk",
    ):
        bind(p)
    for p in paths:
        if p.is_dir():
            bind(p)
        elif p.name == "java":
            jhome = p.parent.parent
            bind(jhome)
            # Debian JRE config files can live outside JAVA_HOME, including a relocated install.
            conf = (jhome / "conf/security/java.security").resolve()
            if conf.name == "java.security" and conf.parent.name == "security":
                bind(conf.parent.parent)
        else:
            bind(p)
    if tool == "openbabel":
        root = paths[0].parent.parent
        for k, d in (
            ("BABEL_LIBDIR", "lib/x86_64-linux-gnu/openbabel"),
            ("BABEL_DATADIR", "share/openbabel"),
        ):
            base = root / d
            if base.exists():
                options = sorted(x for x in base.iterdir() if x.is_dir())
                if options:
                    bind(options[-1])
                    cmd.extend(["--setenv", k, str(options[-1])])
        if root != Path("/usr") and (root / "lib").is_dir():
            bind(root / "lib")
            cmd.extend(["--setenv", "LD_LIBRARY_PATH", f"{root}/lib:{root}/lib/x86_64-linux-gnu"])
    if tool in {"caption_ocr", "chart_table"}:
        venv = Path(_paddle_python(tool)).parent.parent
        if tool == "chart_table" and _chart_runtime():
            bind(_chart_runtime() / "paddlex")
            for dist in _chart_runtime().glob("paddlex-*.dist-info"):
                bind(dist)
        if (venv / "pyvenv.cfg").is_file():
            bind(venv)
            # uv-managed interpreters keep their stdlib and libpython outside the venv.
            interpreter = paths[0]
            bind(interpreter.parent.parent)
            lexical_python = next(
                (
                    x
                    for x in (venv / "bin").glob("python*")
                    if x.is_symlink() and x.readlink().is_absolute()
                ),
                venv / "bin/python",
            )
            if lexical_python.is_symlink() and lexical_python.readlink().is_absolute():
                alias = lexical_python.readlink().parent.parent
                if alias != interpreter.parent.parent:
                    cmd.extend(["--ro-bind", str(interpreter.parent.parent), str(alias)])
        runtime = Path(__file__).with_name("teaching_figure_paddle_worker.py")
        bind(runtime)
        cmd.extend(
            [
                "--setenv",
                "HF_HUB_OFFLINE",
                "1",
                "--setenv",
                "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK",
                "True",
                "--setenv",
                "OMP_NUM_THREADS",
                "2",
            ]
        )
        if _setting("selflearn_figure_device") == "gpu:0":
            for p in (Path("/dev/dxg"), *Path("/dev").glob("nvidia*")):
                if p.is_char_device():
                    cmd.extend(["--dev-bind", str(p), str(p)])
            cmd.extend(
                [
                    "--setenv",
                    "CUDA_VISIBLE_DEVICES",
                    "0",
                    "--setenv",
                    "CUDA_LAUNCH_BLOCKING",
                    "1",
                    "--setenv",
                    "FLAGS_fraction_of_gpu_memory_to_use",
                    "0.30",
                    "--setenv",
                    "FLAGS_allocator_strategy",
                    "auto_growth",
                ]
            )
            bind("/usr/lib/wsl/lib")
            cmd.extend(["--setenv", "LD_LIBRARY_PATH", "/usr/lib/wsl/lib"])
    cmd.extend(
        [
            "--bind",
            str(work),
            "/job",
            "--chdir",
            "/job",
            "--",
            "prlimit",
            "--core=0",
            "--fsize=33554432",
            "--nofile=256",
            "--cpu=220",
            "--",
            *map(str, argv),
        ]
    )
    # Both streams are bounded on disk by the child's file-size limit.
    from signal import SIGKILL

    with (work / "stdout").open("wb") as out, (work / "stderr").open("wb") as err:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True
        )
        try:
            code = proc.wait(timeout=240 if tool in {"chart_table", "caption_ocr"} else 40)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            raise ValueError("specialist_timeout") from None
    if code:
        # Classify failures without exposing subprocess paths or source text to clients.
        with (work / "stderr").open("rb") as err:
            err.seek(max(0, (work / "stderr").stat().st_size - 16384))
            message = err.read(16384).decode("utf-8", "replace").lower()
        if "out of memory" in message or "resourceexhausted" in message or code in (-9, 137):
            raise ValueError("local_resource_limit")
        if "no module named" in message or "shared object file" in message:
            raise ValueError("local_dependency_missing")
        if "bwrap:" in message or "operation not permitted" in message:
            raise ValueError("sandbox_unavailable")
        if "cuda" in message and "error" in message:
            raise ValueError("local_device_error")
        raise ValueError("local_specialist_failed")
    return (work / "stdout").read_bytes()[:2_000_000]


def _mol(text):
    lines = text.splitlines()
    # V2000 preserves atom IDs, planar coordinates, charge and bond stereo codes.
    if len(lines) < 5 or "V2000" not in lines[3]:
        raise ValueError("invalid_molfile")
    na, nb = int(lines[3][:3]), int(lines[3][3:6])
    if not 0 < na <= 999 or nb > 999 or len(lines) < 4 + na + nb or "M  END" not in lines:
        raise ValueError("incomplete_structure")
    atoms = []
    for i, line in enumerate(lines[4 : 4 + na], 1):
        atoms.append(
            dict(
                id=i,
                element=line[31:34].strip(),
                x=float(line[:10]),
                y=float(line[10:20]),
                charge_code=int(line[36:39].strip() or 0),
            )
        )
    bonds = []
    for line in lines[4 + na : 4 + na + nb]:
        a, b = int(line[:3]), int(line[3:6])
        if not 1 <= a <= na or not 1 <= b <= na:
            raise ValueError("bond_out_of_range")
        bonds.append(dict(a=a, b=b, order=int(line[6:9]), stereo=int(line[9:12].strip() or 0)))
    return dict(
        atoms=atoms,
        bonds=bonds,
        properties=[
            line for line in lines[4 + na + nb :] if line.startswith("M  ") and line != "M  END"
        ],
        molfile=text,
        text=f"{na} atoms, {nb} bonds. " + ", ".join(f"{a['id']}:{a['element']}" for a in atoms),
    )


def chart_cells(value):
    rows = []
    for line in value.splitlines():
        if not line.strip():
            continue
        if "|" not in line:
            raise ValueError("unstructured_chart_table")
        fields = [field.strip() for field in line.strip().strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", x) for x in fields):
            continue
        rows.append(fields)
    if len(rows) < 2 or not 2 <= len(rows[0]) <= 64 or len(set(rows[0][1:])) != len(rows[0]) - 1:
        raise ValueError("ambiguous_chart_headers")
    headers = rows[0]
    if any(not h for h in headers[1:]) or any(len(row) != len(headers) for row in rows[1:]):
        raise ValueError("incomplete_chart_table")
    return [
        dict(row=row[0], column=headers[i], value=cell, text=f"{row[0]} · {headers[i]}: {cell}")
        for row in rows[1:]
        if row[0]
        for i, cell in enumerate(row[1:], 1)
        if cell
    ]


def _invoke(tool, paths, work, source):
    if tool == "openbabel":
        if not source.startswith(b"VjCD0100") or len(source) > 1_048_576:
            raise ValueError("invalid_cdx")
        (work / "structure.cdx").write_bytes(source)
        out = _sandbox(tool, paths, work, [paths[0], "-icdx", "/job/structure.cdx", "-omol"])
        return _mol(out.decode("utf-8", "replace"))
    (work / "input").mkdir()
    (work / "output").mkdir()
    (work / "input/crop.png").write_bytes(image_png(source))
    if tool == "molvec":
        _sandbox(
            tool,
            paths,
            work,
            [
                paths[0],
                "-Xmx768m",
                "-Djava.awt.headless=true",
                "-Duser.home=/tmp",
                "-Djava.io.tmpdir=/tmp",
                "-jar",
                paths[1],
                "-dir",
                "/job/input",
                "-outDir",
                "/job/output",
                "-parallel",
                "1",
            ],
        )
        files = list((work / "output").glob("*.mol"))
        if len(files) != 1 or files[0].stat().st_size > 1_000_000:
            raise ValueError("no_structure")
        return _mol(files[0].read_text())
    vpython = _paddle_python(tool)
    device = "gpu:0" if _setting("selflearn_figure_device") == "gpu:0" else "cpu"
    _sandbox(
        tool,
        paths,
        work,
        [
            vpython,
            "-I",
            Path(__file__).with_name("teaching_figure_paddle_worker.py"),
            tool,
            paths[1],
            device,
            str(_chart_runtime() or "") if tool == "chart_table" else "",
        ],
    )
    f = work / "output/result.json"
    if not f.exists() or f.stat().st_size > 200_000:
        raise ValueError("no_reading")
    value = json.loads(f.read_text())
    if not isinstance(value, str) or not value.strip():
        raise ValueError("no_reading")
    return dict(
        text=value.strip(),
        basis="machine_caption" if tool == "caption_ocr" else "machine_chart_table",
        position_precision="crop_only",
        requires_review=True,
    )


def recognize(tool, data, *, probe=False):
    paths = _config(tool)
    if not all(paths) or (not probe and not describe(tool)["ready"]):
        raise ValueError("specialist_not_ready")
    with tempfile.TemporaryDirectory(prefix="selflearn-figure-") as wd:
        return _invoke(tool, paths, Path(wd), data)


def selftest(tool):
    from PIL import ImageDraw

    if tool not in TOOLS:
        raise ValueError("unknown_tool")
    status = describe(tool)
    if not status["configured"]:
        return status
    if tool == "openbabel":
        # Fixed, harmless ethane CDX fixture, encoded using ChemDraw's documented binary tags.
        import struct

        def obj(tag, i, *props):
            return struct.pack("<HI", tag, i) + b"".join(props) + b"\0\0"

        def prop(tag, data):
            return struct.pack("<HH", tag, len(data)) + data

        def node(i, x):
            return obj(0x8004, i, prop(0x0200, struct.pack("<ii", 0, x * 65536)))

        bond = obj(
            0x8005, 4, prop(0x0604, struct.pack("<I", 2)), prop(0x0605, struct.pack("<I", 3))
        )
        fixture = (
            b"VjCD0100\x04\x03\x02\x01"
            + bytes(16)
            + obj(0x8001, 1, obj(0x8003, 5, node(2, 0), node(3, 24), bond))
            + b"\0\0"
        )
    else:
        img = Image.new("RGB", (350, 180), "white")
        draw = ImageDraw.Draw(img)
        if tool == "molvec":
            draw.line([(55, 95), (105, 65), (155, 95), (205, 65)], fill="black", width=4)
        elif tool == "chart_table":
            draw.line([(30, 10), (30, 140), (330, 140)], fill="black", width=2)
            for x, h, t in [(65, 40, "A"), (155, 80, "B"), (245, 120, "C")]:
                draw.text((x, 140 - h - 17), str(h // 4), fill="black", font_size=15)
                draw.rectangle((x, 140 - h, x + 30, 139), fill="blue")
                draw.text((x, 146), t, fill="black")
        else:
            draw.text((45, 65), "Figure 27", fill="black", font_size=42)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        fixture = buf.getvalue()
    try:
        result = recognize(tool, fixture, probe=True)
        if tool == "openbabel":
            ok = len(result["atoms"]) == 2 and len(result["bonds"]) == 1
        elif tool == "molvec":
            ok = len(result["atoms"]) == 4 and len(result["bonds"]) == 3
        elif tool == "chart_table":
            cells = chart_cells(result["text"])
            ok = all(
                any(tag in {c["row"], c["column"]} and c["value"] == n for c in cells)
                for tag, n in [("A", "10"), ("B", "20"), ("C", "30")]
            )
        else:
            ok = "27" in result["text"]
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        ok = False
        reason = str(exc) if isinstance(exc, ValueError) else "local_runtime_failure"
    receipt = dict(
        version=status["version"],
        passed=bool(ok),
        reason=None if ok else locals().get("reason", "self_test_mismatch"),
    )
    directory = _receipt_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as f:
        json.dump(receipt, f)
    os.replace(f.name, directory / (tool + ".json"))
    return dict(describe(tool), reason=None if ok else locals().get("reason", "self_test_mismatch"))
