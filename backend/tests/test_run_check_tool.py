"""run_check tool: only operator-defined checks run, never model-written ones.

Each test defines RUN_CHECK_COMMANDS on the cached settings (as an operator
would in .env) and points CODEBASE_ROOT at a temp folder, then runs the real
tool. Guards tested: unknown names are refused, the agent cannot inject a
command, timeouts kill the process, and long output is truncated.
"""
import json

import pytest

from app.agents import run_check
from app.core.config import get_settings


@pytest.fixture()
def root(tmp_path, monkeypatch):
    project = tmp_path / "project"
    (project / "sub").mkdir(parents=True)
    monkeypatch.setattr(get_settings(), "codebase_root", str(project), raising=False)
    return project


def configure(monkeypatch, checks: dict, **overrides):
    settings = get_settings()
    monkeypatch.setattr(settings, "run_check_commands", json.dumps(checks), raising=False)
    for key, value in overrides.items():
        monkeypatch.setattr(settings, key, value, raising=False)


PY = __import__("sys").executable


def test_no_checks_configured_is_reported(monkeypatch):
    configure(monkeypatch, {})
    with pytest.raises(run_check.RunCheckError, match="No checks are configured"):
        __import__("asyncio").run(run_check.run_check({"name": "tests"}))


def test_passing_check(monkeypatch, root):
    configure(monkeypatch, {"say": {"command": [PY, "-c", "print('hello')"]}})
    result = __import__("asyncio").run(run_check.run_check({"name": "say"}))
    assert result["passed"] is True
    assert result["exit_code"] == 0
    assert "hello" in result["output"]


def test_failing_check_reports_exit_code_and_output(monkeypatch, root):
    configure(monkeypatch, {"boom": {"command": [PY, "-c", "import sys; print('bad thing'); sys.exit(3)"]}})
    result = __import__("asyncio").run(run_check.run_check({"name": "boom"}))
    assert result["passed"] is False
    assert result["exit_code"] == 3
    assert "bad thing" in result["output"]


def test_unknown_check_lists_available(monkeypatch, root):
    configure(monkeypatch, {"tests": {"command": [PY, "-c", "pass"]}})
    with pytest.raises(run_check.RunCheckError, match="Available: tests"):
        __import__("asyncio").run(run_check.run_check({"name": "rm -rf"}))


def test_agent_cannot_inject_a_command(monkeypatch, root):
    """Extra arguments are ignored: only the configured command line runs."""
    marker = root / "injected.txt"
    configure(monkeypatch, {"safe": {"command": [PY, "-c", "print('ran')"]}})
    result = __import__("asyncio").run(
        run_check.run_check({"name": "safe", "command": f"touch {marker}"})
    )
    assert result["passed"] is True
    assert not marker.exists()
    assert result["command"] == [PY, "-c", "print('ran')"]


def test_timeout_kills_the_process(monkeypatch, root):
    configure(
        monkeypatch,
        {"slow": {"command": [PY, "-c", "import time; time.sleep(30)"]}},
        run_check_timeout_seconds=0.5,
    )
    result = __import__("asyncio").run(run_check.run_check({"name": "slow"}))
    assert result["timed_out"] is True
    assert result["passed"] is False
    assert "stopped after" in result["error"]


def test_long_output_is_truncated(monkeypatch, root):
    configure(
        monkeypatch,
        {"chatty": {"command": [PY, "-c", "print('x' * 5000)"]}},
        run_check_max_output_chars=600,
    )
    result = __import__("asyncio").run(run_check.run_check({"name": "chatty"}))
    assert result["truncated"] is True
    assert "[output truncated]" in result["output"]


def test_check_runs_in_configured_subfolder(monkeypatch, root):
    configure(monkeypatch, {"pwd": {"command": [PY, "-c", "import os; print(os.getcwd())"], "cwd": "sub"}})
    result = __import__("asyncio").run(run_check.run_check({"name": "pwd"}))
    assert result["cwd"] == "sub"
    assert result["output"].strip().endswith("sub")


def test_cwd_cannot_escape_root(monkeypatch, root):
    configure(monkeypatch, {"escape": {"command": [PY, "-c", "pass"], "cwd": "../.."}})
    with pytest.raises(run_check.RunCheckError, match="leaves the project folder"):
        __import__("asyncio").run(run_check.run_check({"name": "escape"}))


def test_invalid_definitions_are_ignored(monkeypatch):
    configure(monkeypatch, {"bad name!": {"command": [PY, "-c", "pass"]}, "empty": {"command": []}})
    assert run_check.available_checks() == []


def test_tool_is_registered_but_opt_in():
    from app.agents.tools import ALL_TOOL_NAMES

    assert "run_check" in ALL_TOOL_NAMES
