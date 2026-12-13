import socket
import sys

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
