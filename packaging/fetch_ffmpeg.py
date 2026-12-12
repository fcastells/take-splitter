#!/usr/bin/env python3
"""Download the pinned ffmpeg and ffprobe for this computer into vendor/ and check their checksums.

Used by the build pipeline. To update: change the URLs and checksums together.
"""
import hashlib
import io
import platform
import sys
import urllib.request
import zipfile
from pathlib import Path

VENDOR = Path(__file__).resolve().parent.parent / "vendor"
RIEDL = "https://ffmpeg.martin-riedl.de/download/macos"
# platform -> [(url, sha256)]
BUILDS = {
    "windows-x64": [
        ("https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip",
         "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd"),
    ],
    "macos-arm64": [
        (f"{RIEDL}/arm64/1795207104_9.1/ffmpeg.zip",
         "1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1"),
        (f"{RIEDL}/arm64/1795207104_9.1/ffprobe.zip",
         "6ef2df5f575042923a28537ab37adf936f28bf3e7b85de23a1447ed447ec1dbd"),
    ],
    "macos-x64": [
        (f"{RIEDL}/amd64/1795212433_9.1/ffmpeg.zip",
         "35b3d82cccc2c1d644d49d15f5e57eb913a08ef68f798042c90eecec62c51f1e"),
        (f"{RIEDL}/amd64/1795212433_9.1/ffprobe.zip",
         "41ca7b7cba7992e33f1da3f1bf54db8ec103a4d387b1bfac3162062e8b1074ad"),
    ],
}


def this_platform():
    if sys.platform == "win32":
        return "windows-x64"
    if sys.platform == "darwin":
        return "macos-arm64" if platform.machine() == "arm64" else "macos-x64"
    sys.exit("No pinned ffmpeg for this system.")


def main():
    VENDOR.mkdir(exist_ok=True)
    for url, expected in BUILDS[this_platform()]:
        print("Downloading", url)
        request = urllib.request.Request(url, headers={"User-Agent": "take-splitter-build"})
        with urllib.request.urlopen(request, timeout=300) as response:
            data = response.read()
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected:
            sys.exit(f"Checksum mismatch for {url}\n expected {expected}\n got      {actual}")
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                name = Path(info.filename).name
                if name in ("ffmpeg", "ffprobe", "ffmpeg.exe", "ffprobe.exe"):
                    target = VENDOR / name
                    target.write_bytes(z.read(info))
                    target.chmod(0o755)
                    print("  ->", target)


if __name__ == "__main__":
    main()
