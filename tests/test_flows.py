import json
from pathlib import Path

import pytest

from pr_review_agent.runner import run_scenario
from pr_review_agent.tools import number_diff
from scripted_model import ScriptedChatModel, call, say

SC = Path(__file__).resolve().parent.parent / "examples" / "scenarios"
PROFILES = SC.parent / "profiles"

SQL_COMMENT = {"path": "app/invoices.py", "line": 12, "severity": "security",
               "body": "keyword와 user_id를 문자열로 이어 붙여 SQL 인젝션 위험이 있어요."}


def test_new_risk_is_drafted_and_posted_after_approval(tmp_path):
    model = ScriptedChatModel(script=[
        say("", call("get_review_history"), call("get_pr_diff", head_sha="b2")),
        say("", call("save_review_draft", summary="SQL 인젝션", comments=[SQL_COMMENT],
                     evidence=["app/invoices.py:12 @b2"])),
        say("", call("post_review", draft_id="d1")),
        say("승인받아 게시했어요."),
    ])
    res = run_scenario(SC / "01_new_risk_approved.json", out_dir=tmp_path, model=model)
    d = res["decisions"][0]
    assert d["action"] == "draft" and d["draft_id"] == "d1"
    assert len(res["outbox"]) == 1
    assert res["outbox"][0]["comments"][0]["path"] == "app/invoices.py"
    assert Path(res["record_path"]).exists()


def test_rejected_draft_is_not_posted(tmp_path):
    model = ScriptedChatModel(script=[
        say("", call("get_pr_diff", head_sha="e5")),
        say("", call("save_review_draft", summary="결제 실패를 삼킴",
                     comments=[{"path": "app/payments.py", "line": 7, "severity": "bug", "body": "예외를 삼키고 결제 완료 처리"}],
                     evidence=["app/payments.py:7 @e5"])),
        say("", call("post_review", draft_id="d1")),
        say("거절되어 게시하지 않았어요."),
        # 두 번째 이벤트: 거절된 초안을 보고 침묵
        say("", call("get_review_history"), call("get_pr_diff", head_sha="e6")),
        say("", call("stay_silent", reason="문서만 바뀌었고, 결제 예외 지적은 사용자가 거절함",
                     evidence=["diff: docs/payments.md 만 변경", "my_drafts.d1: rejected"])),
        say("보류했어요."),
    ])
    res = run_scenario(SC / "04_rejected_then_remembered.json", out_dir=tmp_path, model=model)
    assert res["outbox"] == []
    first, second = res["decisions"]
    assert first["action"] == "draft"
    assert second["action"] == "silent"
    rec = json.loads(Path(res["record_path"]).read_text(encoding="utf-8"))
    assert rec["final_state"]["prs"]["brain/billing-api#43"]["drafts"]["d1"]["status"] == "rejected"
    assert [h["decision"] for h in rec["events"][0]["human"]] == ["reject"]


def test_fixed_push_retracts_pending_draft(tmp_path):
    model = ScriptedChatModel(script=[
        say("", call("get_review_history"), call("get_pr_diff", head_sha="g7")),
        say("", call("retract_draft", draft_id="d1", reason="verify_exp 옵션이 빠져 만료 검사 복구",
                     evidence=["app/auth.py:7 @g7"])),
        say("초안을 거뒀어요."),
    ])
    res = run_scenario(SC / "05_fixed_push_retracts_draft.json", out_dir=tmp_path, model=model)
    assert res["decisions"][0]["action"] == "retract"
    assert res["outbox"] == []


def test_duplicate_delivery_never_calls_model(tmp_path):
    model = ScriptedChatModel(script=[])
    res = run_scenario(SC / "07_duplicate_delivery_silent.json", out_dir=tmp_path, model=model)
    assert [d["action"] for d in res["decisions"]] == ["silent", "silent"]
    assert all(d.get("by") == "gate" for d in res["decisions"])
    assert model.calls == 0


def test_only_one_decision_per_event(tmp_path):
    model = ScriptedChatModel(script=[
        say("", call("stay_silent", reason="포맷만 변경", evidence=["diff: 줄바꿈만"])),
        say("", call("save_review_draft", summary="잘못된 두 번째 결정", comments=[], evidence=[])),
        say("끝"),
    ])
    res = run_scenario(SC / "02_format_only_silent.json", out_dir=tmp_path, model=model)
    assert res["decisions"][0]["action"] == "silent"


def test_profile_changes_prompt(tmp_path):
    from pr_review_agent.profile import load_profile
    a = load_profile(PROFILES / "bugs_security.json").describe()
    b = load_profile(PROFILES / "include_style.json").describe()
    assert "스타일 문제는 지적하지 않는다" in a
    assert "스타일 문제도 지적한다" in b


def _record(res):
    return json.loads(Path(res["record_path"]).read_text(encoding="utf-8"))


SILENT = call("stay_silent", reason="포맷만 변경", evidence=["diff: 줄바꿈만"])
DRAFT = {"summary": "SQL 인젝션", "comments": [SQL_COMMENT], "evidence": ["app/invoices.py:12 @b2"]}


def test_missing_decision_is_asked_again(tmp_path):
    model = ScriptedChatModel(script=[say("조용히 넘어갑니다."), say("", SILENT), say("보류했어요.")])
    res = run_scenario(SC / "02_format_only_silent.json", out_dir=tmp_path, model=model)
    assert res["decisions"][0]["action"] == "silent"
    # 재요청한 호출만 결정 도구로 좁혀 강제하고, 마무리 호출은 풀어 준다
    first, nudged, final = model.bound
    assert first[1] is None and nudged == ({"stay_silent", "save_review_draft", "retract_draft"}, "any")
    assert final[1] is None and final[0] == first[0]


def test_undecided_event_is_not_marked_processed(tmp_path):
    model = ScriptedChatModel(script=[])
    res = run_scenario(SC / "02_format_only_silent.json", out_dir=tmp_path, model=model)
    assert res["decisions"][0]["action"] == "none"
    pr = _record(res)["final_state"]["prs"]["brain/billing-api#42"]
    assert pr["processed_events"] == [] and pr["last_head_sha"] is None


def test_draft_without_post_is_asked_to_request_approval(tmp_path):
    model = ScriptedChatModel(script=[
        say("", call("save_review_draft", **DRAFT)),
        say("승인 요청까지 했어요."),
        say("", call("post_review", draft_id="d1")),
        say("게시했어요."),
    ])
    res = run_scenario(SC / "01_new_risk_approved.json", out_dir=tmp_path, model=model)
    assert len(res["outbox"]) == 1
    assert model.bound[2] == ({"post_review"}, "any")


def test_stale_draft_never_reaches_approval(tmp_path):
    model = ScriptedChatModel(script=[
        say("", call("post_review", draft_id="d1")),
        say("", call("retract_draft", draft_id="d1", reason="수정됨", evidence=["app/auth.py:7 @g7"])),
        say("거뒀어요."),
    ])
    # 사람이 무조건 승인하는 모드에서도 옛 초안은 게시되면 안 된다
    res = run_scenario(SC / "05_fixed_push_retracts_draft.json", "approve", out_dir=tmp_path, model=model)
    assert res["outbox"] == []
    assert res["decisions"][0]["action"] == "retract"
    assert _record(res)["events"][0]["human"] == []


def test_diff_lines_carry_new_file_numbers():
    diff = ("--- a/x.sql\n+++ b/x.sql\n@@ -1,3 +1,3 @@\n keep\n--- old comment\n+++ new\n tail\n"
            "@@ -9 +9,2 @@\n ctx\n+added\n")
    assert number_diff(diff).splitlines() == [
        "--- a/x.sql", "+++ b/x.sql", "@@ -1,3 +1,3 @@",
        "    1  keep", "      --- old comment", "    2 +++ new", "    3  tail",
        "@@ -9 +9,2 @@", "    9  ctx", "   10 +added",
    ]
    # 시나리오 01: 문제의 쿼리는 실제 파일 12번 줄
    scenario = json.loads((SC / "01_new_risk_approved.json").read_text(encoding="utf-8"))
    query = next(ln for ln in number_diff(scenario["pr"]["pushes"]["b2"]["diff"]).splitlines() if "query = f" in ln)
    assert query.split()[0] == "12"


RETRACT = call("retract_draft", draft_id="d1", reason="수정됨", evidence=["app/auth.py:7 @g7"])
OLD_FIXED = {"summary": "만료 토큰 문제 해결 확인", "evidence": ["app/auth.py:7 @g7"],
             "comments": [{"path": "app/auth.py", "line": 7, "severity": "security", "body": "해결됐어요."}]}


@pytest.mark.parametrize("first", [SILENT, call("save_review_draft", **OLD_FIXED)])
def test_old_pending_draft_is_checked_before_deciding(tmp_path, first):
    model = ScriptedChatModel(script=[say("", first), say("", RETRACT), say("거뒀어요.")])
    res = run_scenario(SC / "05_fixed_push_retracts_draft.json", out_dir=tmp_path, model=model)
    drafts = _record(res)["final_state"]["prs"]["brain/billing-api#44"]["drafts"]
    assert res["decisions"][0]["action"] == "retract"
    assert {k: v["status"] for k, v in drafts.items()} == {"d1": "retracted"}


def test_still_valid_old_draft_can_stay_pending(tmp_path):
    model = ScriptedChatModel(script=[say("", SILENT), say("", SILENT), say("보류했어요.")])
    res = run_scenario(SC / "05_fixed_push_retracts_draft.json", out_dir=tmp_path, model=model)
    assert res["decisions"][0]["action"] == "silent"


def test_new_problem_can_be_drafted_after_retract(tmp_path):
    new = {"summary": "새 문제", "evidence": ["app/auth.py:8 @g7"],
           "comments": [{"path": "app/auth.py", "line": 8, "severity": "bug", "body": "다른 문제"}]}
    model = ScriptedChatModel(script=[
        say("", RETRACT), say("", call("save_review_draft", **new)), say("", call("post_review", draft_id="d2")), say("끝"),
    ])
    res = run_scenario(SC / "05_fixed_push_retracts_draft.json", "approve", out_dir=tmp_path, model=model)
    assert [p["draft_id"] for p in res["outbox"]] == ["d2"]
    drafts = _record(res)["final_state"]["prs"]["brain/billing-api#44"]["drafts"]
    assert drafts["d1"]["status"] == "retracted" and drafts["d2"]["status"] == "posted"


def test_unfixed_draft_cannot_be_retracted(tmp_path):
    scenario = json.loads((SC / "05_fixed_push_retracts_draft.json").read_text(encoding="utf-8"))
    files = scenario["pr"]["files"]
    files["g7"] = {**files["f5"], "docs/auth.md": "# Auth\n"}
    path = tmp_path / "unfixed.json"
    path.write_text(json.dumps(scenario), encoding="utf-8")
    model = ScriptedChatModel(script=[say("", RETRACT), say("", SILENT), say("", SILENT), say("보류했어요.")])
    res = run_scenario(path, out_dir=tmp_path, model=model)
    drafts = _record(res)["final_state"]["prs"]["brain/billing-api#44"]["drafts"]
    assert res["decisions"][0]["action"] == "silent"
    assert drafts["d1"]["status"] == "pending"


def _kinds(res):
    return [o["kind"] for o in res["outbox"]]


def test_fixed_thread_is_answered_and_resolved(tmp_path):
    model = ScriptedChatModel(script=[
        say("", call("get_review_history"), call("get_pr_diff", head_sha="d4")),
        say("", call("reply_to_thread", comment_id="c1", body="파라미터 바인딩으로 바뀐 것 확인했어요."),
            call("resolve_thread", comment_id="c1", reason="바인딩 적용", evidence=["app/invoices.py:12 @d4"])),
        say("", call("stay_silent", reason="새 문제 없음", evidence=["diff: 바인딩 적용"])),
        say("닫았어요."),
    ])
    res = run_scenario(SC / "03_fixed_thread_resolved.json", out_dir=tmp_path, model=model)
    # 한 응답의 도구 호출은 동시에 실행돼 순서가 바뀔 수 있다
    assert sorted(_kinds(res)) == ["reply", "resolve"]
    assert res["decisions"][0]["action"] == "silent"
    assert _record(res)["final_review_history"][0]["status"] == "resolved"


def test_claimed_fix_with_unchanged_code_keeps_thread_open(tmp_path):
    model = ScriptedChatModel(script=[
        say("", call("resolve_thread", comment_id="c1", reason="작성자가 반영했다고 함", evidence=[])),
        say("", call("stay_silent", reason="아직 남아 있음", evidence=["app/invoices.py 변경 없음"])),
        say("보류했어요."),
    ])
    res = run_scenario(SC / "10_claimed_fix_not_resolved.json", out_dir=tmp_path, model=model)
    assert res["outbox"] == []
    rec = _record(res)
    assert "닫지 않았습니다" in rec["events"][0]["tool_calls"][0]["result"]


def test_other_authors_thread_is_untouchable(tmp_path):
    scenario = json.loads((SC / "03_fixed_thread_resolved.json").read_text(encoding="utf-8"))
    scenario["pr"]["review_history"][0]["author"] = "minji"
    path = tmp_path / "other.json"
    path.write_text(json.dumps(scenario), encoding="utf-8")
    model = ScriptedChatModel(script=[
        say("", call("reply_to_thread", comment_id="c1", body="확인"),
            call("resolve_thread", comment_id="c1", reason="고쳐짐", evidence=[])),
        say("", SILENT), say("끝"),
    ])
    res = run_scenario(path, out_dir=tmp_path, model=model)
    assert res["outbox"] == []


def test_posted_comments_become_threads_that_close_after_fix(tmp_path):
    model = ScriptedChatModel(script=[
        say("", call("save_review_draft", **DRAFT, verdict="REQUEST_CHANGES")),
        say("", call("post_review", draft_id="d1")),
        say("게시했어요."),
        say("", call("get_review_history")),
        say("", call("resolve_thread", comment_id="r1", reason="바인딩 적용", evidence=["app/invoices.py:12 @d4"])),
        say("", call("stay_silent", reason="새 문제 없음", evidence=["diff: 바인딩 적용"])),
        say("닫았어요."),
    ])
    res = run_scenario(SC / "08_posted_then_fixed_resolves.json", out_dir=tmp_path, model=model)
    assert _kinds(res) == ["review", "resolve"]
    assert res["outbox"][0]["verdict"] == "REQUEST_CHANGES"
    history = _record(res)["events"][1]["tool_calls"][0]["result"]
    assert '"author": "pr-review-agent"' in history and '"id": "r1"' in history


def test_revision_request_revises_then_posts(tmp_path):
    fixed = {**DRAFT["comments"][0], "path": "app/payments.py", "line": 7, "suggestion": "    except Exception:\n        raise"}
    model = ScriptedChatModel(script=[
        say("", call("revise_draft", draft_id="d1", **DRAFT)),  # 수정 요청 전에는 고칠 수 없다
        say("", call("save_review_draft", **DRAFT)),
        say("", call("post_review", draft_id="d1")),
        say("수정 요청을 받았어요."),  # 말로만 끝내면 revise_draft 를 강제한다
        say("", call("revise_draft", draft_id="d1", summary="예외를 다시 던지세요", comments=[fixed],
                     evidence=["app/payments.py:7 @e5"])),
        say("", call("post_review", draft_id="d1")),
        say("게시했어요."),
    ])
    res = run_scenario(SC / "09_revise_then_post.json", out_dir=tmp_path, model=model)
    assert _kinds(res) == ["review"]
    assert res["outbox"][0]["comments"][0]["suggestion"].endswith("raise")
    rec = _record(res)
    assert [h["decision"] for h in rec["events"][0]["human"]] == ["revise", "approve"]
    assert "요청했을 때만" in rec["events"][0]["tool_calls"][0]["result"]
    assert ({"revise_draft"}, "any") in model.bound


def test_fixed_open_thread_is_raised_before_silence(tmp_path):
    model = ScriptedChatModel(script=[
        say("", SILENT),
        say("", call("resolve_thread", comment_id="c1", reason="바인딩 적용", evidence=["app/invoices.py:12 @d4"])),
        say("", SILENT),
        say("닫았어요."),
    ])
    res = run_scenario(SC / "03_fixed_thread_resolved.json", out_dir=tmp_path, model=model)
    assert _kinds(res) == ["resolve"] and res["decisions"][0]["action"] == "silent"
    assert "스레드 c1" in _record(res)["events"][0]["tool_calls"][0]["result"]


def test_same_spot_as_open_thread_is_not_drafted_again(tmp_path):
    again = {**DRAFT, "comments": [{**SQL_COMMENT, "line": 13}]}
    model = ScriptedChatModel(script=[
        say("", call("save_review_draft", **again)),
        say("", call("reply_to_thread", comment_id="c1", body="아직 f-string 그대로예요.")),
        say("", call("stay_silent", reason="이미 지적함", evidence=["app/invoices.py 변경 없음"])),
        say("답했어요."),
    ])
    res = run_scenario(SC / "10_claimed_fix_not_resolved.json", out_dir=tmp_path, model=model)
    assert _kinds(res) == ["reply"] and res["decisions"][0]["action"] == "silent"
    assert "스레드 c1" in _record(res)["events"][0]["tool_calls"][0]["result"]


def test_fixed_thread_left_open_after_silence_is_forced(tmp_path):
    model = ScriptedChatModel(script=[
        say("", SILENT), say("", SILENT), say("보류했어요."),  # 되물어도 그냥 침묵
        say("", call("resolve_thread", comment_id="c1", reason="바인딩 적용", evidence=["app/invoices.py:12 @d4"])),
        say("닫았어요."),
    ])
    res = run_scenario(SC / "03_fixed_thread_resolved.json", out_dir=tmp_path, model=model)
    assert _kinds(res) == ["resolve"]
    assert ({"reply_to_thread", "resolve_thread"}, "any") in model.bound
