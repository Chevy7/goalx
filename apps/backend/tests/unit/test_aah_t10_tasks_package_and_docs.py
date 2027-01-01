"""Ticket 10 verification: tasks/ package, polymarket replay split, and doc sync."""

from __future__ import annotations

import ast
import importlib
import multiprocessing
from pathlib import Path

from tooling.agent_harness.validate import validate_repo

from goalx_backend import schedules, tasks
from goalx_backend.evaluation import polymarket_replay as pmr

REPO_ROOT = Path(__file__).resolve().parents[4]
BACKEND_SRC = REPO_ROOT / "apps/backend/src/goalx_backend"

_MOVED_POLYMARKET_DEFS = (
    "simulate_vwap_fill",
    "replay_lead_lag_shadow",
    "synthesize_90m_3way_group",
    "compute_sharp_lead_lag",
    "VwapFillResult",
    "SharpMoveSignal",
    "ShadowReplayResult",
    "ThreeWayOverroundBand",
    "OutcomeEquivalenceQuote",
    "ThreeWaySynthesisResult",
)

_EXPECTED_TASKS_SUBMODULES = (
    "__init__.py",
    "_shared.py",
    "ingest.py",
    "materialize.py",
    "identity.py",
    "evaluation.py",
    "ops.py",
)

_EXPECTED_PUBLIC_TASKS = (
    "task_conn",
    "corpus_anchor",
    "jingcai_snapshot",
    "srct_night_run",
    "srct_shift_run",
    "srct_pre_salestop_fastlane",
    "srct_remat_run",
    "srct_deep_silver_run",
    "player_impact_remat_run",
    "gold_rebuild",
    "jc_silver_rebuild",
    "morning_materialize_run",
    "mapping_sync",
    "identity_reconcile_run",
    "identity_observe_run",
    "identity_recompute_audit",
    "cutover_recompute_audit",
    "identity_impact",
    "baseline_replay_audit",
    "baseline_freeze",
    "auto_paper",
    "settlement_sweep",
    "anchor_sentinel_capture",
    "anchor_sentinel_weekly",
    "polymarket_shadow_sync",
    "fotmob_sync",
    "weather_sync",
    "core_backup",
    "pricing_confirm",
)


def _resolve_entrypoints_in_spawn(
    entrypoints: list[tuple[str, str]],
) -> list[tuple[str, str, bool]]:
    """Resolve every ``module:attr`` entrypoint inside a fresh spawn process."""
    results: list[tuple[str, str, bool]] = []
    for key, ep in entrypoints:
        mod_name, attr_name = ep.split(":", 1)
        mod = importlib.import_module(mod_name)
        target = getattr(mod, attr_name)
        results.append((key, ep, callable(target)))
    return results


def test_all_build_job_entrypoints_resolve_in_spawn() -> None:
    jobs = schedules.build_jobs()
    assert len(jobs) == 48
    entrypoints = [(key, job.entrypoint) for key, job in jobs.items()]

    ctx = multiprocessing.get_context("spawn")
    with ctx.Pool(processes=1) as pool:
        resolved = pool.apply(_resolve_entrypoints_in_spawn, (entrypoints,))

    assert len(resolved) == len(jobs)
    non_callable = [(k, ep) for k, ep, ok in resolved if not ok]
    assert non_callable == []


def test_tasks_is_decomposed_package_with_full_public_surface() -> None:
    monolith = BACKEND_SRC / "tasks.py"
    pkg_dir = BACKEND_SRC / "tasks"
    assert not monolith.exists(), "monolith tasks.py must be removed"
    assert pkg_dir.is_dir()
    for name in _EXPECTED_TASKS_SUBMODULES:
        assert (pkg_dir / name).is_file(), f"missing tasks submodule: {name}"

    assert Path(tasks.__file__ or "").resolve() == (pkg_dir / "__init__.py").resolve()
    for sym in _EXPECTED_PUBLIC_TASKS:
        assert callable(getattr(tasks, sym)), f"missing or non-callable tasks.{sym}"


def test_polymarket_ingest_has_no_replay_or_vwap_definitions() -> None:
    pm_path = BACKEND_SRC / "data/ingest/polymarket.py"
    tree = ast.parse(pm_path.read_text(encoding="utf-8"))
    defined = {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    leaked = sorted(set(_MOVED_POLYMARKET_DEFS) & defined)
    assert leaked == [], (
        f"pure replay/VWAP defs still in ingest/polymarket.py: {leaked}"
    )

    for name in _MOVED_POLYMARKET_DEFS:
        assert hasattr(pmr, name), f"missing {name} in evaluation.polymarket_replay"


def test_authoritative_docs_validate_and_have_no_stale_schedule_refs() -> None:
    errors = validate_repo(REPO_ROOT)
    assert errors == [], f"harness validate errors: {errors}"

    for rel in ("docs/ARCHITECTURE.md", "docs/data-flow.md", "docs/RUNBOOK.md"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "21:33" not in text, f"stale 21:33 reference found in {rel}"
        assert "33 12,16,21" not in text, f"stale evening freeze cron found in {rel}"
        assert "4201" not in text, f"stale Prefect 4201 port reference found in {rel}"
        assert "5,10,20,25,35,40,50,55 * * * *" in text, (
            f"missing staggered fastlane cron in {rel}"
        )
        assert "endogenous_match_features" in text, (
            f"missing standalone endogenous_match_features view doc in {rel}"
        )

    runbook = (REPO_ROOT / "docs/RUNBOOK.md").read_text(encoding="utf-8")
    assert "| `srct-pre-salestop-fastlane` | `*/5 * * * *`" not in runbook
    assert "原 `10/55/5/40/50 8 * * *`" not in runbook
    assert "runtime/scheduler_heartbeat.json" in runbook
    assert "org.goalx.watchdog" in runbook
    assert "--apac-lookback-days 120" in runbook


def test_ex_r6_required_runs_and_schedule_topology_self_consistent() -> None:
    from goalx_backend.data import identity_ledger

    all_jobs = schedules.build_jobs()
    enabled_jobs = {job.key: job for job in schedules.select_jobs()}
    assert "morning-materialize" in enabled_jobs
    morning_cron = enabled_jobs["morning-materialize"].cron
    assert morning_cron == "5 8 * * *"

    morning_merged_keys = {"srct-remat", "gold-rebuild"}
    for run_name, expected_cron in identity_ledger.REQUIRED_RUNS:
        assert run_name in all_jobs, f"REQUIRED_RUNS entry {run_name} missing from jobs"
        assert all_jobs[run_name].cron == expected_cron
        if run_name in morning_merged_keys:
            assert expected_cron == morning_cron
            assert run_name not in enabled_jobs
        else:
            assert run_name in enabled_jobs
            assert enabled_jobs[run_name].cron == expected_cron

    assert "morning-materialize" in all_jobs["identity-reconcile"].catchup_after
    assert (
        all_jobs["srct-pre-salestop-fastlane"].cron == "5,10,20,25,35,40,50,55 * * * *"
    )
