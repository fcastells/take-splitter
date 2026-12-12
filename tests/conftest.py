"""Shared fixtures. Set TAKESPLITTER_BIN to run the app tests against a packaged build."""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def app_command():
    binary = os.environ.get("TAKESPLITTER_BIN")
    return [str(Path(binary).resolve())] if binary else [sys.executable, str(ROOT / "take_splitter.py")]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def video(tmp_path_factory):
    """20 s test recording: three 'takes' (tone) separated by two 3 s silences."""
    folder = tmp_path_factory.mktemp("recordings")
    out = folder / "practice session.mp4"
    tone = "if(between(t,0,5)+between(t,8,13)+between(t,16,20),0.5*sin(2*PI*440*t),0)"
    subprocess.run(["ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=20",
                    "-f", "lavfi", "-i", f"aevalsrc='{tone}':s=44100:d=20",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-aac_coder", "twoloop", str(out)], check=True)
    return out


class App:
    def __init__(self, data: Path, out: Path, port: int):
        self.data, self.out, self.port = data, out, port
        self.url = f"http://127.0.0.1:{port}"
        self.args = ["--port", str(port), "--data-dir", str(data), "--out", str(out), "--no-browser", "--no-window"]
        self.proc = subprocess.Popen(app_command() + self.args)
        for _ in range(150):
            try:
                self.get("/api/ping")
                return
            except OSError:
                assert self.proc.poll() is None, "the app stopped while starting"
                time.sleep(0.2)
        raise AssertionError("the app did not answer")

    def request(self, path, body=None, headers=None):
        req = urllib.request.Request(self.url + path, data=None if body is None else json.dumps(body).encode(),
                                     headers=headers if headers is not None else {"Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req, timeout=30)

    def get(self, path):
        with self.request(path) as r:
            return json.loads(r.read())

    def post(self, path, body):
        with self.request(path, body) as r:
            return json.loads(r.read())

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


@pytest.fixture
def app(tmp_path, video):
    data = tmp_path / "data"
    data.mkdir()
    # Keep the tests away from the real Videos folder.
    (data / "settings.json").write_text(json.dumps({"video_dir": str(video.parent)}))
    a = App(data, tmp_path / "My Takes", free_port())
    yield a
    a.stop()
