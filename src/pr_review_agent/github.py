"""실제 GitHub PR 소스. FixturePRSource 와 같은 인터페이스로 GitHub API를 읽고 쓴다.

에이전트가 쓴 코멘트에는 AGENT_MARKER 를 숨겨 두고, 그 표식이 있는 스레드만 '내 스레드'로 본다.
같은 계정으로 사람이 직접 단 코멘트는 건드리지 않기 위해서다.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .source import AGENT_AUTHOR

API = "https://api.github.com"
JSON = "application/vnd.github+json"
AGENT_MARKER = "<!-- pr-review-agent -->"

THREADS_QUERY = """
query($owner: String!, $repo: String!, $number: Int!) {
  viewer { login }
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      reviewThreads(first: 100) {
        nodes {
          id isResolved path line originalLine
          comments(first: 50) { nodes { databaseId body author { login } originalCommit { oid } } }
        }
      }
    }
  }
}
"""


def github_token() -> str:
    if token := os.environ.get("GITHUB_TOKEN"):
        return token
    try:
        return subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as e:
        raise RuntimeError("GITHUB_TOKEN 이 없고 `gh auth token` 도 실패했습니다. 토큰을 설정하세요.") from e


def parse_pr_ref(ref: str) -> tuple[str, str, int]:
    """'owner/repo#12' 또는 PR URL을 (owner, repo, number)로."""
    m = re.fullmatch(r"(?:https://github\.com/)?([\w.-]+)/([\w.-]+)(?:#|/pull/)(\d+)/?", ref.strip())
    if not m:
        raise ValueError(f"PR 형식은 owner/repo#번호 또는 PR URL 이어야 합니다: {ref}")
    return m[1], m[2], int(m[3])


def _number(text: str) -> str:
    return "\n".join(f"{i + 1:4d}| {line}" for i, line in enumerate(text.splitlines()))


def comment_body(body: str, suggestion: str | None = None, applicable: bool = True) -> str:
    fence = "suggestion" if applicable else ""
    label = "" if applicable else "\n\n수정 예시:"
    text = body + (f"{label}\n\n```{fence}\n{suggestion}\n```" if suggestion else "")
    return f"{text}\n\n{AGENT_MARKER}"


def fit_suggestion(c: dict[str, Any], file_lines: list[str]) -> tuple[int | None, int, bool]:
    """수정 제안이 대신할 범위 (start_line, line, 그대로 적용해도 되는지).

    GitHub 는 제안으로 범위를 통째로 바꾼다. 모델이 한 줄에 함수 전체를 제안하면 적용할 때 코드가 겹치므로,
    제안의 첫 줄과 마지막 줄이 파일의 같은 줄에 맞으면 범위를 넓히고, 맞지 않으면 적용 가능한 제안으로 올리지 않는다.
    """
    start, line, sug = c.get("start_line"), c["line"], c.get("suggestion")
    if not sug or (start and start < line) or len(sug.splitlines()) == 1:
        return (start if start and start < line else None), line, True
    first, last = sug.splitlines()[0].rstrip(), sug.splitlines()[-1].rstrip()
    if not first.strip() or not last.strip():  # 빈 줄은 어디에나 맞아 범위를 잘못 잡는다
        return None, line, False
    a = next((i for i in range(line, 0, -1) if file_lines[i - 1].rstrip() == first), None)
    b = next((i for i in range(line, len(file_lines) + 1) if file_lines[i - 1].rstrip() == last), None)
    if a is None or b is None:
        return None, line, False
    return (a if a < b else None), b, True


def _line_comment(c: dict[str, Any], file_lines: list[str]) -> dict[str, Any]:
    start, line, applicable = fit_suggestion(c, file_lines)
    out = {"path": c["path"], "line": line, "side": "RIGHT",
           "body": comment_body(c["body"], c.get("suggestion"), applicable)}
    if start:
        out.update(start_line=start, start_side="RIGHT")
    return out


class GitHubPRSource:
    def __init__(self, owner: str, repo: str, number: int, token: str | None = None):
        self.owner, self.repo, self.number = owner, repo, number
        self.token = token or github_token()
        self.outbox: list[dict[str, Any]] = []
        self.pr = self._rest("GET", f"/repos/{owner}/{repo}/pulls/{number}")
        # 이번 실행에서 diff 를 잡을 기준 커밋. 처음이면 PR base, 이후로는 마지막으로 처리한 head
        self.compare_base: str = self.pr["base"]["sha"]
        self._files: dict[tuple[str, str], str] = {}
        self._threads: list[dict[str, Any]] | None = None
        self._thread_nodes: dict[str, str] = {}

    # ---- HTTP -----------------------------------------------------
    def _request(self, method: str, url: str, body: Any = None, accept: str = JSON):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json",
        })
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode()
        return (json.loads(raw) if raw else None) if accept == JSON else raw

    def _rest(self, method: str, path: str, body: Any = None, accept: str = JSON):
        return self._request(method, API + path, body, accept)

    def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        res = self._request("POST", API + "/graphql", {"query": query, "variables": variables})
        if res.get("errors"):
            raise RuntimeError(f"GitHub GraphQL 오류: {res['errors']}")
        return res["data"]

    # ---- 읽기 -----------------------------------------------------
    @property
    def key(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}"

    @property
    def head_sha(self) -> str:
        return self.pr["head"]["sha"]

    def meta(self) -> dict[str, Any]:
        return {"key": self.key, "title": self.pr["title"], "author": self.pr["user"]["login"]}

    def diff(self, head_sha: str) -> str:
        base = self.compare_base
        try:
            text = self._rest("GET", f"/repos/{self.owner}/{self.repo}/compare/{base}...{head_sha}",
                              accept="application/vnd.github.diff")
        except urllib.error.HTTPError as e:
            return f"(base {base} -> head {head_sha} diff 를 가져오지 못했습니다: HTTP {e.code})"
        return f"base {base} -> head {head_sha}\n{text}"

    def file_at(self, path: str, sha: str) -> str:
        if (path, sha) not in self._files:
            try:
                text = self._rest("GET", f"/repos/{self.owner}/{self.repo}/contents/{urllib.parse.quote(path)}"
                                  f"?ref={sha}", accept="application/vnd.github.raw")
                self._files[(path, sha)] = _number(text)
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                self._files[(path, sha)] = f"({sha} 에 {path} 파일이 없습니다)"
        return self._files[(path, sha)]

    def _lines(self, path: str, sha: str) -> list[str]:
        """file_at 이 붙인 라인 번호를 뗀 원문 줄."""
        return [ln.split("| ", 1)[1] if "| " in ln else "" for ln in self.file_at(path, sha).splitlines()]

    def review_history(self) -> list[dict[str, Any]]:
        if self._threads is None:
            data = self._graphql(THREADS_QUERY, {"owner": self.owner, "repo": self.repo, "number": self.number})
            viewer = data["viewer"]["login"]
            nodes = data["repository"]["pullRequest"]["reviewThreads"]["nodes"]
            self._threads = [t for t in (self._thread(n, viewer) for n in nodes) if t]
        return self._threads

    def _thread(self, node: dict[str, Any], viewer: str) -> dict[str, Any] | None:
        comments = node["comments"]["nodes"]
        if not comments:
            return None
        root = comments[0]

        def who(c: dict[str, Any]) -> str:
            login = (c.get("author") or {}).get("login", "ghost")
            return AGENT_AUTHOR if login == viewer and AGENT_MARKER in c["body"] else login

        comment_id = str(root["databaseId"])
        self._thread_nodes[comment_id] = node["id"]
        return {
            "id": comment_id, "path": node["path"], "line": node["line"] or node["originalLine"],
            "sha": (root.get("originalCommit") or {}).get("oid"), "author": who(root),
            "body": root["body"].replace(AGENT_MARKER, "").strip(),
            "status": "resolved" if node["isResolved"] else "open",
            "replies": [{"id": str(c["databaseId"]), "author": who(c), "body": c["body"].replace(AGENT_MARKER, "").strip()}
                        for c in comments[1:]],
        }

    def thread(self, comment_id: str) -> dict[str, Any] | None:
        return next((t for t in self.review_history() if t["id"] == comment_id), None)

    # ---- 쓰기 -----------------------------------------------------
    def post_review(self, review: dict[str, Any]) -> str:
        comments = review.get("comments", [])
        payload = {
            "commit_id": review.get("head_sha") or self.head_sha,
            "event": review.get("verdict", "COMMENT"),
            "body": comment_body(review.get("summary", "")),
            "comments": [_line_comment(c, self._lines(c["path"], review.get("head_sha") or self.head_sha))
                         for c in comments],
        }
        folded = "\n".join(f"- `{c['path']}:{c['line']}` {c['body']}" for c in comments)
        # 422 가 오면 차례로 물러선다: 자기 PR 이면 REQUEST_CHANGES 를 못 걸고, diff 밖의 줄이면 라인 코멘트를 못 단다
        attempts = [payload, {**payload, "event": "COMMENT"},
                    {"commit_id": payload["commit_id"], "event": "COMMENT",
                     "body": comment_body(f"{review.get('summary', '')}\n\n{folded}")}]
        for payload in attempts:
            try:
                res = self._rest("POST", f"/repos/{self.owner}/{self.repo}/pulls/{self.number}/reviews", payload)
                break
            except urllib.error.HTTPError as e:
                if e.code != 422 or payload is attempts[-1]:
                    raise
        self._threads = None
        self.outbox.append({"kind": "review", **review, "url": res.get("html_url"), "event": payload["event"]})
        return res.get("html_url") or f"review#{res.get('id')}"

    def reply(self, comment_id: str, body: str) -> str:
        res = self._rest("POST", f"/repos/{self.owner}/{self.repo}/pulls/{self.number}/comments/{comment_id}/replies",
                         {"body": comment_body(body)})
        self._threads = None
        self.outbox.append({"kind": "reply", "in_reply_to": comment_id, "body": body, "url": res.get("html_url")})
        return res.get("html_url") or f"reply#{res.get('id')}"

    def resolve(self, comment_id: str, sha: str | None) -> str:
        self.review_history()
        self._graphql("mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { isResolved } } }",
                      {"id": self._thread_nodes[comment_id]})
        self._threads = None
        self.outbox.append({"kind": "resolve", "comment_id": comment_id, "sha": sha})
        return f"resolved {comment_id}"


def next_event(source: GitHubPRSource, pr_state: dict[str, Any]) -> dict[str, Any] | None:
    """마지막 실행 이후 새로 생긴 것을 이벤트 하나로 만든다. 새 커밋이 먼저, 없으면 내 스레드의 새 답글."""
    if source.head_sha != pr_state["last_head_sha"]:
        return {"id": f"push-{source.head_sha}", "type": "push", "head_sha": source.head_sha, "pusher": source.meta()["author"]}
    for t in source.review_history():
        if t["author"] != AGENT_AUTHOR or t["status"] != "open":
            continue
        for r in t["replies"]:
            if r["author"] != AGENT_AUTHOR and f"comment-{r['id']}" not in pr_state["processed_events"]:
                return {"id": f"comment-{r['id']}", "type": "comment", "head_sha": source.head_sha, "author": r["author"],
                        "comment": {"path": t["path"], "line": t["line"], "in_reply_to": t["id"], "body": r["body"]}}
    return None
