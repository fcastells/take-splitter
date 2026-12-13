import socket
import sys
from pathlib import Path

import pytest

import take_splitter as ts
from conftest import free_port


def test_safe_name():
    assert ts.safe_name('Lesson 1: "A/B"?') == "Lesson 1 A B"
    assert ts.safe_name("...") == "take"


def test_busy_port_moves_to_the_next_one():
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        srv = ts.start_server(port)
        try:
            assert srv.server_address[1] > port
        finally:
            srv.server_close()


def test_nothing_running():
    assert ts.find_running(free_port()) is None


def test_no_pywebview_means_browser(monkeypatch):
    monkeypatch.setitem(sys.modules, "webview", None)  # as if it were not installed
    assert ts.load_webview() is None


class FakeWindow:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def create_file_dialog(self, dialog_type, directory="", file_types=()):
        self.calls.append((dialog_type, file_types))
        return self.answer


def test_window_file_chooser():
    webview = pytest.importorskip("webview")
    from webview.util import parse_file_type

    for f in ts.VIDEO_TYPES:
        parse_file_type(f)  # pywebview refuses filters in any other shape
    window = FakeWindow(("/videos/a.mp4",))
    assert ts.window_dialog(window, "file") == "/videos/a.mp4"
    assert window.calls[0][0] == webview.FileDialog.OPEN and "*.mp4" in window.calls[0][1][0]
    folder = FakeWindow("/videos")
    assert ts.window_dialog(folder, "folder") == "/videos"
    assert folder.calls[0][0] == webview.FileDialog.FOLDER
    assert ts.window_dialog(FakeWindow(None), "file") is None


def test_export_writes_outside_the_export_folder_first(tmp_path, video, monkeypatch):
    # ffmpeg must not write into the export folder itself: on Windows, "Controlled folder access"
    # can block ffmpeg.exe in Videos and it then fails with "No such file or directory".
    out = tmp_path / "Takes"
    monkeypatch.setattr(ts, "OUT_OVERRIDE", out)
    monkeypatch.setattr(ts, "CACHE_ROOT", tmp_path / "data")
    seen = []
    real_popen = ts.subprocess.Popen

    def spy(cmd, *a, **kw):
        seen.append(Path(cmd[-1]))
        return real_popen(cmd, *a, **kw)

    monkeypatch.setattr(ts.subprocess, "Popen", spy)
    made = ts.export_take(video, 0, 2, "Orbit Method M4 L6", None)
    assert made == out / "Orbit Method M4 L6.mp4" and made.stat().st_size > 0
    assert not seen[0].is_relative_to(out)
    assert list(out.iterdir()) == [made]
    assert not list((tmp_path / "data").rglob("*.part.mp4"))


def test_export_explains_when_the_folder_refuses_the_file(tmp_path, video, monkeypatch):
    out = tmp_path / "Takes"
    monkeypatch.setattr(ts, "OUT_OVERRIDE", out)
    monkeypatch.setattr(ts, "CACHE_ROOT", tmp_path / "data")

    def refuse(src, dst):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(ts.shutil, "move", refuse)
    with pytest.raises(RuntimeError, match="Could not save the take in .*Takes"):
        ts.export_take(video, 0, 2, "take", None)
    assert not list(out.iterdir())
    assert not list((tmp_path / "data").rglob("*.part.mp4"))


def test_export_stops_before_encoding_when_the_folder_refuses_files(tmp_path, video, monkeypatch):
    out = tmp_path / "Takes"
    monkeypatch.setattr(ts, "OUT_OVERRIDE", out)
    monkeypatch.setattr(ts, "CACHE_ROOT", tmp_path / "data")
    real_touch = Path.touch

    def refuse(self, *a, **kw):
        if self.parent == out:
            raise PermissionError(13, "Access is denied")
        return real_touch(self, *a, **kw)

    def no_ffmpeg(*a, **kw):
        raise AssertionError("ffmpeg should not run")

    monkeypatch.setattr(Path, "touch", refuse)
    monkeypatch.setattr(ts.subprocess, "Popen", no_ffmpeg)
    with pytest.raises(RuntimeError, match="Could not save the take in .*Takes"):
        ts.export_take(video, 0, 2, "take", None)


def test_server_starts_without_a_name_lookup(monkeypatch):
    # socket.getfqdn can take ~35 s on macOS; starting the server must not call it.
    def slow(*a):
        raise AssertionError("getfqdn was called")

    monkeypatch.setattr(socket, "getfqdn", slow)
    srv = ts.start_server(free_port())
    srv.server_close()
