import json
import shutil
import subprocess

from tooling.agent_harness.runner import main, select_ci_policy

_GIT = shutil.which("git") or "git"


def _git(*args: str) -> str:
    return subprocess.check_output([_GIT, *args], text=True).strip()  # noqa: S603


def _init_git_repo(root):
    _git("init", "-b", "main", str(root))
    _git("-C", str(root), "config", "user.email", "test@example.com")
    _git("-C", str(root), "config", "user.name", "Test")
    (root / "docs").mkdir()
    (root / "docs/README.md").write_text("# Docs\n", "utf-8")
    _git("-C", str(root), "add", ".")
    _git("-C", str(root), "commit", "-m", "init")
    return _git("-C", str(root), "rev-parse", "HEAD")


def test_ci_select_docs_only_skips_e2e_and_push_fails_closed(tmp_path):
    base = _init_git_repo(tmp_path)
    (tmp_path / "docs/README.md").write_text("# Docs updated\n", "utf-8")
    _git("-C", str(tmp_path), "add", ".")
    _git("-C", str(tmp_path), "commit", "-m", "docs")

    pr_docs = select_ci_policy(tmp_path, event_name="pull_request", base_sha=base)
    assert pr_docs["run_e2e"] is False
    assert pr_docs["obligations"] == ["harness-validate"]

    push_res = select_ci_policy(tmp_path, event_name="push", base_sha=base)
    assert push_res["run_e2e"] is True

    sched_res = select_ci_policy(tmp_path, event_name="schedule", base_sha=base)
    assert sched_res["run_e2e"] is True

    missing_base = select_ci_policy(
        tmp_path, event_name="pull_request", base_sha="deadbeef" * 5
    )
    assert missing_base["run_e2e"] is True


def test_runner_check_changed_and_verify_push_dry_run(tmp_path, capsys):
    base = _init_git_repo(tmp_path)
    (tmp_path / "docs/README.md").write_text("# Docs updated\n", "utf-8")
    assert (
        main(["--root", str(tmp_path), "check-changed", "--base", base, "--dry-run"])
        == 0
    )
    cc = json.loads(capsys.readouterr().out)
    assert "harness-validate" in cc["obligations"]

    assert (
        main(["--root", str(tmp_path), "verify-push", "--base", base, "--dry-run"]) == 0
    )
    vp = json.loads(capsys.readouterr().out)
    assert "harness-validate" in vp["obligations"]
    assert any(step["name"] == "harness-validate" for step in vp["steps"])

    # Invalid base ref must fall back to full suite rather than scoped impact_scope.
    (tmp_path / "apps/backend/src/goalx_backend/data").mkdir(parents=True)
    (tmp_path / "apps/backend/src/goalx_backend/data/x.py").write_text(
        "X = 1\n", "utf-8"
    )
    assert (
        main(
            [
                "--root",
                str(tmp_path),
                "check-changed",
                "--base",
                "deadbeef" * 5,
                "--dry-run",
            ]
        )
        == 0
    )
    bad = json.loads(capsys.readouterr().out)
    assert any(step["name"] == "backend-tests" for step in bad["steps"])
