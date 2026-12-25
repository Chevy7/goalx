"""CLI runner for check-changed, verify-push, ci-select, and integrator leases."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from tooling.agent_harness.impact_scope import ImpactScope, select_impact_scope
from tooling.agent_harness.lease import IntegratorLease, LeaseError
from tooling.agent_harness.policy import Obligation, ObligationPlan, compose_obligations

DEFAULT_ROOT = Path(__file__).resolve().parents[2]
_ZERO_SHA = "0" * 40


@dataclass(frozen=True, slots=True)
class CommandStep:
    """Single shell command step scheduled by the harness runner."""

    name: str
    argv: tuple[str, ...]


def _git_lines(repo_root: Path, *args: str) -> list[str]:
    result = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo_root), *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def collect_changed_paths(
    repo_root: Path, base_ref: str | None = "main", *, include_worktree: bool = True
) -> tuple[list[str], bool]:
    """Return ``(changed_paths, ok)``; ``ok=False`` signals fail-closed fallback."""
    paths: set[str] = set()
    ok = True
    if base_ref and base_ref != _ZERO_SHA:
        try:
            paths.update(
                _git_lines(repo_root, "diff", "--name-only", f"{base_ref}...HEAD")
            )
        except RuntimeError:
            ok = False
    if include_worktree:
        try:
            paths.update(_git_lines(repo_root, "diff", "--name-only"))
            paths.update(_git_lines(repo_root, "diff", "--cached", "--name-only"))
            paths.update(
                _git_lines(repo_root, "ls-files", "--others", "--exclude-standard")
            )
        except RuntimeError:
            ok = False
    return sorted(paths), ok


def _backend_test_step(scope: ImpactScope | None) -> CommandStep:
    if scope is None or scope.full_backend or not scope.backend_tests:
        return CommandStep("backend-tests", ("task", "test"))
    return CommandStep(
        "backend-tests-affected",
        ("uv", "run", "--no-sync", "pytest", "-q", "--no-cov", *scope.backend_tests),
    )


def _web_test_step(scope: ImpactScope | None) -> CommandStep:
    if scope is None or scope.full_web or not scope.web_tests:
        return CommandStep("web-coverage", ("task", "web-coverage"))
    rel_tests = tuple(p.removeprefix("apps/web/") for p in scope.web_tests)
    return CommandStep(
        "web-tests-affected",
        ("pnpm", "--dir", "apps/web", "exec", "vitest", "run", *rel_tests),
    )


def build_command_plan(
    plan: ObligationPlan, scope: ImpactScope | None, *, include_e2e: bool = False
) -> list[CommandStep]:
    """Translate composed obligations and optional impact scope into commands."""
    steps: list[CommandStep] = []
    if plan.includes(Obligation.HARNESS_VALIDATE):
        steps.extend(
            [
                CommandStep("harness-validate", ("task", "harness-validate")),
                CommandStep("harness-test", ("task", "harness-test")),
            ]
        )
    if plan.includes(Obligation.BACKEND_QUALITY):
        steps.extend(
            [
                CommandStep("fmt-check", ("task", "fmt-check")),
                CommandStep("lint", ("task", "lint")),
            ]
        )
    if plan.includes(Obligation.BACKEND_TYPES):
        steps.append(CommandStep("type", ("task", "type")))
    if plan.includes(Obligation.BACKEND_TESTS):
        steps.append(_backend_test_step(scope))
    if plan.includes(Obligation.WEB_QUALITY):
        steps.extend(
            [
                CommandStep("web-lint", ("task", "web-lint")),
                CommandStep("web-type", ("task", "web-type")),
                CommandStep("web-arch", ("task", "web-arch")),
                _web_test_step(scope),
            ]
        )
    if plan.includes(Obligation.WEB_BUILD):
        steps.append(CommandStep("web-build", ("task", "web-build")))
    if plan.includes(Obligation.API_CONTRACT):
        steps.append(CommandStep("check-contract", ("task", "check-contract")))
    if include_e2e and plan.includes(Obligation.WEB_E2E):
        steps.append(CommandStep("web-e2e", ("task", "web-e2e")))
    return steps


def _execute_steps(repo_root: Path, steps: Sequence[CommandStep]) -> int:
    for step in steps:
        sys.stdout.write(f"==> [{step.name}] {' '.join(step.argv)}\n")
        result = subprocess.run(step.argv, cwd=repo_root, check=False)  # noqa: S603
        if result.returncode != 0:
            return result.returncode
    return 0


def select_ci_policy(
    repo_root: Path, *, event_name: str, base_sha: str | None
) -> dict[str, object]:
    """Compute fail-closed dual-CI selection output for ``deep-ci.yml``."""
    if event_name != "pull_request" or not base_sha or base_sha == _ZERO_SHA:
        return {
            "event": event_name,
            "run_e2e": True,
            "obligations": sorted(item.value for item in Obligation),
            "changed_count": 0,
            "reason": f"fail-closed for event={event_name}",
        }
    changed, ok = collect_changed_paths(repo_root, base_sha, include_worktree=False)
    if not ok:
        return {
            "event": event_name,
            "run_e2e": True,
            "obligations": sorted(item.value for item in Obligation),
            "changed_count": 0,
            "reason": "fail-closed: base diff unavailable",
        }
    plan = compose_obligations(changed)
    return {
        "event": event_name,
        "run_e2e": plan.includes(Obligation.WEB_E2E),
        "obligations": plan.as_sorted_list(),
        "changed_count": len(plan.changed_paths),
        "reason": "scoped pull_request diff",
    }


def _write_github_output(output_path: Path, payload: dict[str, object]) -> None:
    lines = [
        f"run_e2e={'true' if payload['run_e2e'] else 'false'}",
        f"obligations={json.dumps(payload['obligations'])}",
        f"changed_count={payload['changed_count']}",
    ]
    with output_path.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _handle_lease(args: argparse.Namespace) -> int:
    lease = IntegratorLease.for_repo(args.root)
    try:
        if args.lease_cmd == "status":
            record = lease.status()
            sys.stdout.write(
                json.dumps(record.to_dict() if record else None, indent=2) + "\n"
            )
            return 0
        if args.lease_cmd == "acquire":
            record = lease.acquire(
                args.holder, ttl_seconds=args.ttl, reason=args.reason
            )
            sys.stdout.write(json.dumps(record.to_dict(), indent=2) + "\n")
            return 0
        if args.lease_cmd == "renew":
            record = lease.renew(args.holder, ttl_seconds=args.ttl)
            sys.stdout.write(json.dumps(record.to_dict(), indent=2) + "\n")
            return 0
        if args.lease_cmd == "release":
            released = lease.release(args.holder)
            sys.stdout.write(json.dumps({"released": released}) + "\n")
            return 0
        evicted = lease.force_break(args.reason)
        sys.stdout.write(
            json.dumps({"evicted": evicted.to_dict() if evicted else None}) + "\n"
        )
        return 0
    except LeaseError as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="GoalX Agent Harness runner.")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    sub = parser.add_subparsers(dest="command", required=True)

    cc = sub.add_parser("check-changed")
    cc.add_argument("--base", default="main")
    cc.add_argument("--dry-run", action="store_true")
    cc.add_argument("--full", action="store_true")

    vp = sub.add_parser("verify-push")
    vp.add_argument("--base", default="main")
    vp.add_argument("--dry-run", action="store_true")

    cs = sub.add_parser("ci-select")
    cs.add_argument("--event", required=True)
    cs.add_argument("--base", default="")
    cs.add_argument("--output", type=Path, default=None)

    ls = sub.add_parser("lease")
    ls_sub = ls.add_subparsers(dest="lease_cmd", required=True)
    ls_sub.add_parser("status")
    acq = ls_sub.add_parser("acquire")
    acq.add_argument("--holder", required=True)
    acq.add_argument("--ttl", type=int, default=900)
    acq.add_argument("--reason", default="")
    ren = ls_sub.add_parser("renew")
    ren.add_argument("--holder", required=True)
    ren.add_argument("--ttl", type=int, default=900)
    rel = ls_sub.add_parser("release")
    rel.add_argument("--holder", required=True)
    brk = ls_sub.add_parser("break")
    brk.add_argument("--reason", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for the GoalX Agent Harness runner."""
    args = _build_parser().parse_args(argv)
    if args.command == "lease":
        return _handle_lease(args)

    if args.command == "ci-select":
        payload = select_ci_policy(
            args.root, event_name=args.event, base_sha=args.base or None
        )
        if args.output is not None:
            _write_github_output(args.output, payload)
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        return 0

    changed, ok = collect_changed_paths(args.root, args.base)
    if not ok:
        plan = ObligationPlan(
            changed_paths=tuple(changed), obligations=frozenset(Obligation)
        )
    else:
        plan = compose_obligations(changed)

    if args.command == "verify-push":
        plan = ObligationPlan(
            changed_paths=plan.changed_paths,
            obligations=plan.obligations | {Obligation.HARNESS_VALIDATE},
        )
        steps = build_command_plan(plan, scope=None, include_e2e=False)
    else:
        scope = (
            None if (args.full or not ok) else select_impact_scope(args.root, changed)
        )
        steps = build_command_plan(plan, scope=scope, include_e2e=False)

    if args.dry_run:
        sys.stdout.write(
            json.dumps(
                {
                    "changed_paths": list(plan.changed_paths),
                    "obligations": plan.as_sorted_list(),
                    "steps": [{"name": s.name, "cmd": list(s.argv)} for s in steps],
                },
                indent=2,
            )
            + "\n"
        )
        return 0
    return _execute_steps(args.root, steps)


if __name__ == "__main__":
    raise SystemExit(main())
