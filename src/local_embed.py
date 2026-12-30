"""Local Ollama BGE-M3 embedding client."""

import http.client
import json
import math
import re

_MODEL = "bge-m3:latest"
_MAX_TEXTS = 16
_MAX_CHARS = 4096
_DIMS = 1024
_MAX_BYTES = 1024 * 1024
PORT = 11434


class Unavailable(Exception):
    pass


def model_id():
    """Never mix two local revisions that happen to use the same tag."""
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=3)
    try:
        conn.request("GET", "/api/tags")
        response = conn.getresponse()
        data = response.read(_MAX_BYTES + 1)
        if response.status != 200 or len(data) > _MAX_BYTES:
            raise Unavailable
        for item in json.loads(data)["models"]:
            if item["name"] == _MODEL and re.fullmatch("[a-f0-9]{64}", item["digest"]):
                return item["digest"]
        raise Unavailable
    except (OSError, http.client.HTTPException, ValueError, RecursionError, KeyError, TypeError):
        raise Unavailable from None
    finally:
        conn.close()


def embed(
    texts: list[str], *, timeout: float = 60.0
) -> list[list[float]]:
    if not isinstance(texts, list):
        raise Unavailable
    if not texts:
        return []
    conn = None
    try:
        if len(texts) > _MAX_TEXTS or any(
            not isinstance(t, str) or not t or len(t) > _MAX_CHARS for t in texts
        ):
            raise Unavailable
        payload = json.dumps(
            {
                "model": _MODEL,
                "input": texts,
                "truncate": False,
                "keep_alive": "2m",
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
        conn.request(
            "POST",
            "/api/embed",
            payload,
            {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Connection": "close",
            },
        )
        resp = conn.getresponse()
        if resp.status != 200:
            raise Unavailable
        raw = resp.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise Unavailable
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise Unavailable
        if "model" in data and data["model"] not in ("bge-m3", _MODEL):
            raise Unavailable
        embeddings = data.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(texts):
            raise Unavailable
        out = []
        for vector in embeddings:
            if not isinstance(vector, list) or len(vector) != _DIMS or any(
                isinstance(v, bool)
                or not isinstance(v, (int, float))
                or not math.isfinite(v)
                for v in vector
            ):
                raise Unavailable
            values = [float(v) for v in vector]
            norm = math.hypot(*values)
            if norm == 0.0 or not math.isfinite(norm):
                raise Unavailable
            out.append([v / norm for v in values])
        return out
    except (OSError, http.client.HTTPException, ValueError, OverflowError, RecursionError):
        raise Unavailable from None
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
