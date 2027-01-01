"""zde-ipc-v1 wire codec (counterpart of compositor/src/ipc.rs)."""

from __future__ import annotations

import json
import socket
import struct
from typing import Any

VERSION = 1
KIND_COMMAND = 1
KIND_EVENT = 2
MAX_PAYLOAD = 65536
HEADER = struct.Struct("<IBBH")  # len:u32LE, version:u8, kind:u8, reserved:u16


def encode(kind: int, obj: dict[str, Any]) -> bytes:
    body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_PAYLOAD:
        raise ValueError("IPC payload exceeds 64 KiB")
    return HEADER.pack(len(body), VERSION, kind, 0) + body


class FrameParser:
    """Incremental frame parser for an unbounded-length stream."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[tuple[int, dict[str, Any]]]:
        self._buf.extend(data)
        out: list[tuple[int, dict[str, Any]]] = []
        while len(self._buf) >= HEADER.size:
            length, version, kind, _ = HEADER.unpack_from(self._buf)
            if version != VERSION or length > MAX_PAYLOAD:
                self._buf.clear()
                break
            total = HEADER.size + length
            if len(self._buf) < total:
                break
            payload = bytes(self._buf[HEADER.size : total])
            del self._buf[:total]
            try:
                obj = json.loads(payload.decode("utf-8"))
                if isinstance(obj, dict):
                    out.append((kind, obj))
            except (ValueError, UnicodeDecodeError):
                continue
        if len(self._buf) > HEADER.size + MAX_PAYLOAD:
            self._buf.clear()
        return out


def bootstrap_ready(sock_path, timeout: float = 1.5) -> dict[str, Any]:
    """Short synchronous connection that reads `ready` before Gtk.init() to learn the Wayland socket name."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(str(sock_path))
            parser = FrameParser()
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                for kind, obj in parser.feed(chunk):
                    if kind == KIND_EVENT and obj.get("event") == "ready":
                        return obj
    except (OSError, socket.timeout):
        pass
    return {}
