"""GitHubPRSource 를 네트워크 없이 시험한다. _request 를 가로채 GitHub 응답을 흉내 낸다."""

import io
import json
import urllib.error

import pytest
from scripted_model import ScriptedChatModel, call, say

from pr_review_agent.github import AGENT_MARKER, GitHubPRSource, fit_suggestion, next_event, parse_pr_ref
from pr_review_agent.profile import UserProfile
from pr_review_agent.recorder import RunRecorder
from pr_review_agent.runner import run_events, scenario_decider
from pr_review_agent.source import AGENT_AUTHOR
from pr_review_agent.state import StateStore

PR = {"title": "검색 API", "user": {"login": "jiwoo"}, "head": {"sha": "h2"}, "base": {"sha": "h0"}}
APP = "def search(q):\n    return db.execute(f\"SELECT * FROM t WHERE m = '{q}'\")\n"


def thread(node_id, cid, body, login="me", resolved=False, replies=(), line=2):
    comments = [{"databaseId": cid, "body": body, "author": {"login": login}, "originalCommit": {"oid": "h1"}}]
    comments += [{"databaseId": r[0], "body": r[2], "author": {"login": r[1]}, "originalCommit": {"oid": "h1"}}
                 for r in replies]
    return {"id": node_id, "isResolved": resolved, "path": "app.py", "line": line, "originalLine": 2,
            "comments": {"nodes": comments}}


class FakeGitHub(GitHubPRSource):
    def __init__(self, threads=(), rejected_reviews=0):
        self.calls = []
        self.threads = list(threads)
        self.rejected_reviews = rejected_reviews  # 앞에서부터 몇 번의 리뷰 게시를 422 로 거부할지
        super().__init__("acme", "api", 7, token="t")

    def _request(self, method, url, body=None, accept="application/vnd.github+json"):
        self.calls.append((method, url, body))
        path = url.removeprefix("https://api.github.com")
        if path == "/repos/acme/api/pulls/7":
            return PR
        if path == "/graphql" and "resolveReviewThread" in body["query"]:
            return {"data": {"resolveReviewThread": {"thread": {"isResolved": True}}}}
        if path == "/graphql":
            return {"data": {"viewer": {"login": "me"},
                             "repository": {"pullRequest": {"reviewThreads": {"nodes": self.threads}}}}}
        if path.startswith("/repos/acme/api/compare/"):
            return "--- a/app.py\n+++ b/app.py\n@@ -0,0 +1,2 @@\n+def search(q):\n+    return 1\n"
        if path.startswith("/repos/acme/api/contents/"):
            return APP
        if path == "/repos/acme/api/pulls/7/reviews":
            if len([c for c in self.calls if c[1].endswith("/reviews")]) <= self.rejected_reviews:
                raise urllib.error.HTTPError(url, 422, "Unprocessable", {}, io.BytesIO(b"{}"))
            return {"id": 1, "html_url": "https://github.com/acme/api/pull/7#review-1"}
        if path.endswith("/replies"):
            return {"id": 9, "html_url": "https://github.com/acme/api/pull/7#discussion_r9"}
        raise AssertionError(f"unexpected {method} {path}")

    def posted(self, suffix):
        return [c[2] for c in self.calls if c[0] == "POST" and c[1].endswith(suffix)]


@pytest.mark.parametrize("ref", ["acme/api#7", "https://github.com/acme/api/pull/7"])
def test_parse_pr_ref(ref):
    assert parse_pr_ref(ref) == ("acme", "api", 7)


def test_only_marked_comments_are_my_threads():
    gh = FakeGitHub(threads=[
        thread("T1", 101, f"인젝션 위험\n\n{AGENT_MARKER}", replies=[(102, "jiwoo", "고쳤어요")]),
        thread("T2", 201, "사람이 직접 단 코멘트"),  # 같은 계정이지만 표식이 없다
        thread("T3", 301, f"끝난 지적 {AGENT_MARKER}", resolved=True, line=None),
    ])
    t1, t2, t3 = gh.review_history()
    assert (t1["id"], t1["author"], t1["body"], t1["sha"]) == ("101", AGENT_AUTHOR, "인젝션 위험", "h1")
    assert t1["replies"] == [{"id": "102", "author": "jiwoo", "body": "고쳤어요"}]
    assert t2["author"] == "me"
    assert (t3["status"], t3["line"]) == ("resolved", 2)


def test_review_payload_carries_verdict_suggestion_and_marker():
    gh = FakeGitHub()
    url = gh.post_review({"summary": "본문", "verdict": "REQUEST_CHANGES", "head_sha": "h2",
                          "comments": [{"path": "app.py", "line": 2, "body": "바인딩", "suggestion": "    return 1"}]})
    (payload,) = gh.posted("/reviews")
    assert payload["event"] == "REQUEST_CHANGES" and payload["commit_id"] == "h2"
    assert payload["comments"][0]["body"] == f"바인딩\n\n```suggestion\n    return 1\n```\n\n{AGENT_MARKER}"
    assert url.endswith("#review-1")


REVIEW = {"summary": "본문", "verdict": "REQUEST_CHANGES", "comments": [{"path": "app.py", "line": 99, "body": "지적"}]}


def test_own_pr_falls_back_to_comment_verdict_keeping_line_comments():
    gh = FakeGitHub(rejected_reviews=1)
    gh.post_review(REVIEW)
    first, second = gh.posted("/reviews")
    assert first["event"] == "REQUEST_CHANGES"
    assert second["event"] == "COMMENT" and second["comments"][0]["line"] == 99
    assert gh.outbox[0]["event"] == "COMMENT"


def test_lines_outside_diff_are_folded_into_the_body():
    gh = FakeGitHub(rejected_reviews=2)
    gh.post_review(REVIEW)
    *_, last = gh.posted("/reviews")
    assert last["event"] == "COMMENT" and "comments" not in last
    assert "`app.py:99` 지적" in last["body"]


def test_third_rejection_is_raised():
    with pytest.raises(urllib.error.HTTPError):
        FakeGitHub(rejected_reviews=3).post_review(REVIEW)


def test_next_event_prefers_new_push_then_new_reply():
    gh = FakeGitHub(threads=[thread("T1", 101, f"지적 {AGENT_MARKER}", replies=[(102, "jiwoo", "고쳤어요")])])
    state = StateStore()
    pr = state.pr(gh.key)
    assert next_event(gh, pr)["id"] == "push-h2"
    pr["last_head_sha"] = "h2"
    event = next_event(gh, pr)
    assert event["id"] == "comment-102" and event["comment"]["in_reply_to"] == "101"
    pr["processed_events"].append("comment-102")
    assert next_event(gh, pr) is None


def test_push_is_drafted_and_posted_to_github_after_approval(tmp_path):
    gh = FakeGitHub()
    comment = {"path": "app.py", "line": 2, "severity": "security", "body": "f-string SQL", "suggestion": "    return 1"}
    model = ScriptedChatModel(script=[
        say("", call("get_pr_diff", head_sha="h2")),
        say("", call("save_review_draft", summary="SQL 인젝션", comments=[comment], evidence=["app.py:2 @h2"],
                     verdict="REQUEST_CHANGES")),
        say("", call("post_review", draft_id="d1")),
        say("게시했어요."),
    ])
    state = StateStore()
    event = next_event(gh, state.pr(gh.key))
    res = run_events("gh", [event], gh, state, RunRecorder("gh", {}), UserProfile(), scenario_decider("approve"),
                     tmp_path, model)
    assert res["decisions"][0]["action"] == "draft"
    (payload,) = gh.posted("/reviews")
    assert payload["event"] == "REQUEST_CHANGES" and payload["comments"][0]["line"] == 2
    assert state.pr(gh.key)["last_head_sha"] == "h2"
    diff = json.loads((tmp_path / "gh.json").read_text(encoding="utf-8"))["events"][0]["tool_calls"][0]["result"]
    assert "base h0 -> head h2" in diff and "    1 +def search(q):" in diff


def test_fixed_thread_is_resolved_on_github(tmp_path):
    gh = FakeGitHub(threads=[thread("T1", 101, f"지적 {AGENT_MARKER}", replies=[(102, "jiwoo", "고쳤어요")])])
    gh.file_at = lambda path, sha: f"{path}@{sha}"  # h1 과 h2 의 원문이 다르다
    model = ScriptedChatModel(script=[
        say("", call("reply_to_thread", comment_id="101", body="확인했어요."),
            call("resolve_thread", comment_id="101", reason="고쳐짐", evidence=["app.py:2 @h2"])),
        say("", call("stay_silent", reason="새 문제 없음", evidence=["diff"])),
        say("닫았어요."),
    ])
    state = StateStore()
    state.pr(gh.key)["last_head_sha"] = "h2"
    event = next_event(gh, state.pr(gh.key))
    run_events("gh", [event], gh, state, RunRecorder("gh", {}), UserProfile(), scenario_decider("ask"), tmp_path, model)
    (reply,) = gh.posted("/comments/101/replies")
    assert reply["body"] == f"확인했어요.\n\n{AGENT_MARKER}"
    (mutation,) = [c[2] for c in gh.calls if c[2] and "resolveReviewThread" in c[2].get("query", "")]
    assert mutation["variables"] == {"id": "T1"}


def test_multi_line_suggestion_covers_its_range():
    gh = FakeGitHub()
    gh.post_review({"summary": "본문", "comments": [
        {"path": "app.py", "line": 9, "start_line": 7, "body": "예외", "suggestion": "    except E:\n        raise"},
        {"path": "app.py", "line": 2, "start_line": None, "body": "한 줄"},
    ]})
    (payload,) = gh.posted("/reviews")
    ranged, single = payload["comments"]
    assert (ranged["start_line"], ranged["line"], ranged["start_side"]) == (7, 9, "RIGHT")
    assert "start_line" not in single


PAY = ["from app import gateway", "", "", "def charge(order):", "    try:", "        gateway.charge(order)",
       "    except Exception:", "        pass", "    order.mark_paid()"]


def _c(line, suggestion, start=None):
    return {"path": "p.py", "line": line, "start_line": start, "body": "b", "suggestion": suggestion}


def test_whole_function_suggestion_on_one_line_is_widened_to_the_function():
    sug = "def charge(order):\n    try:\n        gateway.charge(order)\n    except Exception:\n        return\n    order.mark_paid()"
    assert fit_suggestion(_c(7, sug), PAY) == (4, 9, True)


def test_suggestion_that_cannot_be_anchored_is_not_applicable():
    assert fit_suggestion(_c(7, "    except Exception:\n        raise"), PAY) == (None, 7, False)


def test_single_line_and_explicit_ranges_are_kept():
    assert fit_suggestion(_c(8, "        raise"), PAY) == (None, 8, True)
    assert fit_suggestion(_c(8, "    except E:\n        raise", start=7), PAY) == (7, 8, True)


def test_unanchored_suggestion_is_posted_as_plain_code():
    from pr_review_agent.github import comment_body
    assert comment_body("b", "x = 1", applicable=False) == f"b\n\n수정 예시:\n\n```\nx = 1\n```\n\n{AGENT_MARKER}"


def test_blank_edge_lines_are_never_used_as_anchors():
    assert fit_suggestion(_c(7, "\n    except Exception:\n        raise"), PAY) == (None, 7, False)
