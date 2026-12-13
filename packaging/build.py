#!/usr/bin/env python3
"""Build the standalone app for the computer this runs on: dist/TakeSplitter-<version>-<system>.zip

    python packaging/fetch_ffmpeg.py
    python packaging/build.py
"""
import argparse
import os
import platform
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from take_splitter import __version__  # noqa: E402

NAME = "Take Splitter"
IS_WIN, IS_MAC = sys.platform == "win32", sys.platform == "darwin"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ffmpeg-dir", type=Path, default=ROOT / "vendor")
    a = ap.parse_args()
    try:
        import webview  # noqa: F401  the app window; without it the app would quietly use the browser
    except ImportError:
        sys.exit("pywebview is missing: run  python -m pip install -r requirements-dev.txt  first.")
    exe = ".exe" if IS_WIN else ""
    tools = [a.ffmpeg_dir.resolve() / (t + exe) for t in ("ffmpeg", "ffprobe")]
    for tool in tools:
        if not tool.is_file():
            sys.exit(f"Missing {tool}: run packaging/fetch_ffmpeg.py first.")

    dist, work = ROOT / "dist", ROOT / "build"
    shutil.rmtree(dist, ignore_errors=True)
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--name", NAME,
           "--distpath", str(dist), "--workpath", str(work), "--specpath", str(work),
           "--add-data", f"{ROOT / 'LICENSE'}{os.pathsep}.",
           "--add-data", f"{ROOT / 'packaging' / 'THIRD-PARTY.txt'}{os.pathsep}."]
    for tool in tools:
        cmd += ["--add-binary", f"{tool}{os.pathsep}bin"]
    # pywebview picks its window code at run time, so name it here (its own PyInstaller hook adds the rest).
    if IS_MAC:
        cmd += ["--osx-bundle-identifier", "app.takesplitter", "--hidden-import", "webview.platforms.cocoa"]
    elif IS_WIN:
        cmd += ["--hidden-import", "webview.platforms.winforms", "--hidden-import", "webview.platforms.edgechromium"]
    subprocess.run(cmd + [str(ROOT / "take_splitter.py")], check=True)
    if IS_WIN:
        # Unzipping a downloaded zip marks every file as coming from the internet, and .NET then refuses to
        # load the app's own Python.Runtime.dll, which the window needs. This lets it load them.
        (dist / NAME / f"{NAME}.exe.config").write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n<configuration>\n  <runtime>\n'
            '    <loadFromRemoteSources enabled="true"/>\n  </runtime>\n</configuration>\n', encoding="utf-8")

    notes = ROOT / "packaging" / ("FIRST-OPEN-mac.txt" if IS_MAC else "FIRST-OPEN-windows.txt")
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
    out = dist / f"TakeSplitter-{__version__}-{'mac' if IS_MAC else 'windows'}-{arch}.zip"
    if IS_MAC:
        folder = dist / "zip" / NAME
        folder.mkdir(parents=True)
        # ditto keeps the permissions and links inside the .app, which a plain zip would lose.
        subprocess.run(["ditto", str(dist / f"{NAME}.app"), str(folder / f"{NAME}.app")], check=True)
        shutil.copy(notes, folder / "READ ME FIRST.txt")
        subprocess.run(["ditto", "-c", "-k", "--keepParent", str(folder), str(out)], check=True)
    else:
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted((dist / NAME).rglob("*")):
                if f.is_file():
                    z.write(f, Path(NAME) / f.relative_to(dist / NAME))
            z.write(notes, Path(NAME) / "READ ME FIRST.txt")
    print("Built", out, f"{out.stat().st_size / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
