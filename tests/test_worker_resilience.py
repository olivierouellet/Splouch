"""The console read loops outlive a bug.

Nothing restarts a worker thread that dies while the kiosk stays connected (only a
new `/ws/scoreboard` or `/ws/settings` socket does), so an exception escaping a
read loop froze the board on its last packet for the rest of the meet.
"""

import io
import socket
import threading
import time

import state
import worker


def test_a_tcp_read_loop_retries_after_an_unexpected_error(monkeypatch):
    server = socket.create_server(("127.0.0.1", 0))
    port = server.getsockname()[1]

    def serve():
        with server:
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                with conn:
                    conn.sendall(b"x")
                    time.sleep(0.3)

    threading.Thread(target=serve, daemon=True).start()

    class _Decoder:
        tcp_endpoint = ("127.0.0.1", port)
        post_open_bytes = b""

    def boom(c, buf):
        raise RuntimeError("decoder bug")

    statuses: list[str] = []
    monkeypatch.setattr(state, "_decoder", _Decoder())
    monkeypatch.setattr(worker, "_ingest_byte", boom)
    monkeypatch.setattr(worker, "_tick", lambda: None)
    monkeypatch.setattr(worker, "_drain_cmds", lambda: None)
    monkeypatch.setattr(
        worker, "_set_serial_status", lambda st, msg="": statuses.append(st)
    )
    monkeypatch.setattr(state, "_worker_gen", 1)
    t = threading.Thread(target=worker._run_live_tcp, args=(1,), daemon=True)
    t.start()
    deadline = time.time() + 3
    while "error" not in statuses and time.time() < deadline:
        time.sleep(0.02)
    try:
        assert "error" in statuses
        assert t.is_alive()  # waiting to reconnect, not dead
    finally:
        state._worker_gen = 2
        t.join(2)
        server.close()
    assert not t.is_alive()


def test_a_packet_while_the_recording_closes_is_not_an_error(monkeypatch):
    handle = io.StringIO()
    handle.close()  # /test_record_stop closed it after the worker read it
    monkeypatch.setattr(state, "_record_handle", handle)
    monkeypatch.setattr(state, "_record_raw", False)
    monkeypatch.setattr(state, "_debug_serial", False)
    monkeypatch.setattr(worker, "_drain_cmds", lambda: None)
    monkeypatch.setattr(worker, "_apply_updates", lambda u: None)

    class _Decoder:
        def feed(self, buf):
            return {}

    monkeypatch.setattr(state, "_decoder", _Decoder())
    worker._handle_packet([0x41])  # no ValueError

    monkeypatch.setattr(state, "_record_raw", True)
    monkeypatch.setattr(state, "_record_raw_count", 3)
    worker._record_raw_byte(0x41)
    worker._record_raw_boundary()
