"""Wave 1 Ticket 04 tests: pyproject, tach/ty/polars, lock-free Parquet views."""

from __future__ import annotations

import select
import subprocess
import sys
import tomllib
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import duckdb
import polars as pl
import pytest

from goalx_backend import run_fingerprint, tasks
from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb, srct_tenure_silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_silver
from goalx_backend.db import connect, migrate
from goalx_backend.modelling import dc_model

REPO_ROOT = Path(__file__).resolve().parents[4]


def test_single_root_pyproject_without_win32() -> None:
    assert not (REPO_ROOT / "apps" / "backend" / "pyproject.toml").exists()
    root_cfg = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    assert root_cfg["build-system"]["build-backend"] == "hatchling.build"
    assert root_cfg["project"]["name"] == "goalx"
    deps = "\n".join(root_cfg["project"]["dependencies"])
    research_deps = "\n".join(
        item
        for item in root_cfg["dependency-groups"]["research"]
        if isinstance(item, str)
    )
    dev_deps = "\n".join(
        item for item in root_cfg["dependency-groups"]["dev"] if isinstance(item, str)
    )
    assert "polars==" in deps
    assert "openai>=" in deps
    assert "pyrate-limiter>=" in deps
    assert "lightgbm" not in deps
    assert "penaltyblog" not in deps
    assert "fastembed" not in deps
    assert "lightgbm>=" in research_deps
    assert "tach==" in dev_deps
    assert "ty==" in dev_deps
    uv_envs = root_cfg["tool"]["uv"]["environments"]
    assert all("win32" not in env for env in uv_envs)
    fp = run_fingerprint.build_run_fingerprint()
    assert set(fp["deps"]) == {"uv.lock", "pyproject.toml"}
    assert all(val is not None for val in fp["deps"].values())
    assert dc_model.implementation_versions()["goalx"] != "unknown"


def test_tach_toml_enforces_exact_acyclic_adr0008_boundaries() -> None:
    cfg = tomllib.loads((REPO_ROOT / "tach.toml").read_text())
    assert cfg["exact"] is True
    assert cfg["forbid_circular_dependencies"] is True
    assert cfg["ignore_type_checking_imports"] is False
    mods = {m["path"]: set(m.get("depends_on", [])) for m in cfg["modules"]}
    forbidden_upward: dict[str, set[str]] = {
        "goalx_backend.data.fixtures": {
            "goalx_backend.modelling",
            "goalx_backend.betting",
            "goalx_backend.evaluation",
            "goalx_backend.data.ingest",
            "goalx_backend.api",
            "goalx_backend.cli",
        },
        "goalx_backend.modelling": {
            "goalx_backend.betting",
            "goalx_backend.evaluation",
            "goalx_backend.api",
            "goalx_backend.cli",
        },
        "goalx_backend.betting": {
            "goalx_backend.evaluation",
            "goalx_backend.api",
            "goalx_backend.cli",
        },
        "goalx_backend.evaluation": {
            "goalx_backend.api",
            "goalx_backend.cli",
        },
    }
    for src, disallowed in forbidden_upward.items():
        for dep in mods[src]:
            assert not any(
                dep == bad or dep.startswith(f"{bad}.") for bad in disallowed
            ), f"ADR-0008 violation: {src} depends on {dep}"


def test_polars_scans_silver_parquet(tmp_path: Path) -> None:
    parquet_path = tmp_path / "sample.parquet"
    pl.DataFrame({"league": ["EPL", "EPL", "LL"], "goals": [2, 3, 1]}).write_parquet(
        parquet_path
    )
    out = (
        pl.scan_parquet(parquet_path)
        .group_by("league")
        .agg(pl.col("goals").sum().alias("total"))
        .sort("league")
        .collect()
    )
    assert out.to_dict(as_series=False) == {"league": ["EPL", "LL"], "total": [5, 1]}


def test_club_season_rows_skips_missing_or_null_league() -> None:
    teams = [
        {"team_id": 1, "name_cn": "A", "name_tw": "A", "name_en": "A"},
    ]
    rows = srct_tenure_silver.club_season_rows_from_bronze(
        {
            "missing": {"payload": {"teams": teams}},
            "null": {"payload": {"league": None, "teams": teams}},
        }
    )
    assert rows == []


@contextmanager
def _hold_duckdb_write_lock(duck_path: Path) -> Generator[None]:
    holder_code = (
        "import duckdb, sys; "
        "con = duckdb.connect(sys.argv[1]); "
        "con.execute('BEGIN TRANSACTION'); "
        "con.execute('CREATE TABLE IF NOT EXISTS _lock_probe (x INT)'); "
        "con.execute('INSERT INTO _lock_probe VALUES (1)'); "
        "print('LOCKED', flush=True); "
        "sys.stdin.readline(); "
        "con.close()"
    )
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", holder_code, str(duck_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        ready, _, _ = select.select([proc.stdout], [], [], 10.0)
        if not ready:
            stderr_text = proc.stderr.read() if proc.stderr is not None else ""
            raise AssertionError(
                f"lock holder did not become ready (rc={proc.poll()}): {stderr_text}"
            )
        line = proc.stdout.readline().strip()
        if line != "LOCKED":
            stderr_text = proc.stderr.read() if proc.stderr is not None else ""
            raise AssertionError(f"unexpected holder output {line!r}: {stderr_text}")
        yield
    finally:
        if proc.stdin is not None:
            try:
                proc.stdin.write("\n")
                proc.stdin.flush()
            except OSError:
                pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_lockfree_reader_succeeds_under_cross_process_duckdb_write_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus_root = tmp_path / "corpus's[dir]"
    db_path = tmp_path / "goalx's.db"
    settings = Settings(db_path=db_path, corpus_root=corpus_root)
    store = CorpusStore(corpus_root)
    store.ensure_tree()

    sqlite_conn = connect(db_path)
    try:
        migrate(sqlite_conn)
    finally:
        sqlite_conn.close()

    ds_dir = store.silver_path(srct.SRCT_PROVIDER, srct_silver.FIXTURE_DATASET)
    part_dir = ds_dir / "season=2025-2026"
    part_dir.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"match_id": [101, 102], "home_goals": [2, 0]}).write_parquet(
        part_dir / "part-0.parquet"
    )
    duck_path = corpus_duckdb.build_corpus_duckdb(store)

    with _hold_duckdb_write_lock(duck_path):
        # Direct persisted-file read-only open MUST fail against the writer process.
        with pytest.raises(duckdb.IOException):
            corpus_duckdb.connect(settings)
        # Lock-free :memory: Parquet reader MUST succeed immediately and stay read-only.
        # Default lock-free reader serves Parquet views without attaching SQLite
        # (prevents dual-libsqlite3 POSIX fcntl lock cancellation in-process).
        with corpus_duckdb.reader(settings) as con:
            assert con is not None
            assert con.execute(
                f"SELECT count(*) FROM {srct_silver.FIXTURE_DATASET}"
            ).fetchone() == (2,)
            assert corpus_duckdb.hist_matches_count(con) is None
        # Explicit attach_sqlite=True keeps cross-face CLI read-only ATTACH working.
        with corpus_duckdb.reader(settings, attach_sqlite=True) as con:
            assert con is not None
            row = con.execute(
                f"SELECT count(*) FROM {srct_silver.FIXTURE_DATASET}"
            ).fetchone()
            assert row == (2,)
            assert corpus_duckdb.hist_matches_count(con) is None
            with pytest.raises(duckdb.Error, match=r"(?i)read[- ]?only"):
                con.execute("CREATE TABLE goalx._should_fail (id INT)")
        # tasks.corpus_anchor (used by POST /api/v1/draw-sync/run) is also lock-free.
        monkeypatch.setattr(tasks, "get_settings", lambda: settings)
        with tasks.corpus_anchor() as anchor:
            assert anchor is not None
            assert anchor.execute(
                f"SELECT count(*) FROM {srct_silver.FIXTURE_DATASET}"
            ).fetchone() == (2,)


def test_lockfree_reader_degrades_to_none_without_creating_tmp(tmp_path: Path) -> None:
    corpus_root = tmp_path / "empty_corpus"
    db_path = tmp_path / "goalx.db"
    settings = Settings(db_path=db_path, corpus_root=corpus_root)
    with corpus_duckdb.reader(settings) as con:
        assert con is None
    assert not (corpus_root / "tmp").exists()
