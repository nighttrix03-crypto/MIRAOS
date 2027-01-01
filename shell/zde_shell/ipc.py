"""Non-blocking UDS client on the GLib main loop, with bounded-backoff reconnects."""

from __future__ import annotations

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from .protocol import KIND_COMMAND, KIND_EVENT, FrameParser, encode  # noqa: E402


class IpcClient:
    def __init__(self, path, on_event, on_connection_change=None):
        self.path = str(path)
        self.on_event = on_event
        self.on_connection_change = on_connection_change or (lambda _ok: None)
        self._conn: Gio.UnixConnection | None = None
        self._parser = FrameParser()
        self._backoff = 0.2
        self._retry_id = 0
        self._out_queue: list[bytes] = []
        self._writing = False
        self._connect()

    def send_command(self, cmd: str, arg=None) -> bool:
        if self._conn is None:
            return False
        payload: dict = {"cmd": cmd}
        if arg is not None:
            payload["arg"] = arg
        # Bounded queue: no unbounded growth and no blocking
        if len(self._out_queue) >= 64:
            return False
        self._out_queue.append(encode(KIND_COMMAND, payload))
        self._flush()
        return True

    def _flush(self) -> None:
        if self._writing or self._conn is None or not self._out_queue:
            return
        self._writing = True
        data = self._out_queue.pop(0)
        try:
            self._conn.get_output_stream().write_all_async(
                data, GLib.PRIORITY_DEFAULT, None, self._on_written, None
            )
        except GLib.Error:
            self._writing = False
            self._drop()

    def _on_written(self, stream, result, _data):
        self._writing = False
        try:
            stream.write_all_finish(result)
        except GLib.Error:
            self._drop()
            return
        self._flush()

    def _connect(self) -> None:
        client = Gio.SocketClient.new()
        client.connect_async(
            Gio.UnixSocketAddress.new(self.path), None, self._on_connected, None
        )

    def _on_connected(self, client, result, _data) -> None:
        try:
            self._conn = client.connect_finish(result)
        except GLib.Error:
            self._schedule_reconnect()
            return
        self._backoff = 0.2
        self.on_connection_change(True)
        self._read_next()

    def _read_next(self) -> None:
        if self._conn is None:
            return
        self._conn.get_input_stream().read_bytes_async(
            4096, GLib.PRIORITY_DEFAULT, None, self._on_read, None
        )

    def _on_read(self, stream, result, _data) -> None:
        try:
            chunk = stream.read_bytes_finish(result).get_data()
        except GLib.Error:
            self._drop()
            return
        if not chunk:
            self._drop()
            return
        for kind, obj in self._parser.feed(bytes(chunk)):
            if kind == KIND_EVENT:
                self.on_event(obj)
        self._read_next()

    def _drop(self) -> None:
        self._conn = None
        self._writing = False
        self._out_queue.clear()
        self._parser = FrameParser()
        self.on_connection_change(False)
        self._schedule_reconnect()

    def _schedule_reconnect(self) -> None:
        if self._retry_id:
            return
        delay_ms = int(self._backoff * 1000)
        self._backoff = min(self._backoff * 1.5, 2.0)
        self._retry_id = GLib.timeout_add(delay_ms, self._retry_cb)

    def _retry_cb(self) -> bool:
        self._retry_id = 0
        self._connect()
        return GLib.SOURCE_REMOVE
