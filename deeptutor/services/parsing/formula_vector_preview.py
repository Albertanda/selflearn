"""Optional, isolated WMF/EMF rasterization. A missing sandbox is a normal miss."""

from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import BoundedSemaphore

from PIL import Image

_SLOTS = BoundedSemaphore(2)
_PNG_FILTER = (
    'png:draw_png_Export:{"PixelWidth":{"type":"long","value":"2100"},'
    '"PixelHeight":{"type":"long","value":"2970"}}'
)


def rasterize(data: bytes, extension: str) -> bytes | None:
    tools = [shutil.which(name, path="/usr/bin:/bin") for name in ("bwrap", "prlimit", "soffice")]
    if not all(tools) or not (0 < len(data) <= 8_000_000):
        return None
    if extension == ".emf" and data[:4] == b"\x01\x00\x00\x00" and data[40:44] == b" EMF":
        input_filter = "EMF - MS Windows Metafile"
    elif extension == ".wmf" and data[:4] in (
        b"\xd7\xcd\xc6\x9a",
        b"\x01\x00\x09\x00",
        b"\x02\x00\x09\x00",
    ):
        input_filter = "WMF - MS Windows Metafile"
    else:
        return None
    bwrap, prlimit, soffice = tools
    with _SLOTS, tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        name = "formula" + extension
        source = directory / name
        source.write_bytes(data)
        output = directory / "out"
        output.mkdir()
        args = [
            prlimit,
            "--as=2147483648",
            "--fsize=8388608",
            "--cpu=10",
            "--nofile=128",
            "--",
            bwrap,
            "--unshare-all",
            "--die-with-parent",
            "--new-session",
            "--clearenv",
            "--ro-bind",
            "/usr",
            "/usr",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--tmpfs",
            "/tmp",
            "--setenv",
            "HOME",
            "/tmp",
            "--setenv",
            "PATH",
            "/usr/bin",
            "--setenv",
            "LANG",
            "C.UTF-8",
            "--setenv",
            "SAL_USE_VCLPLUGIN",
            "svp",
        ]
        for lib in ("/lib", "/lib64", "/bin", "/etc/libreoffice", "/var/cache/fontconfig"):
            if os.path.exists(lib):
                args += ["--ro-bind", lib, lib]
        if Path("/etc/fonts").is_dir():
            args += ["--ro-bind", "/etc/fonts", "/etc/fonts"]
        args += [
            "--ro-bind",
            str(source),
            "/" + name,
            "--bind",
            str(output),
            "/out",
            "--chdir",
            "/tmp",
            soffice,
            "-env:UserInstallation=file:///tmp/profile",
            "--headless",
            "--nologo",
            "--norestore",
            "--infilter=" + input_filter,
            "--convert-to",
            _PNG_FILTER,
            "--outdir",
            "/out",
            "/" + name,
        ]
        try:
            subprocess.run(
                args,
                check=True,
                timeout=18,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            image_path = output / "formula.png"
            if image_path.is_symlink() or not 0 < image_path.stat().st_size <= 8_388_608:
                return None
            with Image.open(image_path, formats=["PNG"]) as im:
                if im.width * im.height > 8_000_000:
                    return None
                rgba = im.convert("RGBA")
                background = Image.new("RGBA", rgba.size, "white")
                background.alpha_composite(rgba)
                pixels = background.convert("RGB")
                # Draw exports the imported graphic on a white sheet. Keep
                # its ink, including coloured signs and detached accents.
                ink = pixels.convert("L").point(lambda v: 255 if v < 250 else 0).getbbox()
                if not ink:
                    return None
                x0, y0, x1, y1 = ink
                pixels = pixels.crop(
                    (max(0, x0 - 3), max(0, y0 - 3), min(im.width, x1 + 3), min(im.height, y1 + 3))
                )
                pixels.thumbnail((1600, 1600))
                result = BytesIO()
                pixels.save(result, format="PNG")
                return result.getvalue()
        except (OSError, ValueError, subprocess.SubprocessError, Image.DecompressionBombError):
            return None
