import re

_THREAD_RE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_TOP_KEYS = {"name", "arguments", "_meta"}
_FORBIDDEN = {"wait_for_memory", "pull_if_ready"}

_TOOLS = [
    {
        "name": "wait_for_memory",
        "description": "取回迟到的记忆证据，允许时也可发起一次补查。无需参数，每轮最多一次，最多等 20 秒。没有新增不代表事情从未发生。",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "pull_if_ready",
        "description": "钩子专用工具，禁止模型手工调用。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "minLength": 1},
                "tool_name": {"type": "string", "minLength": 1},
            },
            "required": ["session_id", "tool_name"],
            "additionalProperties": False,
        },
    },
]


def caller(params: dict) -> tuple[str, str] | None:
    if not isinstance(params, dict) or not set(params) <= _TOP_KEYS:
        return None
    name = params.get("name")
    if name not in ("wait_for_memory", "pull_if_ready"):
        return None
    meta = params.get("_meta")
    if not isinstance(meta, dict):
        return None
    tid = meta.get("threadId")
    if not isinstance(tid, str) or _THREAD_RE.fullmatch(tid) is None:
        return None
    if "sessionId" in meta and meta["sessionId"] != tid:
        return None
    args = params.get("arguments")
    if not isinstance(args, dict):
        return None
    if name == "wait_for_memory":
        return (tid, "wait") if args == {} else None
    # pull_if_ready：仅允许 session_id 与 tool_name
    if set(args) != {"session_id", "tool_name"}:
        return None
    sid = args.get("session_id")
    tool = args.get("tool_name")
    if not isinstance(sid, str) or not sid:
        return None
    if not isinstance(tool, str) or not tool or sid != tid:
        return None
    if not tool.strip() or tool.strip() != tool or tool.rsplit("__", 1)[-1] in _FORBIDDEN:
        return None
    return tid, "tool"


def _ok(mid, result):
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _err(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def _empty():
    return {"content": [{"type": "text", "text": ""}]}


def handle(msg: dict, dispatch) -> dict | None:
    if not isinstance(msg, dict) or "id" not in msg:
        return None  # 不处理 batch，通知无回复
    mid = msg.get("id")
    method = msg.get("method")
    if msg.get("jsonrpc") != "2.0" or not isinstance(method, str):
        return _err(mid, -32600, "Invalid Request")
    if method == "initialize":
        params = msg.get("params")
        pv = params.get("protocolVersion") if isinstance(params, dict) else None
        if not isinstance(pv, str) or not pv:
            pv = "2025-06-18"
        return _ok(mid, {
            "protocolVersion": pv,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "rin2", "version": "0.2"},
        })
    if method == "ping":
        return _ok(mid, {})
    if method == "resources/list":
        return _ok(mid, {"resources": []})
    if method == "tools/list":
        return _ok(mid, {"tools": _TOOLS})
    if method == "tools/call":
        params = msg.get("params")
        checked = caller(params) if isinstance(params, dict) else None
        if checked is None:
            return _ok(mid, _empty())
        tid, entry = checked
        try:
            out = dispatch(tid, entry)
        except Exception:
            out = "记忆服务不可用，未能核实历史依据，不能据此判定完成。" if entry == "wait" else ""
        text = out if isinstance(out, str) else ""
        return _ok(mid, {"content": [{"type": "text", "text": text}]})
    return _err(mid, -32601, "Method not found")
