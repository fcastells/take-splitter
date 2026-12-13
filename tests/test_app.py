"""The app as a whole, over its local web interface."""
import importlib.util
import os
import re
import subprocess
import sys
import time
import urllib.error
from pathlib import Path
from urllib.parse import quote

import pytest

import take_splitter as ts
from conftest import app_command


def open_video(app, video):
    query = "?path=" + quote(str(video))
    for _ in range(150):
        job = app.get("/api/status" + query)
        assert job["status"] != "error", job["msg"]
        if job["status"] == "ready":
            return app.get("/api/state" + query)
        time.sleep(0.2)
    raise AssertionError("the video never became ready")


def export(app, video, **extra):
    body = {"path": str(video), "start": 8, "end": 13, "prefix": "", "height": None, "tracks": [1], **extra}
    job = app.post("/api/export", body)["job"]
    for _ in range(300):
        state = app.get("/api/export_status?job=" + job)
        if state["status"] != "working":
            return state
        time.sleep(0.2)
    raise AssertionError("the export never finished")


def duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True, check=True)
    return float(r.stdout)


def test_page_and_version(app):
    assert app.get("/api/ping") == {"app": "TakeSplitter", "version": ts.__version__}
    with app.request("/") as r:
        page = r.read().decode()
    assert f"version {ts.__version__}" in page and "__VERSION__" not in page


def test_open_and_export(app, video):
    state = open_video(app, video)
    assert state["duration"] == pytest.approx(20, abs=0.5)
    assert len(state["env"]) > 150

    first = export(app, video)
    assert first["status"] == "done", first.get("msg")
    assert Path(first["file"]).name == "practice session.mp4"
    assert duration(first["file"]) == pytest.approx(5, abs=0.3)

    second = export(app, video, height="720")
    assert Path(second["file"]).name == "practice session (2).mp4"
    assert not list(app.out.glob("*.part.mp4"))


def volume(path):
    """(mean, peak) volume of a file in dB."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-vn", "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True, check=True)
    return tuple(float(re.search(k + r"_volume: (-?[\d.]+) dB", r.stderr)[1]) for k in ("mean", "max"))


def test_export_volume(app, video):
    open_video(app, video)
    plain = volume(export(app, video, gain=0)["file"])
    quieter = volume(export(app, video, gain=-12)["file"])
    assert quieter[0] == pytest.approx(plain[0] - 12, abs=1)
    louder = volume(export(app, video, gain=30)["file"])
    assert louder[0] > plain[0] and louder[1] <= 0.5  # the limiter keeps peaks from clipping


def test_suggested_volume(app, video):
    open_video(app, video)
    tone = app.post("/api/loudness", {"path": str(video), "start": 8, "end": 13})
    assert -12 <= tone["gain"] < 0  # the test tone is loud, so "Auto" turns it down
    silence = app.post("/api/loudness", {"path": str(video), "start": 5.5, "end": 7.5})
    assert silence["gain"] == 0


def test_takes_and_trim_are_remembered(app, video):
    open_video(app, video)
    app.post("/api/takes", {"path": str(video), "takes": [{"s": 1, "e": 2}]})
    app.post("/api/takes", {"path": str(video), "trim": {"s": 2, "e": 18}})
    state = open_video(app, video)
    assert state["takes"] == [{"s": 1, "e": 2}] and state["trim"] == {"s": 2, "e": 18}


def test_requests_from_elsewhere_are_refused(app):
    for headers, body in (({"Host": "evil.example"}, None), ({"Content-Type": "text/plain"}, {})):
        with pytest.raises(urllib.error.HTTPError) as error:
            app.request("/api/quit" if body == {} else "/api/ping", body, headers)
        assert error.value.code == 403


def test_second_copy_hands_over(app, video):
    second = subprocess.run(app_command() + app.args + [str(video)], timeout=60)
    assert second.returncode == 0
    assert app.get("/api/files")["initial"] == str(video.resolve())
    assert app.proc.poll() is None


def test_quit(app):
    assert app.post("/api/quit", {}) == {"ok": True}
    assert app.proc.wait(timeout=20) == 0


def test_window_mode_starts_and_quits(app):
    """The app's own window opens and shows the page, and Quit closes it (needs a desktop session).
    Without pywebview (running from the source code) the app uses the browser instead."""
    app.post("/api/quit", {})
    app.proc.wait(timeout=20)
    app.proc = subprocess.Popen(app_command() + [a for a in app.args if a != "--no-window"] + ["--window"])
    native = sys.platform in ("win32", "darwin") and (
        bool(os.environ.get("TAKESPLITTER_BIN")) or importlib.util.find_spec("webview") is not None)
    for _ in range(150):
        try:
            state = app.get("/api/window")
            if state["window"] in ("none", "control") or state["page_loads"] >= 1:
                break
        except OSError:
            pass
        assert app.proc.poll() is None, "the app stopped while opening its window"
        time.sleep(0.2)
    else:
        raise AssertionError("the window did not show the page")
    if native:
        assert state["window"] == "native"
    time.sleep(1)
    assert app.proc.poll() is None, "the app stopped while opening its window"
    app.post("/api/quit", {})
    assert app.proc.wait(timeout=20) == 0


def test_second_copy_brings_the_window_forward(app, video):
    """A second copy hands the video over even when the first one shows its own window."""
    app.post("/api/quit", {})
    app.proc.wait(timeout=20)
    window_args = [a for a in app.args if a != "--no-window"] + ["--window"]
    app.proc = subprocess.Popen(app_command() + window_args)
    for _ in range(150):
        try:
            app.get("/api/ping")
            break
        except OSError:
            assert app.proc.poll() is None, "the app stopped while opening its window"
            time.sleep(0.2)
    second = subprocess.run(app_command() + window_args + [str(video)], timeout=60)
    assert second.returncode == 0
    assert app.get("/api/files")["initial"] == str(video.resolve())
    assert app.proc.poll() is None
    app.post("/api/quit", {})
    assert app.proc.wait(timeout=20) == 0
