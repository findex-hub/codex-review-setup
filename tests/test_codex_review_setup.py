"""세팅 도우미 단위 테스트. GitHub를 부르지 않고 가짜 gh로 동작을 확인한다.

    python3 -m unittest discover -s tests
"""

import base64
import importlib.util
import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills/codex-review-setup/scripts/codex_review_setup.py"
spec = importlib.util.spec_from_file_location("codex_review_setup", SCRIPT)
crs = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = crs  # 3.9의 dataclass가 모듈을 찾을 수 있게
spec.loader.exec_module(crs)

REPO = "acme/app"


def b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def file_entry(path, text, sha="sha-" + "0"):
    return {"type": "file", "path": path, "name": path.split("/")[-1], "content": b64(text), "sha": sha}


REQUESTED_AT = "2026-12-09T08:00:00Z"
BOT = {"login": "chatgpt-codex-connector[bot]", "type": "Bot"}


def bot_comment(body, at):
    return {"user": BOT, "body": body, "created_at": at}


class FakeGh:
    """gh 명령을 가로채 (메서드, 경로)별로 정해 둔 응답을 돌려준다. 쓰기 요청은 기록한다."""

    def __init__(
        self,
        files=None,
        push=True,
        admin=True,
        protection=404,
        codex_reacts=True,
        branch_exists=False,
        scopes="repo, workflow",
        fail_put=None,
        pr_comments=None,
    ):
        self.pr_comments = pr_comments or []
        self.scopes = scopes  # None이면 범위 헤더가 없는 토큰(fine-grained 등)
        self.fail_put = fail_put
        self.files = files or {}
        self.push, self.admin = push, admin
        self.protection = protection
        self.codex_reacts = codex_reacts
        self.branch_exists = branch_exists
        self.writes = []

    def __call__(self, args, stdin):
        assert args[0] == "gh"
        if args[1:3] == ["repo", "view"]:
            return self._ok(REPO + "\n")
        if args[1:3] == ["api", "-i"]:
            head = "HTTP/2.0 200 OK\n" + (f"X-Oauth-Scopes: {self.scopes}\n" if self.scopes is not None else "")
            return self._ok(head + "\n" + json.dumps({"login": "dev"}))
        method = args[args.index("-X") + 1]
        path = args[args.index("-X") + 2]
        body = json.loads(stdin) if stdin else None
        if method != "GET":
            self.writes.append((method, path, body))
        return self._route(method, path, body)

    def _ok(self, out):
        return subprocess.CompletedProcess([], 0, out if isinstance(out, str) else json.dumps(out), "")

    def _err(self, status):
        return subprocess.CompletedProcess([], 1, "", f"gh: error (HTTP {status})")

    def _route(self, method, path, body):
        if path == "user":
            return self._ok({"login": "dev"})
        if path == f"repos/{REPO}":
            return self._ok(
                {
                    "full_name": REPO,
                    "default_branch": "main",
                    "private": True,
                    "html_url": f"https://github.com/{REPO}",
                    "permissions": {"push": self.push, "admin": self.admin},
                }
            )
        prefix = f"repos/{REPO}/contents/"
        if method == "GET" and path.startswith(prefix):
            rel = path[len(prefix) :].split("?")[0]
            if rel in self.files:
                return self._ok(file_entry(rel, self.files[rel]))
            children = sorted(
                {p[len(rel) + 1 :].split("/")[0] if rel else p.split("/")[0] for p in self.files if p.startswith(rel + "/" if rel else "")}
            )
            if children:
                base = rel + "/" if rel else ""
                return self._ok(
                    [
                        {
                            "name": c,
                            "path": base + c,
                            "type": "file" if (base + c) in self.files else "dir",
                        }
                        for c in children
                    ]
                )
            return self._err(404)
        if path == f"repos/{REPO}/git/ref/heads/codex-review-setup":
            return self._ok({"object": {"sha": "x"}}) if self.branch_exists else self._err(404)
        if path == f"repos/{REPO}/git/ref/heads/main":
            return self._ok({"object": {"sha": "base123"}})
        if path == f"repos/{REPO}/branches/main/protection":
            if method == "GET":
                return self._err(self.protection) if self.protection != 200 else self._ok({"url": "x"})
            return self._ok({})
        if path == f"repos/{REPO}/pulls" and method == "POST":
            return self._ok({"number": 7, "html_url": f"https://github.com/{REPO}/pull/7"})
        if path == f"repos/{REPO}/issues/7/comments" and method == "POST":
            return self._ok({"id": 99, "created_at": REQUESTED_AT})
        if path == f"repos/{REPO}/issues/comments/99/reactions":
            bot = [{"content": "eyes", "user": {"login": "chatgpt-codex-connector[bot]"}}]
            return self._ok(bot if self.codex_reacts else [])
        if path.startswith(f"repos/{REPO}/issues/7/comments"):
            return self._ok(self.pr_comments)
        if path.startswith(f"repos/{REPO}/pulls/7/reviews"):
            return self._ok([])
        if method == "PUT" and self.fail_put and path.endswith(self.fail_put):
            return self._err(500)
        if method in ("POST", "PUT", "DELETE"):
            return self._ok({})
        raise AssertionError(f"예상하지 못한 요청: {method} {path}")


NODE_PNPM = {
    "package.json": json.dumps({"scripts": {"lint": "eslint .", "test": "vitest", "dev": "next dev"}}),
    "pnpm-lock.yaml": "lockfileVersion: '9.0'\n",
}


def run(argv, fake):
    out = io.StringIO()
    with redirect_stdout(out):
        code = crs.main(argv, runner=fake)
    return code, out.getvalue()


def plan_for(fake, rules=None):
    gh = crs.Gh(runner=fake)
    with redirect_stdout(io.StringIO()):
        info = crs.check_environment(gh, REPO)
        return crs.build_plan(gh, info, rules, 3)


class PlanTest(unittest.TestCase):
    def test_new_node_repo_gets_three_files(self):
        plan = plan_for(FakeGh(files=dict(NODE_PNPM)))
        paths = [c.path for c in plan.changes]
        self.assertEqual(paths, [crs.CI_PATH, "AGENTS.md", crs.PR_TEMPLATE_PATH])
        ci = plan.changes[0].content
        self.assertIn("pnpm/action-setup@v4", ci)
        self.assertIn("version: latest", ci)  # packageManager가 없을 때
        self.assertIn("- run: pnpm lint", ci)
        self.assertIn("- run: pnpm test", ci)
        self.assertNotIn("pnpm dev", ci)
        self.assertIn("branches: [main]", ci)
        self.assertIn("contents: read", ci)
        agents = plan.changes[1].content
        self.assertTrue(agents.startswith("# AGENTS.md\n\n## Code Review Rules"))
        self.assertIn("`pnpm test`", agents)
        self.assertIn("3회까지", agents)
        self.assertTrue(plan.adds_ci)
        self.assertTrue(any("packageManager" in n for n in plan.notes))

    def test_npm_with_node_version_file(self):
        files = {
            "package.json": json.dumps({"scripts": {"build": "x"}, "packageManager": "npm@10"}),
            "package-lock.json": "{}",
            ".nvmrc": "22\n",
        }
        ci = plan_for(FakeGh(files=files)).changes[0].content
        self.assertIn("npm ci", ci)
        self.assertIn("npm run build", ci)
        self.assertIn("node-version-file: .nvmrc", ci)
        self.assertNotIn("pnpm", ci)

    def test_already_set_up_repo_changes_nothing(self):
        files = dict(NODE_PNPM)
        files["AGENTS.md"] = "# 규칙\n\n## Code Review Rules\n\n- 기존\n"
        files[".github/workflows/ci.yml"] = "on:\n  pull_request:\n"
        files[".github/PULL_REQUEST_TEMPLATE.md"] = "## 요약\n"
        plan = plan_for(FakeGh(files=files))
        self.assertEqual(plan.changes, [])
        self.assertTrue(plan.has_pr_ci)
        self.assertEqual(len(plan.skipped), 3)

    def test_existing_agents_md_is_appended_not_replaced(self):
        files = dict(NODE_PNPM)
        files["AGENTS.md"] = "# 기존 지침\n\n- 지키는 것\n"
        plan = plan_for(FakeGh(files=files), rules="- 직접 쓴 기준\n")
        change = next(c for c in plan.changes if c.path == "AGENTS.md")
        self.assertTrue(change.content.startswith("# 기존 지침\n\n- 지키는 것\n\n## Code Review Rules"))
        self.assertIn("- 직접 쓴 기준", change.content)
        self.assertIsNotNone(change.base_sha)

    def test_unknown_language_skips_ci(self):
        plan = plan_for(FakeGh(files={"README.md": "x"}))
        self.assertFalse(plan.adds_ci)
        self.assertEqual([c.path for c in plan.changes], ["AGENTS.md", crs.PR_TEMPLATE_PATH])

    def test_python_repo_with_tests(self):
        files = {"requirements.txt": "requests\n", "tests/test_a.py": "def test(): pass\n"}
        ci = plan_for(FakeGh(files=files)).changes[0].content
        self.assertIn("setup-python", ci)
        self.assertIn("pip install -r requirements.txt pytest", ci)


class SetupTest(unittest.TestCase):
    def test_full_setup_creates_pr_and_confirms_codex(self):
        fake = FakeGh(files=dict(NODE_PNPM))
        code, out = run(["setup", "--repo", REPO, "--yes", "--no-browser"], fake)
        self.assertEqual(code, 0, out)
        kinds = [(m, p.split("/contents/")[-1] if "/contents/" in p else p) for m, p, _ in fake.writes]
        self.assertEqual(
            kinds,
            [
                ("POST", f"repos/{REPO}/git/refs"),
                ("PUT", crs.CI_PATH),
                ("PUT", "AGENTS.md"),
                ("PUT", crs.PR_TEMPLATE_PATH),
                ("POST", f"repos/{REPO}/pulls"),
                ("POST", f"repos/{REPO}/issues/7/comments"),
            ],
        )
        pr = fake.writes[4][2]
        self.assertEqual((pr["head"], pr["base"]), ("codex-review-setup", "main"))
        self.assertEqual(fake.writes[5][2]["body"], "@codex review")
        self.assertIn("연결 확인", out)
        # --yes만으로는 브랜치 보호를 걸지 않는다
        self.assertFalse(any("protection" in p for _, p, _ in fake.writes))

    def test_dry_run_writes_nothing(self):
        fake = FakeGh(files=dict(NODE_PNPM))
        code, out = run(["--dry-run", "--repo", REPO], fake)
        self.assertEqual(code, 0, out)
        self.assertEqual(fake.writes, [])
        self.assertIn("[미리보기] POST", out)

    def test_no_codex_response_reports_checklist(self):
        fake = FakeGh(files=dict(NODE_PNPM), codex_reacts=False)
        code, out = run(["setup", "--repo", REPO, "--yes", "--no-browser", "--timeout", "0"], fake)
        self.assertEqual(code, 2)
        self.assertIn("Review code", out)
        self.assertIn("verify --pr 7", out)

    def test_no_push_permission_stops_early(self):
        fake = FakeGh(files=dict(NODE_PNPM), push=False, admin=False)
        code, out = run(["setup", "--repo", REPO, "--yes", "--no-browser"], fake)
        self.assertEqual(code, 1)
        self.assertIn("push 권한", out)
        self.assertEqual(fake.writes, [])

    def test_existing_setup_branch_stops(self):
        fake = FakeGh(files=dict(NODE_PNPM), branch_exists=True)
        code, out = run(["setup", "--repo", REPO, "--yes", "--no-browser"], fake)
        self.assertEqual(code, 1)
        self.assertIn("이미 있습니다", out)
        self.assertEqual(fake.writes, [])


class CodexResponseTest(unittest.TestCase):
    def setup(self, comments):
        fake = FakeGh(files=dict(NODE_PNPM), codex_reacts=False, pr_comments=comments)
        return run(["setup", "--repo", REPO, "--yes", "--no-browser", "--timeout", "0"], fake)

    def test_unlinked_notice_is_not_success(self):
        notice = "To use Codex here, [create a Codex account and connect to github](https://chatgpt.com/codex/cloud/settings/connectors)."
        code, out = self.setup([bot_comment(notice, "2026-12-09T08:00:05Z")])
        self.assertEqual(code, 2)
        self.assertNotIn("연결 확인", out)
        self.assertIn("ChatGPT Codex에 연결되어 있지 않습니다", out)

    def test_old_codex_comment_is_ignored(self):
        code, out = self.setup([bot_comment("Codex Review: looks good", "2026-12-08T10:00:00Z")])
        self.assertEqual(code, 2)
        self.assertNotIn("연결 확인", out)

    def test_new_codex_comment_counts(self):
        code, out = self.setup([bot_comment("Codex Review: looks good", "2026-12-09T08:01:00Z")])
        self.assertEqual(code, 0, out)
        self.assertIn("연결 확인: Codex 댓글", out)


class WorkflowScopeTest(unittest.TestCase):
    def test_missing_workflow_scope_stops_before_any_write(self):
        fake = FakeGh(files=dict(NODE_PNPM), scopes="repo, read:org")
        code, out = run(["setup", "--repo", REPO, "--yes", "--no-browser"], fake)
        self.assertEqual(code, 1)
        self.assertEqual(fake.writes, [])
        self.assertIn("gh auth refresh -h github.com -s workflow", out)
        self.assertIn("--skip-ci", out)

    def test_skip_ci_proceeds_without_workflow(self):
        fake = FakeGh(files=dict(NODE_PNPM), scopes="repo")
        code, out = run(["setup", "--repo", REPO, "--yes", "--no-browser", "--skip-ci"], fake)
        self.assertEqual(code, 0, out)
        paths = [p for _, p, _ in fake.writes]
        self.assertFalse(any("workflows" in p for p in paths))
        self.assertTrue(any(p.endswith("contents/AGENTS.md") for p in paths))

    def test_token_without_scope_header_proceeds(self):
        fake = FakeGh(files=dict(NODE_PNPM), scopes=None)
        code, out = run(["setup", "--repo", REPO, "--yes", "--no-browser"], fake)
        self.assertEqual(code, 0, out)

    def test_check_warns_about_scope(self):
        code, out = run(["check", "--repo", REPO], FakeGh(files=dict(NODE_PNPM), scopes="repo"))
        self.assertEqual(code, 0)
        self.assertIn("workflow 권한", out)


class RollbackTest(unittest.TestCase):
    def test_failed_commit_deletes_created_branch(self):
        fake = FakeGh(files=dict(NODE_PNPM), fail_put="contents/AGENTS.md")
        code, out = run(["setup", "--repo", REPO, "--yes", "--no-browser"], fake)
        self.assertEqual(code, 1)
        self.assertEqual(fake.writes[-1][:2], ("DELETE", f"repos/{REPO}/git/refs/heads/codex-review-setup"))
        self.assertFalse(any(p.endswith("/pulls") for _, p, _ in fake.writes))
        self.assertIn("[정리]", out)

    def test_failed_workflow_write_also_cleans_up(self):
        fake = FakeGh(files=dict(NODE_PNPM), scopes=None, fail_put="codex-review-ci.yml")
        code, out = run(["setup", "--repo", REPO, "--yes", "--no-browser"], fake)
        self.assertEqual(code, 1)
        self.assertIn("[정리]", out)


class ProtectTest(unittest.TestCase):
    def test_sets_required_check_when_unprotected(self):
        fake = FakeGh(files=dict(NODE_PNPM))
        code, _ = run(["protect", "--repo", REPO], fake)
        self.assertEqual(code, 0)
        method, path, body = fake.writes[0]
        self.assertEqual((method, path), ("PUT", f"repos/{REPO}/branches/main/protection"))
        self.assertEqual(body["required_status_checks"]["contexts"], ["check"])
        self.assertFalse(body["enforce_admins"])

    def test_never_overwrites_existing_protection(self):
        fake = FakeGh(files=dict(NODE_PNPM), protection=200)
        code, out = run(["protect", "--repo", REPO], fake)
        self.assertEqual(code, 2)
        self.assertEqual(fake.writes, [])
        self.assertIn("덮어쓰지 않습니다", out)

    def test_private_repo_on_free_plan_is_explained(self):
        fake = FakeGh(files=dict(NODE_PNPM), protection=403)
        code, out = run(["protect", "--repo", REPO], fake)
        self.assertEqual(code, 2)
        self.assertEqual(fake.writes, [])
        self.assertIn("GitHub Pro", out)


class HelpersTest(unittest.TestCase):
    def test_http_status(self):
        self.assertEqual(crs._http_status("gh: Not Found (HTTP 404)"), 404)
        self.assertIsNone(crs._http_status("network error"))


if __name__ == "__main__":
    unittest.main()
