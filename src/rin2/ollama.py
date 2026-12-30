import http.client
import json
import math

_MAX_BODY = 2 * 1024 * 1024
_MODEL = "bge-m3:latest"
_RESPONSE_MODELS = ("bge-m3", "bge-m3:latest")
_DIM = 1024
_HEX = frozenset("0123456789abcdef")
_ERROR_MESSAGE = "Ollama unavailable"


class Unavailable(RuntimeError):
    pass


def _reject_constant(_value):
    raise ValueError


def _check_port(port):
    if isinstance(port, bool) or not isinstance(port, int):
        raise Unavailable(_ERROR_MESSAGE) from None
    if port < 1 or port > 65535:
        raise Unavailable(_ERROR_MESSAGE) from None
    return port


def _check_keep_alive(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < -1:
        raise Unavailable(_ERROR_MESSAGE) from None
    return value


def _check_timeout(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise Unavailable(_ERROR_MESSAGE) from None
    try:
        timeout = float(value)
    except (OverflowError, ValueError):
        timeout = 0.0
    if not math.isfinite(timeout) or timeout <= 0.0:
        raise Unavailable(_ERROR_MESSAGE) from None
    return timeout


def _valid_digest(value):
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in _HEX for ch in value)
    )


def _read_limited(response):
    expected = None
    if not getattr(response, "chunked", False):
        content_length = response.getheader("Content-Length")
        if content_length is not None:
            try:
                expected = int(content_length.strip())
            except (AttributeError, TypeError, ValueError):
                raise Unavailable(_ERROR_MESSAGE) from None
            if expected < 0 or expected > _MAX_BODY:
                raise Unavailable(_ERROR_MESSAGE) from None

    chunks = []
    total = 0
    while total <= _MAX_BODY:
        remaining = _MAX_BODY - total
        chunk = response.read(min(65536, remaining + 1))
        if not chunk:
            break
        total += len(chunk)
        if total > _MAX_BODY:
            raise Unavailable(_ERROR_MESSAGE) from None
        chunks.append(chunk)

    if expected is not None and total != expected:
        raise Unavailable(_ERROR_MESSAGE) from None
    return b"".join(chunks)


def _extract_digest(data):
    if not isinstance(data, dict):
        raise Unavailable(_ERROR_MESSAGE) from None
    models = data.get("models")
    if not isinstance(models, list):
        raise Unavailable(_ERROR_MESSAGE) from None

    found = None
    for item in models:
        if not isinstance(item, dict):
            raise Unavailable(_ERROR_MESSAGE) from None
        if item.get("name") != _MODEL:
            continue
        digest = item.get("digest")
        if not _valid_digest(digest):
            raise Unavailable(_ERROR_MESSAGE) from None
        if found is not None and found != digest:
            raise Unavailable(_ERROR_MESSAGE) from None
        found = digest

    if found is None:
        raise Unavailable(_ERROR_MESSAGE) from None
    return found


def _normalize(vector):
    if any(isinstance(v, bool) or not isinstance(v, (float, int)) for v in vector):
        raise Unavailable(_ERROR_MESSAGE)
    norm = math.hypot(*vector)
    if not math.isfinite(norm) or norm == 0:
        raise Unavailable(_ERROR_MESSAGE)
    return [v / norm for v in vector]


def _extract_embeddings(data, expected_count):
    if not isinstance(data, dict):
        raise Unavailable(_ERROR_MESSAGE) from None

    if "model" in data:
        model = data["model"]
        if not isinstance(model, str) or model not in _RESPONSE_MODELS:
            raise Unavailable(_ERROR_MESSAGE) from None

    embeddings = data.get("embeddings")
    if not isinstance(embeddings, list) or len(embeddings) != expected_count:
        raise Unavailable(_ERROR_MESSAGE) from None

    result = []
    for vector in embeddings:
        if not isinstance(vector, list) or len(vector) != _DIM:
            raise Unavailable(_ERROR_MESSAGE) from None

        result.append(_normalize(vector))

    return result


class Ollama:
    __slots__ = ("_port", "_keep_alive")

    def __init__(self, port: int, keep_alive: int = -1):
        checked_port = _check_port(port)
        checked_keep_alive = _check_keep_alive(keep_alive)
        self._port = checked_port
        self._keep_alive = checked_keep_alive

    def _request_json(self, method, path, payload, timeout):
        connection = None
        response = None
        try:
            body = None
            headers = {}
            if payload is not None:
                body = json.dumps(
                    payload,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode("utf-8")
                headers["Content-Type"] = "application/json"

            connection = http.client.HTTPConnection(
                "127.0.0.1", self._port, timeout=timeout
            )
            if body is None:
                connection.request(method, path)
            else:
                connection.request(method, path, body=body, headers=headers)

            response = connection.getresponse()
            if response.status != 200:
                raise Unavailable(_ERROR_MESSAGE)

            raw = _read_limited(response)
            text = raw.decode("utf-8")
            return json.loads(text, parse_constant=_reject_constant)
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass

    def identity(self, timeout: float = 2.0) -> str:
        try:
            timeout = _check_timeout(timeout)
            data = self._request_json("GET", "/api/tags", None, timeout)
            return _extract_digest(data)
        except (OSError, http.client.HTTPException, ValueError, TypeError, OverflowError, RecursionError):
            raise Unavailable(_ERROR_MESSAGE) from None

    def embed(
        self, texts: list[str], timeout: float = 30.0
    ) -> list[list[float]]:
        try:
            timeout = _check_timeout(timeout)
            if not isinstance(texts, list):
                raise Unavailable(_ERROR_MESSAGE)
            if len(texts) == 0:
                return []
            if len(texts) > 16:
                raise Unavailable(_ERROR_MESSAGE)
            for text in texts:
                if not isinstance(text, str) or not (1 <= len(text) <= 4096):
                    raise Unavailable(_ERROR_MESSAGE)

            payload = {
                "model": _MODEL,
                "input": texts,
                "truncate": False,
                "keep_alive": self._keep_alive,
            }
            data = self._request_json("POST", "/api/embed", payload, timeout)
            return _extract_embeddings(data, len(texts))
        except (OSError, http.client.HTTPException, ValueError, TypeError, OverflowError, RecursionError):
            raise Unavailable(_ERROR_MESSAGE) from None

    def unload(self, timeout: float = 4.0) -> None:
        try:
            timeout = _check_timeout(timeout)
            payload = {
                "model": _MODEL,
                "input": [],
                "keep_alive": 0,
            }
            data = self._request_json("POST", "/api/embed", payload, timeout)
            if not isinstance(data, dict):
                raise Unavailable(_ERROR_MESSAGE)
            return None
        except (OSError, http.client.HTTPException, ValueError, TypeError, OverflowError, RecursionError):
            raise Unavailable(_ERROR_MESSAGE) from None
