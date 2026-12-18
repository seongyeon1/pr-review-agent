import asyncio
import json
from pathlib import Path

import pytest

from pr_review_agent import mcp_server
from pr_review_agent.source import FixturePRSource
from scripted_model import ScriptedChatModel, call, say

SC = Path(__file__).resolve().parent.parent / "examples" / "scenarios"
SQL_COMMENT = {"path": "app/invoices.py", "line": 12, "severity": "security",
               "body": "keyword와 user_id를 문자열로 이어 붙여 SQL 인젝션 위험이 있어요."}


class FakeGitHub(FixturePRSource):
    """GitHubPRSource 대신 쓰는 가짜. 시나리오의 pr 블록에 현재 head 만 얹는다."""

    head_sha = "b2"
    compare_base = None


@pytest.fixture
def pr_home(tmp_path, monkeypatch):
    monkeypatch.setenv("PR_AGENT_HOME", str(tmp_path))
    monkeypatch.delenv("PR_AGENT_PROFILE", raising=False)
    data = json.loads((SC / "01_new_risk_approved.json").read_text(encoding="utf-8"))["pr"]
    made = []

    def factory(owner, repo, number):
        src = FakeGitHub(data)
        made.append(src)
        return src

    return tmp_path, factory, made


def _model():
    return ScriptedChatModel(script=[
        say("", call("get_review_history"), call("get_pr_diff", head_sha="b2")),
        say("", call("save_review_draft", summary="SQL 인젝션", comments=[SQL_COMMENT],
                     evidence=["app/invoices.py:12 @b2"])),
        say("", call("post_review", draft_id="d1")),
        say("초안을 남겨 두었어요."),
    ])


def test_review_pr_holds_draft_without_posting(pr_home):
    home, factory, made = pr_home
    res = mcp_server.do_review("brain/billing-api#42", factory, _model())
    assert made[0].outbox == []
    assert [d["draft_id"] for d in res["pending_drafts"]] == ["d1"]
    assert res["pending_drafts"][0]["comments"][0]["path"] == "app/invoices.py"
    state = json.loads((home / "github.state.json").read_text(encoding="utf-8"))
    pr = next(iter(state["prs"].values()))
    assert pr["drafts"]["d1"]["status"] == "pending"
    assert pr["last_head_sha"] == "b2"
    # 같은 head 로 다시 부르면 새 이벤트가 없다
    again = mcp_server.do_review("brain/billing-api#42", factory, ScriptedChatModel(script=[]))
    assert again["event"] is None


def test_post_and_reject_after_review(pr_home):
    home, factory, made = pr_home
    mcp_server.do_review("brain/billing-api#42", factory, _model())
    with pytest.raises(ValueError):
        mcp_server.post_draft("brain/billing-api#42", "d9", mcp_server._state_path(), factory)
    ref = mcp_server.post_draft("brain/billing-api#42", "d1", mcp_server._state_path(), factory)
    assert ref.startswith("posted#")
    assert made[-1].outbox[0]["comments"][0]["path"] == "app/invoices.py"
    with pytest.raises(ValueError, match="posted"):
        mcp_server.reject_draft("brain/billing-api#42", "d1", "", mcp_server._state_path(), factory)


def test_post_refuses_when_head_moved(pr_home):
    home, factory, made = pr_home
    mcp_server.do_review("brain/billing-api#42", factory, _model())

    def moved(owner, repo, number):
        src = factory(owner, repo, number)
        src.head_sha = "c3"
        return src

    with pytest.raises(ValueError, match="review_pr"):
        mcp_server.post_draft("brain/billing-api#42", "d1", mcp_server._state_path(), moved)
    mcp_server.reject_draft("brain/billing-api#42", "d1", "이미 고쳤음", mcp_server._state_path(), factory)
    state = json.loads((home / "github.state.json").read_text(encoding="utf-8"))
    assert next(iter(state["prs"].values()))["drafts"]["d1"]["status"] == "rejected"


def test_server_exposes_four_tools(pr_home):
    _, factory, _ = pr_home
    server = mcp_server.build_server(factory)
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == {"review_pr", "list_review_drafts", "post_review_draft", "reject_review_draft"}
