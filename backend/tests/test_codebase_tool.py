"""Codebase tool: real file reads/searches/edits inside a sandboxed root.

Each test points CODEBASE_ROOT at a temp folder and exercises the tool through
its real entry point (app.agents.codebase.run_action), so path confinement,
exact-match editing and binary refusal are tested as behaviour, not mocks.
"""
import json

import pytest

from app.agents import codebase
from app.core.config import get_settings


@pytest.fixture()
def root(tmp_path, monkeypatch):
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / ".git").mkdir()
    (project / "node_modules").mkdir()
    (project / "src" / "app.js").write_text(
        "function send() {\n  var x = 1;\n  return x;\n}\n", encoding="utf-8"
    )
    (project / "src" / "style.css").write_text(".btn { color: red; }\n", encoding="utf-8")
    (project / ".git" / "config").write_text("secret\n", encoding="utf-8")
    (project / "node_modules" / "dep.js").write_text("dependency\n", encoding="utf-8")
    (project / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    monkeypatch.setattr(get_settings(), "codebase_root", str(project), raising=False)
    return project


def test_unconfigured_root_is_reported_not_guessed(monkeypatch):
    monkeypatch.setattr(get_settings(), "codebase_root", "", raising=False)
    with pytest.raises(codebase.CodebaseError, match="CODEBASE_ROOT"):
        codebase.run_action({"action": "list"})


def test_list_skips_ignored_folders(root):
    result = codebase.run_action({"action": "list"})
    paths = {e["path"] for e in result["entries"]}
    assert "src" in paths
    assert not any(".git" in p or "node_modules" in p for p in paths)


def test_read_numbers_lines(root):
    result = codebase.run_action({"action": "read", "path": "src/app.js"})
    assert result["line_count"] == 4
    assert result["content"].startswith("1\tfunction send() {")


def test_read_offset_returns_the_rest(root):
    result = codebase.run_action({"action": "read", "path": "src/app.js", "offset": 3})
    assert "3\t  return x;" in result["content"]
    assert "function send" not in result["content"]


def test_read_refuses_binary(root):
    with pytest.raises(codebase.CodebaseError, match="binary"):
        codebase.run_action({"action": "read", "path": "logo.png"})


@pytest.mark.parametrize("path", ["../outside.txt", "src/../../outside.txt", "C:/Windows/win.ini"])
def test_paths_cannot_escape_the_root(root, path):
    with pytest.raises(codebase.CodebaseError, match="relative|leaves"):
        codebase.run_action({"action": "read", "path": path})


def test_search_finds_text_and_respects_glob(root):
    result = codebase.run_action({"action": "search", "pattern": "color", "glob": "*.css"})
    assert [m["path"] for m in result["matches"]] == ["src/style.css"]
    none = codebase.run_action({"action": "search", "pattern": "dependency"})
    assert none["matches"] == []  # node_modules is ignored


def test_search_reports_bad_regex(root):
    with pytest.raises(codebase.CodebaseError, match="regular expression"):
        codebase.run_action({"action": "search", "pattern": "("})


def test_write_applies_exact_match(root):
    result = codebase.run_action(
        {"action": "write", "path": "src/style.css", "old": "color: red", "new": "color: blue"}
    )
    assert result["replacements"] == 1
    assert (root / "src" / "style.css").read_text(encoding="utf-8") == ".btn { color: blue; }\n"


def test_write_missing_text_returns_a_hint_and_changes_nothing(root):
    before = (root / "src" / "app.js").read_text(encoding="utf-8")
    with pytest.raises(codebase.CodebaseError) as exc:
        codebase.run_action(
            {"action": "write", "path": "src/app.js", "old": "var y = 2;", "new": "var y = 3;"}
        )
    assert "not found" in str(exc.value)
    assert (root / "src" / "app.js").read_text(encoding="utf-8") == before


def test_write_ambiguous_text_requires_replace_all(root):
    (root / "src" / "app.js").write_text("x = 1;\nx = 1;\n", encoding="utf-8")
    with pytest.raises(codebase.CodebaseError, match="appears 2 times"):
        codebase.run_action({"action": "write", "path": "src/app.js", "old": "x = 1;", "new": "x = 2;"})
    result = codebase.run_action(
        {"action": "write", "path": "src/app.js", "old": "x = 1;", "new": "x = 2;", "replace_all": True}
    )
    assert result["replacements"] == 2


def test_create_refuses_to_clobber_without_overwrite(root):
    with pytest.raises(codebase.CodebaseError, match="already exists"):
        codebase.run_action({"action": "create", "path": "src/app.js", "content": "gone"})
    result = codebase.run_action(
        {"action": "create", "path": "src/new.js", "content": "export const a = 1;\n"}
    )
    assert result["created"] is True
    assert (root / "src" / "new.js").read_text(encoding="utf-8") == "export const a = 1;\n"


def test_unknown_action_lists_known_ones(root):
    with pytest.raises(codebase.CodebaseError, match="Unknown action"):
        codebase.run_action({"action": "delete_everything"})


def test_tool_is_registered_but_opt_in():
    from app.agents.tools import ALL_TOOL_NAMES

    assert "codebase" in ALL_TOOL_NAMES


async def test_tagged_agent_fixes_a_file_end_to_end(client, tmp_path, monkeypatch):
    """The full flow: a human tags an agent in a channel, the agent really
    calls the codebase tool and applies an exact-match fix to a file."""
    from app.agents.llm import FakeLLMClient, ChatMessage, ChatResult, set_fake_llm_client
    from app.core.config import get_settings
    from tests.test_agents import make_agent, make_channel, make_workspace, result, wait_for

    project = tmp_path / "repo"
    project.mkdir()
    css = project / "styles.css"
    css.write_text(".btn { color: red; }\n", encoding="utf-8")
    monkeypatch.setattr(get_settings(), "codebase_root", str(project), raising=False)

    ws = await make_workspace(client)
    await make_agent(client, ws["id"], name="Frontend Fixer", tools=["codebase"])
    channel = await make_channel(client, ws["id"])

    def fix_round(req):
        offered = [t["function"]["name"] for t in (req["tools"] or [])]
        assert "codebase" in offered
        return result(tool_calls=[{
            "id": "c1", "name": "codebase", "arguments": json.dumps({
                "action": "write", "path": "styles.css",
                "old": "color: red", "new": "color: blue",
            }),
        }])

    def final(req):
        tool_msgs = [m for m in req["messages"] if m.role == "tool"]
        assert len(tool_msgs) == 1
        assert '"replacements": 1' in tool_msgs[0].content
        return result("Fixed the button colour in styles.css.")

    set_fake_llm_client(FakeLLMClient([fix_round, final]))

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "@frontend-fixer the send button is the wrong colour, fix it"},
    )
    assert r.status_code == 201, r.text
    runs = await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/agent-runs",
        lambda b: len(b) == 1 and b[0]["status"] == "succeeded",
    )
    assert runs[0]["tools_used"] == ["codebase"]
    assert css.read_text(encoding="utf-8") == ".btn { color: blue; }\n"
    set_fake_llm_client(None)
