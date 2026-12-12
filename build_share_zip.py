#!/usr/bin/env python3
"""Build dist/TakeSplitter.zip for sharing (Windows + Mac). Run: python build_share_zip.py

Why a script: a zip made on Windows loses the "executable" flag the Mac launcher needs,
and .bat files want Windows line endings while .command files need Unix ones.
"""
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "dist" / "TakeSplitter.zip"
TOP = "TakeSplitter"
# (source, name in zip, line endings, unix mode)
FILES = [
    (HERE / "take_splitter.py", "take_splitter.py", "\n", 0o755),
    (HERE / "share" / "README.txt", "README.txt", "\r\n", 0o644),
    (HERE / "share" / "Start-Windows.bat", "Start-Windows.bat", "\r\n", 0o644),
    (HERE / "share" / "Start-Mac.command", "Start-Mac.command", "\n", 0o755),
]

OUT.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    for src, name, eol, mode in FILES:
        text = src.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\n", eol)
        info = zipfile.ZipInfo(f"{TOP}/{name}", date_time=(2026, 11, 30, 12, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.create_system = 3  # Unix, so the permissions below are honoured on Mac
        info.external_attr = (0o100000 | mode) << 16
        z.writestr(info, text.encode("utf-8"))
print("Built", OUT, OUT.stat().st_size, "bytes")
