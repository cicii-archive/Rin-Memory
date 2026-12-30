"""Bounded loopback messages and Windows single-owner leases."""
import errno
import json
import math
import socket
import struct
import time
from contextlib import contextmanager
from pathlib import Path

_MAX_FRAME = 2 * 1024 * 1024
_ERR = "invalid wire frame"
_LOCK_ERRNOS = {errno.EACCES, errno.EDEADLK, errno.EAGAIN, errno.EBUSY}
_LOCK_WINERRORS = {32, 33}


def _lock_contended(exc: OSError) -> bool:
    return getattr(exc, "winerror", None) in _LOCK_WINERRORS or exc.errno in _LOCK_ERRNOS


@contextmanager
def lease(path: Path, timeout: float):
    import msvcrt

    handle = open(path, "a+b")
    locked = False
    try:
        deadline = time.monotonic() + timeout
        while True:
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
                break
            except OSError as exc:
                if not _lock_contended(exc):
                    raise
                now = time.monotonic()
                if now >= deadline:
                    raise TimeoutError("lock timeout") from None
                time.sleep(min(0.015, deadline - now))
        yield
    finally:
        try:
            if locked:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            handle.close()


def _no_duplicates(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError(_ERR)
    return obj


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(_ERR)
    return number


def _recv_exact(conn: socket.socket, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        part = conn.recv(size - len(data))
        if not part:
            raise ValueError(_ERR)
        data.extend(part)
    return bytes(data)


def send(conn: socket.socket, obj: dict) -> None:
    if not isinstance(obj, dict):
        raise ValueError(_ERR)
    try:
        payload = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise ValueError(_ERR) from None
    if not payload or len(payload) > _MAX_FRAME:
        raise ValueError(_ERR)
    conn.sendall(struct.pack("!I", len(payload)) + payload)


def receive(conn: socket.socket) -> dict:
    header = _recv_exact(conn, 4)
    (length,) = struct.unpack("!I", header)
    if length == 0 or length > _MAX_FRAME:
        raise ValueError(_ERR)
    payload = _recv_exact(conn, length)
    try:
        obj = json.loads(payload.decode("utf-8"), object_pairs_hook=_no_duplicates,
                         parse_constant=_finite_float, parse_float=_finite_float)
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError(_ERR) from None
    if not isinstance(obj, dict):
        raise ValueError(_ERR)
    return obj
