import socket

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
