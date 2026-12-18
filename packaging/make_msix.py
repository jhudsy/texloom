"""Packs the built Windows app (dist/TeXLoom, from texloom-app.spec) as TeXLoom Desktop for the
Microsoft Store: dist/TeXLoom-Desktop.msix, unsigned (the Store signs what it publishes).

    uv run --with pillow python packaging/make_msix.py

Needs Windows and the Windows SDK (makeappx, makepri: on GitHub's Windows runners). The manifest
is packaging/msix/AppxManifest.xml; the logos are made from the app's icon here.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
ICON = ROOT / "texloom" / "assets" / "icon.png"

# (name, size at 100%): each also at 200% and 400%. Square44x44Logo is the taskbar's and Start's
# small icon, wanted at exact sizes as well (targetsize, "unplated": no coloured plate behind it).
LOGOS = [("Square44x44Logo", 44), ("Square150x150Logo", 150), ("StoreLogo", 50)]
TARGET_SIZES = [16, 20, 24, 30, 32, 36, 40, 48, 60, 64, 72, 80, 96, 256]


def store_version() -> str:
    """0.5.8 → 0.5.8.0: the Store wants four numbers, the last 0."""
    v = re.search(r'__version__ = "([^"]+)"', (ROOT / "texloom" / "__init__.py").read_text())[1]
    parts = [int(x) for x in re.findall(r"\d+", v)[:3]]
    return ".".join(map(str, parts + [0] * (4 - len(parts))))


def sdk_tool(name: str) -> str:
    """The newest Windows SDK's x64 copy of a tool."""
    kits = Path(r"C:\Program Files (x86)\Windows Kits\10\bin")
    found = sorted(kits.glob(f"10.*/x64/{name}"), key=lambda p: [int(x) for x in p.parent.parent.name.split(".")])
    if not found:
        raise SystemExit(f"{name} not found: install the Windows SDK")
    return str(found[-1])


def logos(assets: Path) -> None:
    icon = Image.open(ICON).convert("RGBA")
    assets.mkdir(parents=True)

    def save(size: int, name: str) -> None:
        icon.resize((size, size), Image.LANCZOS).save(assets / name)

    for name, size in LOGOS:
        for scale in (100, 200, 400):
            save(size * scale // 100, f"{name}.scale-{scale}.png")
    for size in TARGET_SIZES:
        save(size, f"Square44x44Logo.targetsize-{size}.png")
        save(size, f"Square44x44Logo.targetsize-{size}_altform-unplated.png")
        save(size, f"Square44x44Logo.targetsize-{size}_altform-lightunplated.png")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--app", type=Path, default=ROOT / "dist" / "TeXLoom", help="the built app folder")
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "TeXLoom-Desktop.msix")
    a = ap.parse_args()
    if not (a.app / "TeXLoom.exe").exists():
        raise SystemExit(f"no TeXLoom.exe in {a.app}: build the app first (packaging/texloom-app.spec)")

    layout = a.out.with_suffix(".layout")
    shutil.rmtree(layout, ignore_errors=True)
    shutil.copytree(a.app, layout)
    shutil.copy2(layout / "TeXLoom.exe", layout / "TeXLoom-startup.exe")  # the startup task's (texloom/packaged.py)
    version = store_version()
    manifest = (ROOT / "packaging" / "msix" / "AppxManifest.xml").read_text(encoding="utf-8")
    (layout / "AppxManifest.xml").write_text(manifest.replace("{version}", version), encoding="utf-8")
    logos(layout / "Assets")

    # resources.pri: how Windows picks the logo of the right size and scale
    makepri = sdk_tool("makepri.exe")
    config = a.out.with_name("priconfig.xml")
    subprocess.run([makepri, "createconfig", "/cf", str(config), "/dq", "en-US", "/pv", "10.0.0", "/o"], check=True)
    subprocess.run([makepri, "new", "/pr", str(layout), "/cf", str(config), "/mn", str(layout / "AppxManifest.xml"),
                    "/of", str(layout / "resources.pri"), "/o"], check=True)
    config.unlink()

    a.out.unlink(missing_ok=True)
    subprocess.run([sdk_tool("makeappx.exe"), "pack", "/d", str(layout), "/p", str(a.out), "/o"], check=True)
    shutil.rmtree(layout)
    print(f"{a.out} (TeXLoom Desktop {version})")


if __name__ == "__main__":
    main()
