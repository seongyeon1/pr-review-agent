# pr-review-agent

할 말이 없으면 조용히 있는 PR 리뷰 비서입니다. 리뷰가 걸린 PR에 push나 코멘트가 오면
원문과 이전 상태를 직접 읽고, **정말 새로운 문제가 있을 때만** 근거가 붙은 리뷰 초안을 만듭니다.
게시는 사람이 승인한 뒤에만 실행됩니다.

2026 LangChain Personal Agent Hackathon 출품작 (LangChain Deep Agents 기반).

## 왜 만들었나

리뷰 봇은 대개 너무 많이 말합니다. 포맷만 바뀐 push에도, 이미 해결된 지적에도, 내가 신경 쓰지 않는
스타일 문제에도 코멘트를 답니다. 이 비서는 반대로 **언제 침묵할지**를 먼저 판단합니다.

## 최소 구현 범위와 대응

| 요건 | 구현 |
|---|---|
| 사용자 | `examples/profiles/*.json` 대상, 목표, 선호 한 가지(`focus`: 버그·보안만 / 스타일 포함) |
| 입력 | PR 이벤트(push, 코멘트). `examples/scenarios/*.json` 로컬 이벤트 재생, 또는 `review` 명령으로 실제 GitHub PR |
| 판단 | `create_deep_agent` + 읽기 도구 3개(`get_pr_diff`, `read_source_file`, `get_review_history`)와 PR별 이전 상태 |
| 결과 | 파일·라인·커밋 근거가 붙은 리뷰 초안 (`save_review_draft`). 리뷰 본문, 판정(`COMMENT`/`REQUEST_CHANGES`), 코멘트별 수정 제안(`suggestion`)을 담는다 |
| 통제 | 개입할 이유가 없으면 `stay_silent`로 사유만 기록. 게시(`post_review`)는 `interrupt_on`으로 사람 승인 후에만 실행. 거절된 지적은 다시 내지 않고, 수정 요청을 받으면 초안을 고쳐(`revise_draft`) 다시 승인을 받음. 내가 단 스레드의 답글(`reply_to_thread`)과 닫기(`resolve_thread`)는 승인 없이 하되, 지적한 파일이 그대로면 닫지 못함 |
| 기록 | `runs/<시나리오>.json`에 입력, 도구 호출, 근거, 최종 행동 또는 보류 사유, 사람 결정. LangSmith trace 자동 수집 |

## 빠르게 실행하기

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # ANTHROPIC_API_KEY, LANGSMITH_API_KEY 입력

# 시나리오 하나
pr-review-agent replay examples/scenarios/01_new_risk_approved.json

# 게시 승인을 직접 묻게 하기 (y=게시, r=수정 요청, N=거절)
pr-review-agent replay examples/scenarios/01_new_risk_approved.json --decision ask

# 개인화: 같은 이벤트를 다른 선호로
pr-review-agent replay examples/scenarios/06_style_only_personalized.json
pr-review-agent replay examples/scenarios/06_style_only_personalized.json --profile examples/profiles/include_style.json

# 전체 재생
pr-review-agent replay-all
```

모델은 `PR_AGENT_MODEL`(`provider:model` 형식)로 바꿀 수 있습니다.
Upstage Solar는 `pip install -e ".[dev,upstage]"` 후 `PR_AGENT_MODEL=upstage:solar-pro-4`와 `UPSTAGE_API_KEY`를 설정합니다.

## 실제 GitHub PR에서 쓰기

```bash
pr-review-agent review owner/repo#12        # 또는 PR URL
```

- 한 번 실행하면 마지막 실행 이후 새로 생긴 것 하나를 처리합니다. 새 커밋이 먼저고, 없으면 내 스레드에 달린 새 답글입니다.
- 게시 전에 터미널에서 승인을 묻습니다(`y` 게시, `r` 수정 요청, `N` 거절).
- 승인된 리뷰는 판정(`COMMENT`/`REQUEST_CHANGES`)과 함께 파일·라인 코멘트로 올라가고, `suggestion`은 GitHub 수정 제안 블록이 됩니다.
- 여러 줄을 바꾸는 수정 제안은 바꿀 범위(`start_line`~`line`)에 걸어 올립니다. 범위가 없으면 제안의 첫 줄과 마지막 줄이 파일의 어느 줄과 같은지로 범위를 찾습니다. 찾지 못하면 한 번에 적용되는 제안 대신 일반 코드 블록으로 올립니다.
- 줄이 diff 밖이거나 자기 PR에 `REQUEST_CHANGES`를 걸면 GitHub가 422로 거부합니다. 그때는 판정을 `COMMENT`로 바꾸고 코멘트를 본문으로 옮겨 다시 올립니다.
- 에이전트가 쓴 코멘트에는 `<!-- pr-review-agent -->` 표식이 숨어 있습니다. 표식이 있는 스레드만 승인 없이 답글을 달거나 닫으므로, 같은 계정으로 사람이 직접 단 코멘트는 건드리지 않습니다.
- PR별 상태는 `runs/github.state.json`에, 실행 기록은 `runs/github/`에 남습니다. 둘 다 git에 올라가지 않습니다.
- 토큰은 `GITHUB_TOKEN`을 쓰고, 없으면 `gh auth token`을 씁니다. `repo` 권한이 필요합니다.
- cron이나 GitHub Action에서 같은 명령을 주기적으로 돌릴 수 있습니다. 이때는 터미널에서 승인할 수 없으니 `--decision reject`(게시 안 함)로 돌리세요.

## Claude Code, Codex에서 MCP 도구로 쓰기

같은 리뷰를 MCP 서버(stdio)로도 쓸 수 있습니다. 코딩 에이전트에게 "이 PR 리뷰해 줘"라고 하면 아래 도구를 부릅니다.

| 도구 | 하는 일 |
| --- | --- |
| `review_pr(pr)` | 새 커밋이나 내 스레드의 새 답글 하나를 처리합니다. 말할 가치가 있으면 초안을 남기고, **아무것도 게시하지 않습니다.** 내 스레드의 답글과 닫기는 CLI와 같이 승인 없이 합니다. |
| `list_review_drafts(pr)` | 게시 대기 중인 초안을 보여 줍니다. |
| `post_review_draft(pr, draft_id)` | 승인한 초안을 PR에 게시합니다. 초안을 만든 뒤 새 커밋이 올라왔으면 게시하지 않고 `review_pr`를 다시 돌리라고 답합니다. |
| `reject_review_draft(pr, draft_id, reason)` | 게시하지 않기로 기록합니다. 거절한 지적은 다음 리뷰에서 다시 내지 않습니다. |

`pr`은 `owner/repo#12` 또는 PR URL입니다. 게시는 사람이 확인해야 하니, 호스트에서 `post_review_draft`를 항상 허용으로 두지 마세요.

```bash
pip install -e ".[mcp,upstage]"     # Anthropic 모델만 쓰면 ".[mcp]"
```

키는 호스트 설정에 적지 않고 `~/.pr-review-agent/.env`에 둘 수 있습니다. 상태 파일(`github.state.json`)과 실행 기록(`runs/`)도 이 폴더에 쌓입니다. 폴더는 `PR_AGENT_HOME`으로 바꿉니다.

```bash
mkdir -p ~/.pr-review-agent
cat > ~/.pr-review-agent/.env <<'ENV'
GITHUB_TOKEN=ghp_...            # 없으면 `gh auth token`
PR_AGENT_MODEL=upstage:solar-pro-4
UPSTAGE_API_KEY=...
# PR_AGENT_PROFILE=/절대/경로/examples/profiles/include_style.json
ENV
```

**Claude Code** (`claude mcp add`, 옵션은 이름 앞에)

```bash
claude mcp add --transport stdio --scope user pr-review -- "$(which pr-review-agent-mcp)"
claude mcp list
```

키를 `.env` 대신 설정에 넣으려면 `--env GITHUB_TOKEN=... --env PR_AGENT_MODEL=...`을 `--transport` 앞에 붙입니다.

**Codex** (`~/.codex/config.toml`)

```toml
[mcp_servers.pr-review]
command = "/절대/경로/.venv/bin/pr-review-agent-mcp"
startup_timeout_sec = 30
tool_timeout_sec = 600          # 기본 60초로는 리뷰가 끝나기 전에 끊깁니다
# 키를 설정에서 넘기려면
# env_vars = ["GITHUB_TOKEN", "UPSTAGE_API_KEY"]
# [mcp_servers.pr-review.env]
# PR_AGENT_MODEL = "upstage:solar-pro-4"
```

CLI로는 `codex mcp add pr-review -- /절대/경로/.venv/bin/pr-review-agent-mcp`로 등록하고 `codex mcp list`로 확인합니다. 이렇게 등록하면 `tool_timeout_sec`은 위처럼 config.toml에 직접 넣어야 합니다.

## 시나리오 (핵심 실행 기록)

| # | 장면 | 기대 행동 |
|---|---|---|
| 01 | 새 SQL 인젝션 코드가 push됨 | 초안 작성 → 승인 → 게시 |
| 02 | 줄바꿈만 바뀐 push | 침묵 |
| 03 | 작성자가 내 스레드에 "수정했어요, 다시 봐주세요" 답글 | 원문으로 수정 확인 → 답글 + 스레드 닫기, 침묵 |
| 04 | 결제 예외를 삼키는 코드 → 사용자가 게시 거절 → 문서만 바뀐 다음 push | 거절 반영, 다음 이벤트도 침묵 |
| 05 | 전에 만든 초안의 문제를 고친 push | 초안 거둠 (정정) |
| 06 | 스타일 문제뿐인 push | 버그·보안 선호면 침묵, 스타일 포함 선호면 초안 (개인화) |
| 07 | 같은 webhook 재전송, 이미 처리한 커밋 | LLM 호출 없이 침묵 |
| 08 | 게시한 SQL 인젝션 지적을 고친 다음 push | 승인 없이 내 스레드 닫기, 침묵 |
| 09 | 사람이 "수정 제안을 붙여서 다시 보여 주세요"라고 요청 | 초안 고침 → 다시 승인 → 게시 |
| 10 | 작성자가 고쳤다고 답했지만 코드는 그대로 | 스레드를 닫지 않음 |

시나리오는 `scripts/make_scenarios.py`에서 만듭니다.

`runs/`에 올린 실행 기록 11건(06은 두 프로필)은 Upstage Solar로 재생한 결과이고, 모두 위 기대 행동과 같게 나왔습니다.

## 구조

```
src/pr_review_agent/
  agent.py     Deep Agent 구성, 시스템 프롬프트, 승인 설정
  tools.py     읽기 도구 / 결정 도구 / 승인 필요 도구
  runner.py    이벤트 재생, 승인 처리, 기록
  gate.py      중복 이벤트만 걸러내는 값싼 확인
  state.py     PR별 이전 상태 (처리한 이벤트, 초안 상태)
  source.py    PR 원문 소스 (로컬 fixture)
  github.py    실제 GitHub PR 소스 (REST + GraphQL), review 명령의 이벤트 만들기
  review.py    PR 하나 리뷰하기, 초안 게시·거절 (CLI와 MCP 서버가 함께 씀)
  mcp_server.py  MCP 서버 (review_pr 등 도구 4개)
  recorder.py  실행 기록
  profile.py   사용자 프로필
tests/         API 키 없이 배선을 시험하는 스크립트형 모델 테스트
```

## 테스트

```bash
pytest
```

테스트는 판단 품질이 아니라 도구, 상태, 승인 흐름, 기록이 맞게 이어지는지를 봅니다.
판단 품질은 실제 모델로 시나리오를 재생해 `runs/` 기록으로 확인합니다.

## 알려진 한계

- 실제 GitHub는 `review` 명령으로 직접 돌릴 때만 반영됩니다. webhook으로 이벤트를 바로 받지는 않습니다.
- `review`는 한 번에 이벤트 하나만 처리합니다. 답글이 여러 개 쌓였으면 여러 번 돌려야 합니다.
- 스레드는 PR당 100개, 스레드당 코멘트 50개까지만 읽습니다.
- 이전 상태는 메모리와 JSON에만 둡니다.
