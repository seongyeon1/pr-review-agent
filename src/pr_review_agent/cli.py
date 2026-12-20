"""명령줄 실행.

  pr-review-agent replay examples/scenarios/01_new_risk.json
  pr-review-agent replay examples/scenarios/06_style_only.json --profile examples/profiles/include_style.json
  pr-review-agent replay-all
"""

from __future__ import annotations

import argparse
from pathlib import Path

from dotenv import load_dotenv

from .github import GitHubPRSource, next_event, parse_pr_ref
from .profile import load_profile
from .recorder import RunRecorder
from .runner import run_events, run_scenario, scenario_decider
from .state import StateStore


def _summary(res: dict) -> str:
    lines = [f"[{res['name']}] 기록: {res['record_path']}"]
    for d in res["decisions"]:
        extra = f" ({d['draft_id']})" if d.get("draft_id") else ""
        lines.append(f"  - {d['action']}{extra}: {d['reason']}")
    kinds = {"review": "리뷰 게시", "reply": "답글", "resolve": "스레드 닫음"}
    for kind, label in kinds.items():
        if n := sum(1 for o in res["outbox"] if o["kind"] == kind):
            lines.append(f"  {label}: {n}건")
    return "\n".join(lines)


def run_review(args: argparse.Namespace) -> None:
    """실제 GitHub PR 하나에서 마지막 실행 이후 새로 생긴 이벤트 하나를 처리한다."""
    owner, repo, number = parse_pr_ref(args.pr)
    source = GitHubPRSource(owner, repo, number)
    state = StateStore.load(args.state)
    pr_state = state.pr(source.key)
    if pr_state["last_head_sha"]:
        source.compare_base = pr_state["last_head_sha"]
    event = next_event(source, pr_state)
    if event is None:
        print(f"[{source.key}] 새 커밋이나 내 스레드의 새 답글이 없습니다.")
        return
    profile = load_profile(args.profile)
    name = f"{owner}_{repo}_{number}_{event['id']}"
    try:
        res = run_events(name, [event], source, state, RunRecorder(name, profile.to_dict()), profile,
                         scenario_decider(args.decision), args.out, args.model)
    finally:
        state.save()  # 중간에 실패해도 그때까지 만든 초안·처리 기록은 남긴다
    print(_summary(res))
    for o in res["outbox"]:
        if o.get("url"):
            print(f"  {o['kind']}: {o['url']}")


def main(argv: list[str] | None = None) -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="pr-review-agent")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common() -> argparse.ArgumentParser:
        # 서브커맨드마다 새로 만든다. parents 로 같은 parser 를 나눠 쓰면 옵션 객체도 공유돼,
        # review 의 set_defaults 가 replay 기본값까지 바꾼다.
        c = argparse.ArgumentParser(add_help=False)
        c.add_argument("--decision", choices=["scenario", "ask", "approve", "reject"], default="scenario",
                       help="게시 승인 요청에 답하는 방법 (기본: 시나리오에 적힌 결정 재생)")
        c.add_argument("--profile", help="사용자 프로필 JSON 경로 (개인화 시연)")
        c.add_argument("--out", default="runs", help="실행 기록을 쓸 폴더")
        c.add_argument("--model", help="provider:model (기본: PR_AGENT_MODEL 또는 anthropic 기본값)")
        return c

    p1 = sub.add_parser("replay", parents=[common()], help="시나리오 하나 재생")
    p1.add_argument("scenario")

    p2 = sub.add_parser("replay-all", parents=[common()], help="examples/scenarios 전체 재생")
    p2.add_argument("--dir", default="examples/scenarios")

    p3 = sub.add_parser("review", parents=[common()], help="실제 GitHub PR 하나를 확인 (새 커밋 또는 내 스레드의 새 답글)")
    p3.add_argument("pr", help="owner/repo#번호 또는 PR URL")
    p3.add_argument("--state", default="runs/github.state.json", help="PR별 이전 상태를 저장할 파일")
    p3.set_defaults(decision="ask", out="runs/github")

    args = parser.parse_args(argv)
    if args.cmd == "review":
        if args.decision == "scenario":
            parser.error("review 에서는 --decision 으로 ask, approve, reject 중 하나를 씁니다")
        run_review(args)
    elif args.cmd == "replay":
        print(_summary(run_scenario(args.scenario, args.decision, args.profile, args.out, args.model)))
    else:
        for path in sorted(Path(args.dir).glob("*.json")):
            print(_summary(run_scenario(path, args.decision, args.profile, args.out, args.model)))


if __name__ == "__main__":
    main()
