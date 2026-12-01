"""MCP server (stdio) for the lead database. Read-only, and it needs no third-party packages.

Why hand-written and not the official SDK: the official `mcp` package needs compiled code that some locked-down
Windows machines block, and its API changed between v1 and v2. A tools-only MCP server is a handful of JSON-RPC
messages, so this stays small. It was checked against the real Claude Code client (see README). The weekly job
never imports this file.

Protocol, in short (newline-delimited JSON on stdin/stdout; logs go to stderr only):
  initialize -> server info + capabilities     notifications/initialized -> no reply
  tools/list -> the tools                      tools/call -> run one tool
  ping -> {}                                   anything else -> "method not found"
"""
import json
import os
import re
import sys

from . import queries

SERVER_INFO = {"name": "neelankarai-leads", "version": "0.1.0"}
DEFAULT_PROTOCOL = "2025-06-18"
INSTRUCTIONS = ("Read-only access to a local-business lead database for Neelankarai, Chennai. A 'lead' is a business "
                "with a phone number and no working website, not a chain. 'No website found' means our checker "
                "found none; it is not proof. Phone numbers are personal data: leave include_phone off unless the "
                "user needs a number.")

TOOLS = [
    {"name": "lead_stats",
     "description": "Counts: how many leads, split by website status, businesses, chains excluded, data freshness, "
                    "and the last report.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "search_leads",
     "description": "Find leads, best score first. Use text for words in the name/address/type, category for a "
                    "business type (e.g. 'dental', 'restaurant', 'salon'), website for broken/none/possible.",
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string", "description": "words that must all appear in the name, address or type"},
         "category": {"type": "string", "description": "business type, e.g. dental, restaurant, salon, clothing"},
         "website": {"type": "string", "enum": ["", "broken", "none", "possible"],
                     "description": "broken = listed website not working; none = no website found (unverified); "
                                    "possible = a website may exist, check it"},
         "min_score": {"type": "number", "description": "only leads scoring at least this (0-100)"},
         "limit": {"type": "integer", "description": "how many to return (1-50, default 10)"},
         "include_phone": {"type": "boolean", "description": "include phone numbers (personal data; default false)"}},
         "additionalProperties": False}},
    {"name": "lead_details",
     "description": "Everything known about one business, by entity_id or part of its name: score and reasons, "
                    "source records, website checks, and why it is not a lead if it is not.",
     "inputSchema": {"type": "object", "properties": {
         "business": {"type": "string", "description": "entity_id (a number) or part of the business name"},
         "include_phone": {"type": "boolean", "description": "include phone numbers (default false)"}},
         "required": ["business"], "additionalProperties": False}},
]


def run_tool(store, name, args):
    if name == "lead_stats":
        return queries.stats(store)
    if name == "search_leads":
        return queries.search_leads(store, **args)
    if name == "lead_details":
        return queries.lead_details(store, **args)
    raise KeyError(name)


def _result(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle(msg, store):
    """One JSON-RPC message in, one response out (None for notifications)."""
    if not isinstance(msg, dict) or "method" not in msg:
        return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request")
    method, msg_id, params = msg["method"], msg.get("id"), msg.get("params") or {}
    if "id" not in msg:                                   # a notification: never answered
        return None
    if method == "initialize":
        asked = str(params.get("protocolVersion", ""))
        version = asked if re.fullmatch(r"\d{4}-\d{2}-\d{2}", asked) and asked >= "2024-11-05" else DEFAULT_PROTOCOL
        return _result(msg_id, {"protocolVersion": version, "capabilities": {"tools": {}},
                                "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS})
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in {t["name"] for t in TOOLS}:
            return _error(msg_id, -32602, f"unknown tool: {name}")
        try:
            out = run_tool(store, name, args)
            return _result(msg_id, {"content": [{"type": "text", "text": json.dumps(out, indent=2, ensure_ascii=False,
                                                                                    default=str)}],
                                    "isError": False})
        except Exception as e:                           # a tool problem is reported to the model, not a crash
            return _result(msg_id, {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}],
                                    "isError": True})
    return _error(msg_id, -32601, f"method not found: {method}")


def serve(store, stdin=None, stdout=None):
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            resp = _error(None, -32700, "parse error")
        else:
            resp = handle(msg, store)
        if resp is not None:
            stdout.write(json.dumps(resp) + "\n")        # ASCII-escaped: safe on any console
            stdout.flush()


def main(db_path=None):
    for stream in (sys.stdin, sys.stdout):               # Windows consoles default to cp1252, not UTF-8
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    path = db_path or os.environ.get("LEADS_DB") or str(queries.ROOT / "data" / "leads.db")
    print(f"neelankarai-leads MCP server (read-only) using {path}", file=sys.stderr)
    serve(queries.LeadStore(path))
