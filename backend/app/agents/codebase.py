"""The "codebase" agent tool: read and fix code in the configured project.

An agent tagged with @<slug> in a channel can open real files of the project
this deployment serves, search them, and apply an exact-match edit. The root
comes from CODEBASE_ROOT (settings), never from the model, and every path is
resolved and confined to it: absolute paths, '..' escapes and symlinks that
leave the root are refused.

The edit model is the same one a careful developer uses: an old string that
must match EXACTLY (or not at all), replaced by a new one. A failed match
returns the closest lines found, so the agent can correct itself instead of
guessing. Nothing here runs commands, installs packages or commits.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from app.core.config import get_settings

# Text files only: binaries are refused by extension before anything is read.
BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".pdf",
    ".zip", ".gz", ".tar", ".7z", ".rar", ".whl", ".exe", ".dll", ".so",
    ".dylib", ".pyc", ".db", ".sqlite", ".sqlite3", ".woff", ".woff2",
    ".ttf", ".eot", ".mp3", ".mp4", ".mov", ".wav", ".xlsx", ".docx", ".pptx",
}
# One read can return this much of a single line before it is cut.
MAX_LINE_CHARS = 500


class CodebaseError(ValueError):
    """A refusal with a reason the agent can act on."""


def _root() -> Path:
    root = (get_settings().codebase_root or "").strip()
    if not root:
        raise CodebaseError(
            "The codebase tool is not configured: set CODEBASE_ROOT to the project folder."
        )
    path = Path(root).expanduser().resolve()
    if not path.is_dir():
        raise CodebaseError(f"CODEBASE_ROOT is not a folder: {root}")
    return path


def _ignored_dirs() -> set[str]:
    raw = get_settings().codebase_ignore_dirs or ""
    return {part.strip() for part in raw.split(",") if part.strip()}


def _resolve(root: Path, relative: str) -> Path:
    """Resolve a project-relative path and prove it stays inside the root."""
    if not relative or not relative.strip():
        raise CodebaseError("A 'path' is required, relative to the project root.")
    candidate = Path(relative.strip().replace("\\", "/"))
    if candidate.is_absolute() or re.match(r"^[a-zA-Z]:", relative.strip()):
        raise CodebaseError("Use a path relative to the project root, not an absolute path.")
    target = (root / candidate).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise CodebaseError("That path leaves the project folder, which is not allowed.") from None
    return target


def _is_binary(path: Path) -> bool:
    return path.suffix.lower() in BINARY_EXTENSIONS


def _rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _walk(root: Path):
    """Every text file under the root, skipping ignored folders."""
    ignored = _ignored_dirs()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in ignored and not d.startswith(".git"))
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if _is_binary(path):
                continue
            yield path


def _read_text(path: Path) -> str:
    if _is_binary(path):
        raise CodebaseError(f"{path.name} is a binary file and cannot be read as text.")
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise CodebaseError(f"Could not read {path.name}: {exc}") from exc


def _number_lines(text: str, start: int = 1) -> str:
    lines = text.splitlines()
    width = len(str(start + len(lines) - 1))
    return "\n".join(f"{start + i:>{width}}\t{line[:MAX_LINE_CHARS]}" for i, line in enumerate(lines))


def _not_found_hint(text: str, needle: str) -> str:
    """Closest lines to the first line of the needle, for a failed exact match."""
    first = next((line.strip() for line in needle.splitlines() if line.strip()), "")
    if not first:
        return ""
    words = [w for w in re.split(r"\W+", first) if len(w) > 2][:6]
    scored: list[tuple[int, int, str]] = []
    for index, line in enumerate(text.splitlines(), 1):
        score = sum(1 for word in words if word in line)
        if score:
            scored.append((-score, index, line))
    scored.sort()
    if not scored:
        return "No similar lines were found."
    lines = [f"{index}\t{line[:MAX_LINE_CHARS]}" for _, index, line in scored[:5]]
    return "Closest lines found:\n" + "\n".join(lines)


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

def _list(root: Path, args: dict) -> dict:
    base = _resolve(root, args.get("path") or ".")
    if not base.exists():
        raise CodebaseError(f"No such file or folder: {args.get('path')}")
    if base.is_file():
        return {"path": _rel(root, base), "entries": [{"path": _rel(root, base), "type": "file"}]}
    ignored = _ignored_dirs()
    entries = []
    for entry in sorted(base.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
        if entry.is_dir() and (entry.name in ignored or entry.name == ".git"):
            continue
        entries.append({"path": _rel(root, entry), "type": "dir" if entry.is_dir() else "file"})
    return {"path": _rel(root, base), "entries": entries[:500]}


def _read(root: Path, args: dict) -> dict:
    target = _resolve(root, args.get("path") or "")
    if not target.is_file():
        raise CodebaseError(f"Not a file: {args.get('path')}")
    text = _read_text(target)
    limit = max(1000, get_settings().codebase_max_read_chars)
    offset = args.get("offset")
    start = max(1, int(offset)) if isinstance(offset, (int, str)) and str(offset).isdigit() else None
    body = text
    first_line = 1
    if start:
        lines = text.splitlines(keepends=True)
        first_line = start
        body = "".join(lines[start - 1:])
    truncated = len(body) > limit
    if truncated:
        body = body[:limit]
    return {
        "path": _rel(root, target),
        "line_count": len(text.splitlines()),
        "content": _number_lines(body, first_line),
        "truncated": truncated,
        **({"hint": "Read again with an 'offset' line number for the rest."} if truncated else {}),
    }


def _search(root: Path, args: dict) -> dict:
    pattern = (args.get("pattern") or "").strip()
    if not pattern:
        raise CodebaseError("A 'pattern' (regular expression) is required.")
    try:
        regex = re.compile(pattern, re.IGNORECASE if args.get("ignore_case", True) else 0)
    except re.error as exc:
        raise CodebaseError(f"That pattern is not a valid regular expression: {exc}") from exc
    base = _resolve(root, args.get("path") or ".")
    glob = (args.get("glob") or "").strip()
    limit = max(1, get_settings().codebase_max_search_results)
    matches: list[dict] = []
    files = [base] if base.is_file() else list(_walk(base))
    for path in files:
        if glob and not path.match(glob):
            continue
        try:
            text = _read_text(path)
        except CodebaseError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if regex.search(line):
                matches.append({"path": _rel(root, path), "line": number, "text": line[:MAX_LINE_CHARS]})
                if len(matches) >= limit:
                    return {"pattern": pattern, "matches": matches, "truncated": True}
    return {"pattern": pattern, "matches": matches, "truncated": False}


def _write(root: Path, args: dict) -> dict:
    target = _resolve(root, args.get("path") or "")
    old = args.get("old")
    new = args.get("new")
    if not isinstance(old, str) or not old:
        raise CodebaseError("'old' must be the exact existing text to replace.")
    if not isinstance(new, str):
        raise CodebaseError("'new' must be the replacement text (use \"\" to delete).")
    if not target.is_file():
        raise CodebaseError(f"Not a file: {args.get('path')} (create files with 'create').")
    text = _read_text(target)
    count = text.count(old)
    if count == 0:
        hint = _not_found_hint(text, old)
        raise CodebaseError(
            "The 'old' text was not found exactly. Read the file first and copy the exact text."
            + (f"\n{hint}" if hint else "")
        )
    if count > 1 and not args.get("replace_all"):
        raise CodebaseError(
            f"The 'old' text appears {count} times. Add surrounding lines to make it unique, "
            "or pass replace_all=true."
        )
    updated = text.replace(old, new) if args.get("replace_all") else text.replace(old, new, 1)
    target.write_text(updated, encoding="utf-8", newline="")
    return {
        "path": _rel(root, target),
        "replacements": count if args.get("replace_all") else 1,
        "bytes_written": len(updated.encode("utf-8")),
    }


def _create(root: Path, args: dict) -> dict:
    target = _resolve(root, args.get("path") or "")
    content = args.get("content")
    if not isinstance(content, str):
        raise CodebaseError("'content' must be the full file text.")
    if target.exists() and not args.get("overwrite"):
        raise CodebaseError(f"{args.get('path')} already exists. Use 'write' to edit it, or overwrite=true.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="")
    return {"path": _rel(root, target), "created": True, "bytes_written": len(content.encode("utf-8"))}


_ACTIONS = {"list": _list, "read": _read, "search": _search, "write": _write, "create": _create}


def run_action(args: dict) -> dict:
    action = (args.get("action") or "").strip().lower()
    handler = _ACTIONS.get(action)
    if handler is None:
        raise CodebaseError(f"Unknown action {action!r}. Use one of: {', '.join(_ACTIONS)}.")
    return handler(_root(), args)


SCHEMA = {
    "type": "function",
    "function": {
        "name": "codebase",
        "description": (
            "Work on the source code of this project. Use it to find and fix bugs: "
            "search for an error message or a selector, read the file, then write an "
            "exact-match fix. Paths are relative to the project root. It cannot run "
            "commands or commit."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "read", "search", "write", "create"],
                    "description": "list: folder contents. read: numbered file text. search: regex over files. write: exact-match edit. create: new file.",
                },
                "path": {
                    "type": "string",
                    "description": "Project-relative file or folder, e.g. 'app.js' or 'backend/app/agents'. For list, defaults to the root.",
                },
                "pattern": {
                    "type": "string",
                    "description": "search: a regular expression to look for in file contents.",
                },
                "glob": {
                    "type": "string",
                    "description": "search: only files matching this glob, e.g. '*.py' or '*.js'.",
                },
                "ignore_case": {
                    "type": "boolean",
                    "description": "search: case-insensitive (default true).",
                },
                "offset": {
                    "type": "integer",
                    "description": "read: first line to return (1-based), for long files.",
                },
                "old": {
                    "type": "string",
                    "description": "write: the exact existing text to replace, copied from a read.",
                },
                "new": {
                    "type": "string",
                    "description": "write: the replacement text (empty string deletes).",
                },
                "replace_all": {
                    "type": "boolean",
                    "description": "write: replace every occurrence (default: only when unique).",
                },
                "content": {
                    "type": "string",
                    "description": "create: the full text of the new file.",
                },
                "overwrite": {
                    "type": "boolean",
                    "description": "create: replace the file if it already exists.",
                },
            },
            "required": ["action"],
        },
    },
}


async def codebase_tool(ctx, args: dict) -> dict:
    """Tool entry point: runs the action and records it in the run activity."""
    result = run_action(args)
    action = (args.get("action") or "").strip().lower()
    path = result.get("path") if isinstance(result, dict) else None
    await _record(ctx, f"codebase.{action}" + (f" {path}" if path else ""))
    return result


async def _record(ctx, action: str) -> None:
    try:
        from app.services.workspace_service import record_activity

        await record_activity(ctx.db, ctx.workspace_id, ctx.actor_id, action, "agent", str(ctx.agent_id or ""))
    except Exception:
        pass  # activity logging must never break the tool call
