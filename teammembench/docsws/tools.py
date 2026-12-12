"""Agent-facing tools for the docs workspace. Every system and arm sees exactly these schemas in S3."""

from __future__ import annotations

from typing import Any

from teammembench.docsws.core import DocsError, Workspace

DOCS_TOOLS: list[dict[str, Any]] = [
    {
        "name": "docs_list",
        "description": "List documents you can open, with their current revision.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "docs_read",
        "description": "Read a document (current revision unless `rev` is given), with its open comment threads.",
        "input_schema": {
            "type": "object",
            "properties": {"doc_id": {"type": "string"}, "rev": {"type": "integer", "minimum": 1}},
            "required": ["doc_id"],
        },
    },
    {
        "name": "docs_history",
        "description": "List a document's revisions (who, when, summary) and its resolved comment threads.",
        "input_schema": {"type": "object", "properties": {"doc_id": {"type": "string"}}, "required": ["doc_id"]},
    },
    {
        "name": "docs_edit",
        "description": (
            "Save a new revision. Give `base_rev` (the revision you read) and either `content` (full new text) or "
            "`old` and `new` (replace text that occurs exactly once). Fails with 409 if the document changed since."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "doc_id": {"type": "string"},
                "base_rev": {"type": "integer", "minimum": 1},
                "content": {"type": "string"},
                "old": {"type": "string"},
                "new": {"type": "string"},
                "summary": {"type": "string"},
            },
            "required": ["doc_id", "base_rev"],
        },
    },
    {
        "name": "docs_comment",
        "description": "Comment on a document. Without `thread_id` opens a thread (optionally on quoted `anchor` text); with it, replies.",
        "input_schema": {
            "type": "object",
            "properties": {
                "doc_id": {"type": "string"},
                "body": {"type": "string"},
                "anchor": {"type": "string"},
                "thread_id": {"type": "string"},
            },
            "required": ["doc_id", "body"],
        },
    },
    {
        "name": "docs_resolve_comment",
        "description": "Resolve a comment thread.",
        "input_schema": {
            "type": "object",
            "properties": {"doc_id": {"type": "string"}, "thread_id": {"type": "string"}},
            "required": ["doc_id", "thread_id"],
        },
    },
]

DOCS_TOOL_NAMES = tuple(t["name"] for t in DOCS_TOOLS)


def dispatch(ws: Workspace, actor: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """Run one tool call as `actor`. Never raises for workspace errors: they come back as `{ok: false, status}`."""
    args = dict(args or {})
    try:
        if tool == "docs_list":
            return {"ok": True, "status": 200, "documents": ws.list_documents(actor)}
        if tool == "docs_read":
            return {"status": 200, **ws.read(actor, str(args["doc_id"]), _opt_int(args.get("rev")))}
        if tool == "docs_history":
            return {"status": 200, **ws.history(actor, str(args["doc_id"]))}
        if tool == "docs_edit":
            return ws.edit(actor, str(args["doc_id"]), int(args["base_rev"]), content=args.get("content"),
                           old=args.get("old"), new=args.get("new"), summary=str(args.get("summary") or ""))
        if tool == "docs_comment":
            return ws.comment(actor, str(args["doc_id"]), str(args["body"]), anchor=str(args.get("anchor") or ""),
                              thread_id=args.get("thread_id") or None)
        if tool == "docs_resolve_comment":
            return ws.resolve(actor, str(args["doc_id"]), str(args["thread_id"]))
    except DocsError as exc:
        return exc.to_dict()
    except (KeyError, TypeError, ValueError) as exc:
        return {"ok": False, "status": 400, "error": "bad_request", "message": f"bad arguments: {exc}"}
    return {"ok": False, "status": 404, "error": "unknown_tool", "message": f"no tool {tool!r}"}


def _opt_int(value: Any) -> int | None:
    return None if value in (None, "") else int(value)
