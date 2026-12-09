#!/usr/bin/env python3
"""Codex 코드 리뷰 세팅 도우미.

GitHub 저장소에 Codex 리뷰를 붙이는 데 필요한 일 중 자동으로 할 수 있는 것을 한 번에 한다.

- 계정·권한·저장소 확인
- 동의가 필요한 두 화면(ChatGPT 코드 리뷰 설정, Codex GitHub 앱 설치)을 열어 줌
- 리뷰 기준(AGENTS.md), PR 본문 틀, PR마다 도는 CI를 PR 하나로 추가(기존 파일은 덮어쓰지 않음)
- 그 PR에 `@codex review`를 요청하고 봇의 응답을 기다려 연결을 확인
- 원하면 기본 브랜치에 필수 검사(브랜치 보호)를 건다

필요한 것: Python 3.9 이상, 로그인한 GitHub CLI(gh). 외부 패키지는 쓰지 않는다.
로컬 작업 폴더는 건드리지 않고 모든 변경을 GitHub API로 새 브랜치에 올린다.
"""

from __future__ import annotations

import argparse
import base64
import json
import shutil
import subprocess
import sys
import time
import webbrowser
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

VERSION = "0.1.0"

CODEX_CLOUD_SETTINGS = "https://chatgpt.com/codex/cloud/settings/general"
CODEX_REVIEW_SETTINGS = "https://chatgpt.com/settings/code-review"
CODEX_APP_INSTALL = "https://github.com/apps/chatgpt-codex-connector/installations/new"
CODEX_BOT_PREFIX = "chatgpt-codex-connector"
GUIDE_URL = "https://findex-six.vercel.app/ko/notes/codex-review-guide"

RULES_HEADING = "## Code Review Rules"
SETUP_BRANCH = "codex-review-setup"
CI_PATH = ".github/workflows/codex-review-ci.yml"
CI_JOB = "check"
PR_TEMPLATE_PATH = ".github/pull_request_template.md"
PR_TEMPLATE_CANDIDATES = [
    ".github/pull_request_template.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
    "pull_request_template.md",
    "PULL_REQUEST_TEMPLATE.md",
    "docs/pull_request_template.md",
    "docs/PULL_REQUEST_TEMPLATE.md",
    ".github/PULL_REQUEST_TEMPLATE",
]
NODE_SCRIPTS = ["typecheck", "lint", "test", "build"]


# ---------------------------------------------------------------------------
# 출력
# ---------------------------------------------------------------------------


def say(text: str = "") -> None:
    print(text, flush=True)


def step(title: str) -> None:
    say()
    say(f"== {title}")


def ok(text: str) -> None:
    say(f"  [완료] {text}")


def skip(text: str) -> None:
    say(f"  [건너뜀] {text}")


def warn(text: str) -> None:
    say(f"  [주의] {text}")


def fail(text: str) -> None:
    say(f"  [문제] {text}")


class SetupError(Exception):
    """사용자에게 이유와 해결 방법을 보여 주고 멈춰야 하는 오류."""


# ---------------------------------------------------------------------------
# GitHub CLI 호출
# ---------------------------------------------------------------------------


class GhError(Exception):
    def __init__(self, args: Sequence[str], status: Optional[int], message: str):
        super().__init__(message)
        self.args_list = list(args)
        self.status = status
        self.message = message


Runner = Callable[[List[str], Optional[str]], "subprocess.CompletedProcess[str]"]


def _default_runner(args: List[str], stdin: Optional[str]) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        args, input=stdin, capture_output=True, text=True, encoding="utf-8", check=False
    )


class Gh:
    """gh 호출을 한곳에 모은다. dry_run이면 읽기만 실제로 하고 쓰기는 출력만 한다."""

    def __init__(self, dry_run: bool = False, runner: Optional[Runner] = None):
        self.dry_run = dry_run
        self.runner = runner or _default_runner

    def run(self, args: List[str], stdin: Optional[str] = None) -> str:
        proc = self.runner(["gh", *args], stdin)
        if proc.returncode != 0:
            raise GhError(args, _http_status(proc.stderr), (proc.stderr or proc.stdout).strip())
        return proc.stdout

    def api(self, path: str, method: str = "GET", body: Optional[Dict[str, Any]] = None) -> Any:
        if method != "GET" and self.dry_run:
            summary = ", ".join(f"{k}={_short(v)}" for k, v in (body or {}).items())
            say(f"  [미리보기] {method} {path}" + (f" ({summary})" if summary else ""))
            return {}
        args = ["api", "-H", "Accept: application/vnd.github+json", "-X", method, path]
        if body is not None:
            args += ["--input", "-"]
        out = self.run(args, json.dumps(body) if body is not None else None)
        return json.loads(out) if out.strip() else {}

    def token_scopes(self) -> Optional[set]:
        """클래식 OAuth 토큰의 권한 범위. 범위를 알려 주지 않는 토큰(fine-grained 등)이면 None."""
        try:
            out = self.run(["api", "-i", "user"])
        except GhError:
            return None
        for line in out.splitlines():
            if line.lower().startswith("x-oauth-scopes:"):
                return {p.strip() for p in line.split(":", 1)[1].split(",") if p.strip()}
            if not line.strip():
                break
        return None

    def get_or_none(self, path: str) -> Any:
        try:
            return self.api(path)
        except GhError as e:
            if e.status == 404:
                return None
            raise


def _http_status(stderr: str) -> Optional[int]:
    marker = "(HTTP "
    i = (stderr or "").rfind(marker)
    if i < 0:
        return None
    digits = stderr[i + len(marker) : i + len(marker) + 3]
    return int(digits) if digits.isdigit() else None


def _short(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= 40 else text[:37] + "..."


# ---------------------------------------------------------------------------
# 저장소 확인
# ---------------------------------------------------------------------------


@dataclass
class RepoInfo:
    full_name: str
    default_branch: str
    private: bool
    can_push: bool
    is_admin: bool
    html_url: str
    login: str


def resolve_repo(gh: Gh, repo: Optional[str]) -> str:
    if repo:
        return repo
    try:
        out = gh.run(["repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"]).strip()
    except GhError as e:
        raise SetupError(
            "저장소를 알 수 없습니다. 저장소 폴더 안에서 실행하거나 --repo 소유자/이름 으로 지정하세요.\n"
            f"  gh 메시지: {e.message}"
        ) from e
    if not out:
        raise SetupError("저장소를 알 수 없습니다. --repo 소유자/이름 으로 지정하세요.")
    return out


def check_environment(gh: Gh, repo: Optional[str]) -> RepoInfo:
    step("1/6 환경 확인")
    if shutil.which("gh") is None and gh.runner is _default_runner:
        raise SetupError(
            "GitHub CLI(gh)가 없습니다. https://cli.github.com 에서 설치한 뒤 `gh auth login`을 실행하세요."
        )
    try:
        login = gh.api("user").get("login", "")
    except GhError as e:
        raise SetupError(
            "gh가 GitHub에 로그인되어 있지 않습니다. `gh auth login`을 실행하세요.\n"
            f"  gh 메시지: {e.message}"
        ) from e
    ok(f"gh 로그인 계정: {login}")

    full_name = resolve_repo(gh, repo)
    data = gh.get_or_none(f"repos/{full_name}")
    if data is None:
        raise SetupError(f"{full_name} 저장소를 찾을 수 없거나 이 계정으로 볼 수 없습니다.")
    perms = data.get("permissions") or {}
    info = RepoInfo(
        full_name=data.get("full_name", full_name),
        default_branch=data.get("default_branch", "main"),
        private=bool(data.get("private")),
        can_push=bool(perms.get("push") or perms.get("admin")),
        is_admin=bool(perms.get("admin")),
        html_url=data.get("html_url", f"https://github.com/{full_name}"),
        login=login,
    )
    ok(f"저장소: {info.full_name} (기본 브랜치 {info.default_branch}, {'비공개' if info.private else '공개'})")
    if not info.can_push:
        raise SetupError(
            "이 계정은 저장소에 push 권한이 없습니다. Codex 리뷰를 켜려면 push 또는 admin 권한이 필요합니다."
        )
    ok("push 권한 있음" + (" (admin)" if info.is_admin else ""))
    if data.get("fork"):
        warn("포크 저장소입니다. 원본 저장소에 리뷰를 붙이려면 --repo로 원본을 지정하세요.")
    return info


# ---------------------------------------------------------------------------
# 동의 화면
# ---------------------------------------------------------------------------


def consent_pages(open_browser: bool, assume_yes: bool, dry_run: bool = False) -> None:
    step("2/6 Codex 연결(직접 동의해야 하는 단계)")
    say("  아래 두 화면은 본인 계정의 동의가 필요해 자동으로 할 수 없습니다.")
    say(f"  1) Codex GitHub 앱 설치: 리뷰할 저장소를 접근 목록에 넣습니다.\n     {CODEX_APP_INSTALL}")
    say(
        "  2) ChatGPT 코드 리뷰 설정: 저장소를 선택하고 Review code를 켭니다(자동 리뷰를 원하면 Automatic review도).\n"
        f"     {CODEX_REVIEW_SETTINGS}"
    )
    say(f"     GitHub 연결이 처음이면 먼저: {CODEX_CLOUD_SETTINGS}")
    say("  ChatGPT Plus·Pro·Business·Enterprise/Edu 요금제에서 쓸 수 있습니다.")
    if open_browser:
        for url in (CODEX_APP_INSTALL, CODEX_REVIEW_SETTINGS):
            try:
                webbrowser.open(url)
            except Exception:  # 브라우저가 없는 환경(서버·컨테이너)
                pass
    if dry_run:
        skip("미리보기라 기다리지 않고 진행합니다.")
        return
    if assume_yes:
        skip("--yes: 두 화면을 이미 마쳤다고 보고 진행합니다.")
        return
    input("  두 화면을 마쳤으면 Enter를 누르세요(이미 했다면 바로 Enter). ")


# ---------------------------------------------------------------------------
# 추가할 파일 계획
# ---------------------------------------------------------------------------


@dataclass
class FileChange:
    path: str
    content: str
    reason: str
    base_sha: Optional[str] = None  # 기존 파일을 고칠 때 그 파일의 blob SHA


@dataclass
class Plan:
    changes: List[FileChange] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    check_commands: List[str] = field(default_factory=list)
    adds_ci: bool = False
    has_pr_ci: bool = False


def read_file(gh: Gh, repo: str, path: str, ref: str) -> Optional[Dict[str, Any]]:
    data = gh.get_or_none(f"repos/{repo}/contents/{path}?ref={ref}")
    if not data or isinstance(data, list) or data.get("type") != "file":
        return None
    raw = base64.b64decode(data.get("content", "")).decode("utf-8", errors="replace")
    return {"text": raw, "sha": data.get("sha")}


def list_dir(gh: Gh, repo: str, path: str, ref: str) -> List[Dict[str, Any]]:
    data = gh.get_or_none(f"repos/{repo}/contents/{path}?ref={ref}")
    return data if isinstance(data, list) else []


def detect_node(gh: Gh, repo: str, ref: str, root_names: set) -> Optional[Dict[str, Any]]:
    if "package.json" not in root_names:
        return None
    pkg_file = read_file(gh, repo, "package.json", ref)
    try:
        pkg = json.loads(pkg_file["text"]) if pkg_file else {}
    except ValueError:
        pkg = {}
    scripts = [s for s in NODE_SCRIPTS if s in (pkg.get("scripts") or {})]
    if "pnpm-lock.yaml" in root_names:
        pm = "pnpm"
    elif "yarn.lock" in root_names:
        pm = "yarn"
    else:
        pm = "npm"
    node_version_file = next((n for n in (".nvmrc", ".node-version") if n in root_names), None)
    return {
        "pm": pm,
        "scripts": scripts,
        "has_lock": any(n in root_names for n in ("pnpm-lock.yaml", "yarn.lock", "package-lock.json")),
        "package_manager_field": bool(pkg.get("packageManager")),
        "node_version_file": node_version_file,
    }


def node_commands(node: Dict[str, Any]) -> List[str]:
    run = {"pnpm": "pnpm", "yarn": "yarn", "npm": "npm run"}[node["pm"]]
    return [f"{run} {s}" for s in node["scripts"]]


def node_workflow(node: Dict[str, Any], branch: str = "main") -> str:
    pm = node["pm"]
    lines = [
        "# Codex 리뷰 세팅 도우미가 만든 PR 검사. 저장소에 맞게 고쳐 쓴다.",
        "# 봇은 테스트·빌드를 대신하지 않으므로 이 검사가 병합 조건이 된다.",
        "name: Codex review CI",
        "on:",
        "  pull_request:",
        "  push:",
        f"    branches: [{branch}]",
        "permissions:",
        "  contents: read",
        "jobs:",
        f"  {CI_JOB}:",
        "    runs-on: ubuntu-latest",
        "    steps:",
        "      - uses: actions/checkout@v4",
    ]
    if pm == "pnpm":
        lines.append("      - uses: pnpm/action-setup@v4")
        if not node["package_manager_field"]:
            # package.json에 packageManager가 없으면 버전을 직접 줘야 한다
            lines += ["        with:", "          version: latest"]
    lines.append("      - uses: actions/setup-node@v4")
    lines.append("        with:")
    if node["node_version_file"]:
        lines.append(f"          node-version-file: {node['node_version_file']}")
    else:
        lines.append("          node-version: lts/*")
    if node["has_lock"]:
        lines.append(f"          cache: {pm}")
    locked = node["has_lock"]
    install = {
        "pnpm": "pnpm install --frozen-lockfile" if locked else "pnpm install",
        "yarn": "yarn install --frozen-lockfile" if locked else "yarn install",
        "npm": "npm ci" if locked else "npm install",
    }[pm]
    lines.append(f"      - run: {install}")
    for cmd in node_commands(node):
        lines.append(f"      - run: {cmd}")
    return "\n".join(lines) + "\n"


def python_workflow(requirements: bool, branch: str = "main") -> str:
    install = "pip install -r requirements.txt pytest" if requirements else "pip install -e . pytest"
    return "\n".join(
        [
            "# Codex 리뷰 세팅 도우미가 만든 PR 검사. 저장소에 맞게 고쳐 쓴다.",
            "# 봇은 테스트·빌드를 대신하지 않으므로 이 검사가 병합 조건이 된다.",
            "name: Codex review CI",
            "on:",
            "  pull_request:",
            "  push:",
            f"    branches: [{branch}]",
            "permissions:",
            "  contents: read",
            "jobs:",
            f"  {CI_JOB}:",
            "    runs-on: ubuntu-latest",
            "    steps:",
            "      - uses: actions/checkout@v4",
            "      - uses: actions/setup-python@v5",
            "        with:",
            "          python-version: '3.x'",
            f"      - run: {install}",
            "      - run: pytest",
        ]
    ) + "\n"


def rules_section(check_commands: Sequence[str], review_cap: int) -> str:
    commands = (
        "\n".join(f"  - `{c}`" for c in check_commands)
        if check_commands
        else "  - (이 저장소의 검사 명령을 적는다)"
    )
    return f"""{RULES_HEADING}

Codex 리뷰 봇과 구현 에이전트가 PR을 검토할 때 함께 보는 기준이다. 저장소에 맞게 고쳐 쓴다.

### 확인할 것

- PR 본문에 무엇을 왜 바꿨는지와 검증 방법이 있는가
- 본문의 "검증" 칸에 적은 주장이 실제 diff·검사 결과와 맞는가. "한정·미확인"에 적지 않은 미검증 주장은 지적한다
- 요청 범위 밖의 변경(관련 없는 리팩터링, 전체 포맷 변경, 이유 없는 의존성 추가)이 섞이지 않았는가
- 비밀값·토큰·개인정보가 코드·설정·로그에 들어가지 않았는가
- 핵심 로직을 바꿨는데 테스트가 없거나 기존 테스트를 약하게 고치지 않았는가
- PR마다 도는 검사:
{commands}

### 지적하지 않을 것

- 이미 정한 제품 방향과 기획
- 포매터·린터가 처리하는 스타일 차이

### 리뷰 횟수 상한

- 한 PR에서 `@codex review` 요청은 {review_cap}회까지 한다.
- 상한에 닿은 리뷰에서도 새 지적이 나오면 더 고치지 않고, 남은 지적을 판정(맞음·오탐·범위 밖)과 함께 PR 댓글로 정리해 사람에게 넘긴다.
- 모든 지적에 수정이나 근거 답글이 끝난 상태를 "지적 0건"으로 본다.
"""


PR_TEMPLATE = """## 요약

<!-- 무엇을 왜 바꿨는지 두세 문장 -->

## 작성자 자가 체크

- [ ] 요청 범위 안의 변경만 담았다
- [ ] 비밀값·개인정보를 넣지 않았다
- [ ] 로컬에서 검사 명령을 돌렸다

## 검증

<!-- 실행한 명령과 결과, 확인한 화면·환경 -->

## 한정·미확인

<!-- 확인하지 못한 것, 알려진 제약. 없으면 "없음" -->
"""


def build_plan(gh: Gh, info: RepoInfo, rules_text: Optional[str], review_cap: int) -> Plan:
    step("3/6 추가할 파일 확인")
    repo, ref = info.full_name, info.default_branch
    plan = Plan()
    root_names = {item.get("name") for item in list_dir(gh, repo, "", ref)}

    # CI: PR마다 도는 워크플로가 이미 있으면 만들지 않는다
    for wf in list_dir(gh, repo, ".github/workflows", ref):
        if not str(wf.get("name", "")).endswith((".yml", ".yaml")):
            continue
        text = (read_file(gh, repo, wf["path"], ref) or {}).get("text", "")
        if "pull_request" in text:
            plan.has_pr_ci = True
            plan.skipped.append(f"CI: PR마다 도는 워크플로가 이미 있습니다({wf['path']}).")
            break

    node = detect_node(gh, repo, ref, root_names)
    if node:
        plan.check_commands = node_commands(node)
    if not plan.has_pr_ci:
        if node and node["scripts"]:
            plan.changes.append(
                FileChange(CI_PATH, node_workflow(node, ref), f"PR 검사({node['pm']}: {', '.join(node['scripts'])})")
            )
            plan.adds_ci = True
            if node["pm"] == "pnpm" and not node["package_manager_field"]:
                plan.notes.append(
                    "package.json에 packageManager가 없어 CI가 최신 pnpm을 씁니다. 로컬 버전과 다르면 packageManager를 적으세요."
                )
        elif "pyproject.toml" in root_names or "requirements.txt" in root_names:
            if "tests" in root_names or "test" in root_names:
                plan.changes.append(
                    FileChange(CI_PATH, python_workflow("requirements.txt" in root_names, ref), "PR 검사(pytest)")
                )
                plan.check_commands = ["pytest"]
                plan.adds_ci = True
            else:
                plan.skipped.append("CI: 파이썬 저장소지만 tests 폴더가 없어 만들지 않았습니다.")
        else:
            plan.skipped.append(
                "CI: 언어를 알아내지 못해 만들지 않았습니다. 검사 워크플로는 직접 추가하세요."
                if not node
                else "CI: package.json에 typecheck·lint·test·build 스크립트가 없어 만들지 않았습니다."
            )

    # 리뷰 기준(AGENTS.md)
    section = rules_text.strip() + "\n" if rules_text else rules_section(plan.check_commands, review_cap)
    if not section.lstrip().startswith(RULES_HEADING):
        section = f"{RULES_HEADING}\n\n{section}"
    agents = read_file(gh, repo, "AGENTS.md", ref)
    if agents is None:
        plan.changes.append(
            FileChange("AGENTS.md", f"# AGENTS.md\n\n{section}", "리뷰 기준(새 파일)")
        )
    elif RULES_HEADING in agents["text"]:
        plan.skipped.append(f"AGENTS.md: '{RULES_HEADING}' 절이 이미 있습니다.")
    else:
        body = agents["text"].rstrip("\n") + "\n\n" + section
        plan.changes.append(FileChange("AGENTS.md", body, "리뷰 기준(기존 파일 끝에 절 추가)", agents["sha"]))

    # PR 본문 틀
    existing = None
    for cand in PR_TEMPLATE_CANDIDATES:
        top = cand.split("/")[0]
        if "/" in cand and top not in root_names:
            continue
        if "/" not in cand and cand not in root_names:
            continue
        if cand.endswith("PULL_REQUEST_TEMPLATE"):
            if list_dir(gh, repo, cand, ref):
                existing = cand
                break
            continue
        if read_file(gh, repo, cand, ref) is not None:
            existing = cand
            break
    if existing:
        plan.skipped.append(f"PR 본문 틀: 이미 있습니다({existing}).")
    else:
        plan.changes.append(FileChange(PR_TEMPLATE_PATH, PR_TEMPLATE, "PR 본문 틀"))

    for c in plan.changes:
        say(f"  [추가] {c.path} - {c.reason}")
    for s in plan.skipped:
        skip(s)
    for n in plan.notes:
        warn(n)
    return plan


WORKFLOW_SCOPE_HELP = (
    "PR 검사 파일(.github/workflows/)을 올리려면 gh 토큰에 workflow 권한이 필요합니다.\n"
    "  권한 추가: gh auth refresh -h github.com -s workflow  (브라우저에서 승인)\n"
    "  CI 없이 진행: 같은 명령에 --skip-ci 를 붙입니다."
)


def workflow_scope_missing(gh: Gh, plan: Plan) -> bool:
    """CI 파일을 올릴 계획인데 토큰에 workflow 권한이 없다고 확실히 알 수 있으면 True."""
    if not plan.adds_ci:
        return False
    scopes = gh.token_scopes()
    return scopes is not None and "workflow" not in scopes


def drop_ci(plan: Plan, reason: str) -> None:
    plan.changes = [c for c in plan.changes if c.path != CI_PATH]
    plan.adds_ci = False
    plan.skipped.append(reason)


def confirm(question: str, assume_yes: bool, default: bool = False) -> bool:
    if assume_yes:
        return True
    suffix = " [Y/n] " if default else " [y/N] "
    answer = input(f"  {question}{suffix}").strip().lower()
    if not answer:
        return default
    return answer in ("y", "yes", "예", "ㅇ")


# ---------------------------------------------------------------------------
# PR 만들기
# ---------------------------------------------------------------------------


def pr_body(plan: Plan) -> str:
    added = "\n".join(f"- `{c.path}`: {c.reason}" for c in plan.changes) or "- 없음"
    skipped = "\n".join(f"- {s}" for s in plan.skipped) or "- 없음"
    return f"""## 요약

Codex 코드 리뷰를 쓰기 위한 파일을 추가합니다. 이 PR에 Codex 봇이 응답하면 연결이 끝난 것입니다.

{added}

## 작성자 자가 체크

- [x] 기존 파일을 덮어쓰지 않았다(AGENTS.md는 끝에 절만 더함)
- [ ] AGENTS.md의 리뷰 기준을 이 저장소에 맞게 고쳤다
- [ ] CI가 이 PR에서 통과했다

## 검증

- 세팅 도우미 {VERSION}가 만든 PR입니다. CI 결과와 Codex 응답을 이 PR에서 확인합니다.

## 한정·미확인

{skipped}
- 리뷰 기준은 일반 틀입니다. 저장소의 실제 규칙으로 고친 뒤 병합하세요.

안내: {GUIDE_URL}
"""


def create_setup_pr(gh: Gh, info: RepoInfo, plan: Plan, branch: str) -> Optional[int]:
    step("4/6 세팅 PR 만들기")
    repo = info.full_name
    if not plan.changes:
        skip("추가할 파일이 없습니다. 이미 세팅된 저장소입니다.")
        return None
    if gh.get_or_none(f"repos/{repo}/git/ref/heads/{branch}") is not None:
        raise SetupError(
            f"'{branch}' 브랜치가 이미 있습니다. 이전 세팅 PR을 확인하거나 --branch 로 다른 이름을 주세요."
        )
    base = gh.api(f"repos/{repo}/git/ref/heads/{info.default_branch}")
    base_sha = (base.get("object") or {}).get("sha")
    gh.api(f"repos/{repo}/git/refs", "POST", {"ref": f"refs/heads/{branch}", "sha": base_sha})
    if not gh.dry_run:
        ok(f"브랜치 {branch} 생성")
    try:
        return _commit_and_open_pr(gh, info, plan, branch)
    except Exception as e:
        if gh.dry_run:
            raise
        try:
            gh.api(f"repos/{repo}/git/refs/heads/{branch}", "DELETE")
            say(f"  [정리] 중간에 실패해 만든 브랜치 {branch}를 지웠습니다. 저장소는 실행 전과 같습니다.")
        except GhError:
            warn(f"브랜치 {branch}를 지우지 못했습니다. 저장소에서 직접 지운 뒤 다시 실행하세요.")
        if isinstance(e, GhError) and "/contents/.github/workflows/" in " ".join(e.args_list) and e.status in (403, 404):
            raise SetupError(WORKFLOW_SCOPE_HELP) from e
        raise


def _commit_and_open_pr(gh: Gh, info: RepoInfo, plan: Plan, branch: str) -> Optional[int]:
    repo = info.full_name
    for c in plan.changes:
        body: Dict[str, Any] = {
            "message": f"chore: Codex 리뷰 세팅 - {c.path}",
            "content": base64.b64encode(c.content.encode("utf-8")).decode("ascii"),
            "branch": branch,
        }
        if c.base_sha:
            body["sha"] = c.base_sha
        gh.api(f"repos/{repo}/contents/{c.path}", "PUT", body)
        if not gh.dry_run:
            ok(f"{c.path} 커밋")
    pr = gh.api(
        f"repos/{repo}/pulls",
        "POST",
        {"title": "Codex 코드 리뷰 세팅", "head": branch, "base": info.default_branch, "body": pr_body(plan)},
    )
    number = pr.get("number")
    if gh.dry_run:
        return None
    ok(f"PR #{number}: {pr.get('html_url')}")
    return number


# ---------------------------------------------------------------------------
# 리뷰 요청과 응답 확인
# ---------------------------------------------------------------------------


def is_codex(user: Optional[Dict[str, Any]]) -> bool:
    return str((user or {}).get("login", "")).startswith(CODEX_BOT_PREFIX)


UNLINKED_MARKERS = ("create a codex account", "codex/cloud/settings/connectors")


def _is_unlinked_notice(body: Optional[str]) -> bool:
    text = (body or "").lower()
    return any(m in text for m in UNLINKED_MARKERS)


def codex_responded(
    gh: Gh, repo: str, number: int, comment_id: Optional[int], since: str = ""
) -> Optional[Tuple[str, str]]:
    """요청 댓글 뒤에 나온 Codex 응답을 찾는다. ("ok"|"unlinked", 설명) 또는 None.

    since(ISO 시각)보다 앞선 댓글·리뷰는 이전 요청의 응답이라 세지 않는다.
    """
    comments = gh.get_or_none(f"repos/{repo}/issues/{number}/comments?per_page=100") or []
    fresh = [c for c in comments if is_codex(c.get("user")) and (c.get("created_at") or "") >= since]
    if any(_is_unlinked_notice(c.get("body")) for c in fresh):
        return ("unlinked", "Codex가 계정 연결 안내로 답했습니다")
    if comment_id:
        reactions = gh.get_or_none(f"repos/{repo}/issues/comments/{comment_id}/reactions") or []
        if any(is_codex(r.get("user")) for r in reactions):
            return ("ok", "요청 댓글에 Codex 반응")
    if fresh:
        return ("ok", "Codex 댓글")
    reviews = gh.get_or_none(f"repos/{repo}/pulls/{number}/reviews?per_page=100") or []
    if any(is_codex(r.get("user")) and (r.get("submitted_at") or "") >= since for r in reviews):
        return ("ok", "Codex 리뷰")
    return None


def request_and_wait(
    gh: Gh,
    repo: str,
    number: int,
    timeout: int,
    interval: int = 10,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    step("5/6 Codex 응답 확인")
    if gh.dry_run:
        say(f"  [미리보기] PR에 '@codex review' 댓글을 달고 최대 {timeout}초 동안 응답을 기다립니다.")
        return True
    comment = gh.api(f"repos/{repo}/issues/{number}/comments", "POST", {"body": "@codex review"})
    ok("'@codex review' 요청")
    since = comment.get("created_at") or ""
    waited = 0
    say(f"  응답을 기다립니다(최대 {timeout}초). 보통 수십 초 걸립니다.")
    while True:
        found = codex_responded(gh, repo, number, comment.get("id"), since)
        if found and found[0] == "unlinked":
            fail(f"{found[1]}. 요청 댓글을 단 GitHub 계정(gh 로그인 계정)이 ChatGPT Codex에 연결되어 있지 않습니다.")
            say("   ChatGPT 계정 하나에는 GitHub 계정 하나만 연결됩니다. 다음 중 하나로 맞춥니다.")
            say(f"   1) 이 GitHub 계정을 ChatGPT에 연결: {CODEX_CLOUD_SETTINGS}")
            say("   2) ChatGPT에 연결된 GitHub 계정을 저장소 협업자로 넣고, 그 계정으로 gh에 로그인해 다시 실행")
            say(f"   맞춘 뒤: python3 codex_review_setup.py verify --pr {number}")
            return False
        if found:
            ok(f"연결 확인: {found[1]}")
            return True
        if waited >= timeout:
            break
        sleep(interval)
        waited += interval
    fail(f"{timeout}초 안에 Codex 응답이 없습니다. 다음을 확인하세요.")
    say(f"   1) 코드 리뷰 설정에서 이 저장소의 Review code가 켜져 있는가: {CODEX_REVIEW_SETTINGS}")
    say(f"   2) Codex GitHub 앱의 저장소 접근 목록에 이 저장소가 있는가: {CODEX_APP_INSTALL}")
    say("   3) ChatGPT 요금제가 Plus 이상이고 Codex 사용량 한도에 닿지 않았는가")
    say(f"   설정을 고친 뒤: python3 codex_review_setup.py verify --pr {number}")
    return False


# ---------------------------------------------------------------------------
# 브랜치 보호
# ---------------------------------------------------------------------------


def protect_branch(gh: Gh, info: RepoInfo, context: str) -> bool:
    step("6/6 브랜치 보호(필수 검사)")
    repo, branch = info.full_name, info.default_branch
    if not info.is_admin:
        skip("admin 권한이 없어 건너뜁니다. 저장소 관리자에게 필수 검사 지정을 요청하세요.")
        return False
    try:
        current = gh.get_or_none(f"repos/{repo}/branches/{branch}/protection")
    except GhError as e:
        if e.status == 403:
            skip(
                "이 저장소는 브랜치 보호를 쓸 수 없습니다(무료 계정의 비공개 저장소는 GitHub Pro가 필요). "
                "CI는 그대로 돌고, 병합 전 결과만 직접 확인하면 됩니다."
            )
            return False
        raise
    if current is not None:
        skip(f"{branch}에 이미 보호 규칙이 있어 덮어쓰지 않습니다. 저장소 설정에서 필수 검사 '{context}'를 직접 더하세요.")
        return False
    body = {
        "required_status_checks": {"strict": False, "contexts": [context]},
        "enforce_admins": False,
        "required_pull_request_reviews": None,
        "restrictions": None,
    }
    try:
        gh.api(f"repos/{repo}/branches/{branch}/protection", "PUT", body)
    except GhError as e:
        if e.status == 403:
            skip("브랜치 보호를 쓸 수 없는 저장소입니다(무료 계정의 비공개 저장소는 GitHub Pro가 필요).")
            return False
        raise
    ok(f"{branch}에 필수 검사 '{context}' 지정(관리자는 우회 가능)")
    return True


# ---------------------------------------------------------------------------
# 명령
# ---------------------------------------------------------------------------


def cmd_check(gh: Gh, args: argparse.Namespace) -> int:
    info = check_environment(gh, args.repo)
    plan = build_plan(gh, info, read_rules(args.rules_file), args.review_cap)
    if workflow_scope_missing(gh, plan):
        warn(WORKFLOW_SCOPE_HELP)
    say()
    say("확인만 했습니다. 실제로 세팅하려면 setup 명령을 실행하세요.")
    return 0


def cmd_setup(gh: Gh, args: argparse.Namespace) -> int:
    say(f"Codex 코드 리뷰 세팅 도우미 {VERSION}" + (" (미리보기: GitHub에 아무것도 쓰지 않음)" if gh.dry_run else ""))
    info = check_environment(gh, args.repo)
    consent_pages(open_browser=not args.no_browser and not gh.dry_run, assume_yes=args.yes, dry_run=gh.dry_run)
    plan = build_plan(gh, info, read_rules(args.rules_file), args.review_cap)
    if args.skip_ci and plan.adds_ci:
        drop_ci(plan, "CI: --skip-ci 로 만들지 않았습니다.")
        skip("CI: --skip-ci 로 빼고 진행합니다.")
    elif workflow_scope_missing(gh, plan):
        if gh.dry_run:
            warn(WORKFLOW_SCOPE_HELP)
        else:
            raise SetupError(WORKFLOW_SCOPE_HELP)
    number: Optional[int] = None
    if plan.changes:
        if not confirm("위 파일을 새 브랜치에 올리고 PR을 만들까요?", args.yes or gh.dry_run, default=True):
            say("  멈췄습니다. 아무것도 바꾸지 않았습니다.")
            return 1
        number = create_setup_pr(gh, info, plan, args.branch)
    else:
        step("4/6 세팅 PR 만들기")
        skip("추가할 파일이 없습니다. 연결 확인만 하려면 열려 있는 PR 번호로 verify를 실행하세요.")

    connected = True
    if number:
        connected = request_and_wait(gh, info.full_name, number, args.timeout)
    elif gh.dry_run and plan.changes:
        request_and_wait(gh, info.full_name, 0, args.timeout)

    protected = False
    if plan.adds_ci or plan.has_pr_ci:
        wants = args.protect or (
            not args.yes
            and not gh.dry_run
            and confirm(
                f"{info.default_branch}에 PR 검사 통과를 병합 조건으로 걸까요? (기존 보호 규칙이 있으면 건드리지 않음)",
                False,
            )
        )
        if wants:
            context = CI_JOB if plan.adds_ci else args.check_name
            if not context:
                step("6/6 브랜치 보호(필수 검사)")
                skip("기존 워크플로의 검사 이름을 모릅니다. --check-name 으로 알려 주세요.")
            else:
                protected = protect_branch(gh, info, context)
        else:
            step("6/6 브랜치 보호(필수 검사)")
            skip("원할 때 protect 명령으로 걸 수 있습니다.")
    else:
        step("6/6 브랜치 보호(필수 검사)")
        skip("PR 검사 워크플로가 없어 건너뜁니다.")

    say()
    say("== 정리")
    if number:
        say(f"  세팅 PR: {info.html_url}/pull/{number}")
        say("  1) PR의 AGENTS.md 리뷰 기준을 저장소에 맞게 고칩니다.")
        say("  2) CI와 Codex 리뷰가 통과하면 병합합니다. 병합한 뒤부터 모든 PR에 같은 기준이 적용됩니다.")
    if not connected:
        say("  Codex 연결은 아직 확인되지 않았습니다(위 [문제] 참고).")
    if protected:
        say("  기본 브랜치에 필수 검사를 걸었습니다.")
    say(f"  사용법(리뷰 요청·지적 처리·병합): {GUIDE_URL}")
    return 0 if connected else 2


def cmd_verify(gh: Gh, args: argparse.Namespace) -> int:
    info = check_environment(gh, args.repo)
    return 0 if request_and_wait(gh, info.full_name, args.pr, args.timeout) else 2


def cmd_protect(gh: Gh, args: argparse.Namespace) -> int:
    info = check_environment(gh, args.repo)
    return 0 if protect_branch(gh, info, args.check_name or CI_JOB) else 2


def read_rules(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError as e:
        raise SetupError(f"리뷰 기준 파일을 읽지 못했습니다: {path} ({e})") from e


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codex_review_setup.py",
        description="GitHub 저장소에 Codex 코드 리뷰를 붙입니다. 기본 명령은 setup입니다.",
    )
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command")

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--repo", help="소유자/이름. 생략하면 지금 폴더의 저장소")
        p.add_argument("--dry-run", action="store_true", help="GitHub에 쓰지 않고 할 일만 보여 줌")

    p_setup = sub.add_parser("setup", help="전체 세팅(기본)")
    common(p_setup)
    p_setup.add_argument("--yes", action="store_true", help="묻지 않고 진행(동의 화면은 이미 마쳤다고 봄)")
    p_setup.add_argument("--no-browser", action="store_true", help="동의 화면을 브라우저로 열지 않음")
    p_setup.add_argument("--protect", action="store_true", help="묻지 않고 기본 브랜치에 필수 검사를 걺")
    p_setup.add_argument("--skip-ci", action="store_true", help="PR 검사 워크플로를 만들지 않음")
    p_setup.add_argument("--check-name", help="기존 워크플로를 필수 검사로 걸 때 그 검사 이름")
    p_setup.add_argument("--rules-file", help="AGENTS.md에 넣을 리뷰 기준(직접 쓴 파일)")
    p_setup.add_argument("--review-cap", type=int, default=3, help="한 PR의 리뷰 요청 상한(기본 3)")
    p_setup.add_argument("--branch", default=SETUP_BRANCH, help=f"세팅 브랜치 이름(기본 {SETUP_BRANCH})")
    p_setup.add_argument("--timeout", type=int, default=300, help="Codex 응답을 기다릴 초(기본 300)")

    p_check = sub.add_parser("check", help="바꾸지 않고 확인만")
    common(p_check)
    p_check.add_argument("--rules-file")
    p_check.add_argument("--review-cap", type=int, default=3)

    p_verify = sub.add_parser("verify", help="열린 PR에 리뷰를 요청하고 응답 확인")
    common(p_verify)
    p_verify.add_argument("--pr", type=int, required=True, help="PR 번호")
    p_verify.add_argument("--timeout", type=int, default=300)

    p_protect = sub.add_parser("protect", help="기본 브랜치에 필수 검사 걸기")
    common(p_protect)
    p_protect.add_argument("--check-name", help=f"필수 검사 이름(기본 {CI_JOB})")
    return parser


def main(argv: Optional[Sequence[str]] = None, runner: Optional[Runner] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("-") and argv[0] not in ("-h", "--help", "--version"):
        argv = ["setup", *argv]
    args = build_parser().parse_args(argv)
    gh = Gh(dry_run=getattr(args, "dry_run", False), runner=runner)
    handlers = {"setup": cmd_setup, "check": cmd_check, "verify": cmd_verify, "protect": cmd_protect}
    try:
        return handlers[args.command](gh, args)
    except SetupError as e:
        say()
        fail(str(e))
        return 1
    except GhError as e:
        say()
        fail(f"GitHub 요청이 실패했습니다: gh {' '.join(e.args_list[:6])}\n  {e.message}")
        return 1
    except KeyboardInterrupt:
        say("\n  멈췄습니다.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
