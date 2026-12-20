"""The "run_check" agent tool: verify a fix by running a named check.

Guarded by design: the agent chooses only a NAME ("tests", "lint", ...). The
actual command line is defined by the operator in RUN_CHECK_COMMANDS
(settings) and is never taken from the model, so a prompt cannot smuggle an
arbitrary command into a shell. Each check runs in a folder under
CODEBASE_ROOT with a timeout, and returns its exit code and (truncated)
output so the agent can see whether the fix actually worked.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from pathlib import Path

from app.core.config import get_settings

# An operator-defined name must look like a plain identifier.
NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")


class RunCheckError(ValueError):
    """A refusal with a reason the agent can act on."""


def _definitions() -> dict[str, dict]:
    raw = (get_settings().run_check_commands or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict] = {}
    for name, spec in data.items():
        if not NAME_PATTERN.match(str(name)):
            continue
        if isinstance(spec, str):
            spec = {"command": spec}
        if not isinstance(spec, dict):
            continue
        command = spec.get("command")
        if isinstance(command, str):
            command = command.strip()
        elif isinstance(command, list) and command and all(isinstance(c, str) for c in command):
            command = [c for c in command]
        else:
            continue
        if not command:
            continue
        out[str(name)] = {"command": command, "cwd": str(spec.get("cwd") or "")}
    return out


def available_checks() -> list[str]:
    return sorted(_definitions())


def _root() -> Path:
    root = (get_settings().codebase_root or "").strip()
    if not root:
        raise RunCheckError("CODEBASE_ROOT is not set, so checks have no folder to run in.")
    path = Path(root).expanduser().resolve()
    if not path.is_dir():
        raise RunCheckError(f"CODEBASE_ROOT is not a folder: {root}")
    return path


def _workdir(root: Path, cwd: str) -> Path:
    if not cwd:
        return root
    candidate = Path(cwd.replace("\\", "/"))
    if candidate.is_absolute() or re.match(r"^[a-zA-Z]:", cwd):
        raise RunCheckError("The check's 'cwd' must be relative to CODEBASE_ROOT.")
    target = (root / candidate).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise RunCheckError("The check's 'cwd' leaves the project folder.") from None
    if not target.is_dir():
        raise RunCheckError(f"The check's 'cwd' folder does not exist: {cwd}")
    return target


def _truncate(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    head = limit // 2
    return text[:head] + "\n... [output truncated] ...\n" + text[-(limit - head):], True


async def _run_process(command, cwd: Path, timeout: float) -> tuple[int, str, bool]:
    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    if isinstance(command, list):
        proc = await asyncio.create_subprocess_exec(
            *command, cwd=str(cwd), env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
    else:
        proc = await asyncio.create_subprocess_shell(
            command, cwd=str(cwd), env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return proc.returncode or 0, (out or b"").decode("utf-8", "replace"), False
    except asyncio.TimeoutError:
        proc.kill()
        out, _ = await proc.communicate()
        return -1, (out or b"").decode("utf-8", "replace"), True


async def run_check(args: dict) -> dict:
    name = str(args.get("name") or "").strip()
    definitions = _definitions()
    if not definitions:
        raise RunCheckError(
            "No checks are configured. RUN_CHECK_COMMANDS must define them on the server."
        )
    if not name:
        raise RunCheckError(f"Pick a check by name. Available: {', '.join(sorted(definitions))}.")
    spec = definitions.get(name)
    if spec is None:
        raise RunCheckError(
            f"Unknown check {name!r}. Available: {', '.join(sorted(definitions))}."
        )
    root = _root()
    cwd = _workdir(root, spec["cwd"])
    settings = get_settings()
    exit_code, output, timed_out = await _run_process(
        spec["command"], cwd, max(1.0, float(settings.run_check_timeout_seconds))
    )
    output, truncated = _truncate(output, max(500, int(settings.run_check_max_output_chars)))
    result = {
        "check": name,
        "command": spec["command"],
        "cwd": str(cwd.relative_to(root)) or ".",
        "exit_code": exit_code,
        "passed": exit_code == 0 and not timed_out,
        "timed_out": timed_out,
        "output": output or "(no output)",
        "truncated": truncated,
    }
    if timed_out:
        result["error"] = f"The check was stopped after {settings.run_check_timeout_seconds:g}s."
    return result


SCHEMA = {
    "type": "function",
    "function": {
        "name": "run_check",
        "description": (
            "Verify your change by running a pre-configured project check (tests, "
            "lint, build). You can only pick a check by name; you cannot write a "
            "command. Returns the exit code and output, so read it before claiming "
            "the fix works."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Name of the check to run (see the checks listed by the server).",
                },
            },
            "required": ["name"],
        },
    },
}


async def run_check_tool(ctx, args: dict) -> dict:
    """Tool entry point: runs a named check and records it in the run activity."""
    result = await run_check(args)
    await _record(ctx, f"run_check.{result['check']} exit={result['exit_code']}")
    return result


async def _record(ctx, action: str) -> None:
    try:
        from app.services.workspace_service import record_activity

        await record_activity(ctx.db, ctx.workspace_id, ctx.actor_id, action, "agent", str(ctx.agent_id or ""))
    except Exception:
        pass  # activity logging must never break the tool call
