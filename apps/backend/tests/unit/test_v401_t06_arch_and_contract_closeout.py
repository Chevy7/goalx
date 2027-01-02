"""v4.0.1 Ticket 06 closeout tests (Ex-H6, Seams 1 & 2).

Covers:
1. Decoupling ``api.polymarket`` and ``api.ops`` from ``goalx_backend.evaluation``
   (R-12a) while preserving runtime HTTP behavior on five-domain v2 storage and
   ``evaluation`` re-exports.
2. Zero internal production imports of ``goalx_backend.modelling.team_align``
   while keeping the compatibility shim working for external scripts (R-12b).
3. Flat split of ``api/pool.py`` so each module stays ``<= 800`` LOC while
   preserving all pool routes with BOTH ``/api/v1/pool-states`` and
   ``/api/v1/pool/states`` documented in OpenAPI (zero hidden routes, zero
   ``sys.modules`` reflection) (R-12c).
4. Removal of retired ``POST /api/v1/fixtures/{fixture_id}/join`` and
   ``ManualJoinPayload`` from FastAPI and OpenAPI while preserving
   ``GET /api/v1/status`` and ``GET /api/v1/fixtures/{fixture_id}/had-quote``
   (R-13).
"""

from __future__ import annotations

import ast
import importlib.util
import json
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import pool as pool_store
from goalx_backend.db import connect
from goalx_backend.evaluation import anchor_sentinel
from goalx_backend.main import create_app
from goalx_backend.models import MatchCodeInput
from goalx_backend.storage_layout import StorageLayout
from goalx_backend.storage_schemas import init_storage_v2

_REPO_ROOT = Path(__file__).resolve().parents[4]
_SRC_ROOT = _REPO_ROOT / "apps" / "backend" / "src" / "goalx_backend"
_TACH_TOML = _REPO_ROOT / "tach.toml"


def _imported_modules(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            for alias in node.names:
                imported.add(f"{node.module}.{alias.name}")
    return imported


def _tach_depends_map() -> dict[str, list[str]]:
    raw = tomllib.loads(_TACH_TOML.read_text(encoding="utf-8"))
    return {
        str(mod["path"]): [str(dep) for dep in mod.get("depends_on", [])]
        for mod in raw.get("modules", [])
    }


def _init_v2_settings(tmp_path: Path) -> Settings:
    state_root = tmp_path / "v2state"
    lake_root = tmp_path / "lake"
    layout = StorageLayout(
        state_root=state_root,
        lake_root=lake_root,
        backup_dir=tmp_path / "backups",
        observations_dir=tmp_path / "observations",
    )
    init_storage_v2(layout)
    return Settings(
        db_path=layout.workstation_db_path,
        research_db_path=layout.catalog_db_path,
        corpus_root=lake_root,
        backup_dir=tmp_path / "backups",
        observations_dir=tmp_path / "observations",
    )


def test_polymarket_and_ops_api_decoupled_from_evaluation_at_runtime_and_tach(
    tmp_path: Path,
) -> None:
    """Ex-H6 / R-12a: api.polymarket & api.ops drop evaluation edges and work on v2."""
    deps_map = _tach_depends_map()
    assert "goalx_backend.evaluation" not in deps_map["goalx_backend.api.polymarket"]
    assert "goalx_backend.evaluation" not in deps_map["goalx_backend.api.ops"]

    for api_rel in ("api/polymarket.py", "api/ops.py"):
        imports = _imported_modules(_SRC_ROOT / api_rel)
        leaked = sorted(m for m in imports if m.startswith("goalx_backend.evaluation"))
        assert leaked == [], f"{api_rel} still imports evaluation: {leaked}"

    from goalx_backend.data import polymarket_replay as data_pmr
    from goalx_backend.evaluation import polymarket_markout as eval_pmm

    assert hasattr(data_pmr, "MakerTakerReplayConfig")
    assert eval_pmm.MakerTakerReplayConfig is data_pmr.MakerTakerReplayConfig

    settings = _init_v2_settings(tmp_path)
    conn = connect(settings.db_path, writable_peers=True)
    try:
        comp_id = fx_store.upsert_competition(conn, "英超")
        home_id = fx_store.upsert_team(conn, "Arsenal")
        away_id = fx_store.upsert_team(conn, "Chelsea")
        fid = fx_store.upsert_fixture(
            conn,
            comp_id,
            "2026-11-07T15:00:00+00:00",
            home_id,
            away_id,
        )
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=fid,
                kind="jingcai",
                business_date="2026-11-07",
                code="001",
                source_match_id="20261107001",
            ),
        )
        conn.commit()

        iso_year, iso_week = anchor_sentinel.iso_week_of_kickoff(
            "2026-11-07T15:00:00+00:00"
        )
        report = anchor_sentinel.compute_week(
            conn,
            iso_year,
            iso_week,
            srct_reader=lambda _row: (2.10, 3.40, 3.50),
            now=datetime(2026, 11, 9, 1, 0, tzinfo=UTC),
        )
        assert report["iso_year"] == iso_year
        assert report["iso_week"] == iso_week
    finally:
        conn.close()

    with TestClient(create_app(settings=settings)) as client:
        pm_ok = client.get(
            "/api/v1/polymarket/markout-lab",
            params={
                "cancel_latency_seconds": 1.5,
                "reaction_delay_seconds": 2.5,
                "order_size_usdc": 120.0,
            },
        )
        assert pm_ok.status_code == 200
        pm_body = pm_ok.json()
        assert pm_body["status"] == "insufficient_tape"
        assert pm_body["cancel_latency_seconds"] == 1.5
        assert pm_body["reaction_delay_seconds"] == 2.5

        pm_bad = client.get(
            "/api/v1/polymarket/markout-lab",
            params={"cancel_latency_seconds": 0.0},
        )
        assert pm_bad.status_code == 422

        anchors_resp = client.get("/api/v1/ops/anchors", params={"days": 3})
        assert anchors_resp.status_code == 200
        anchors_body = anchors_resp.json()
        axes_by_key = {row["axis"]: row for row in anchors_body["weekly_axes"]}
        assert set(anchor_sentinel.AXES) <= set(axes_by_key)
        assert axes_by_key[anchor_sentinel.AXIS_COVERAGE_ANCHOR]["iso_year"] == iso_year
        assert axes_by_key[anchor_sentinel.AXIS_COVERAGE_ANCHOR]["iso_week"] == iso_week


def test_zero_internal_imports_of_team_align_shim_while_shim_stays_compatible() -> None:
    """Ex-H6 / R-12b: zero internal imports or tach edges to modelling.team_align."""
    shim_path = _SRC_ROOT / "modelling" / "team_align.py"
    assert shim_path.is_file()

    offenders: list[str] = []
    for py_file in sorted(_SRC_ROOT.rglob("*.py")):
        if py_file == shim_path or "__pycache__" in py_file.parts:
            continue
        imports = _imported_modules(py_file)
        if any(
            m == "goalx_backend.modelling.team_align"
            or m.startswith("goalx_backend.modelling.team_align.")
            for m in imports
        ):
            offenders.append(str(py_file.relative_to(_SRC_ROOT)))
    assert offenders == [], (
        f"Internal modules still import team_align shim: {offenders}"
    )

    deps_map = _tach_depends_map()
    tach_offenders = [
        mod_path
        for mod_path, deps in sorted(deps_map.items())
        if "goalx_backend.modelling.team_align" in deps
    ]
    assert tach_offenders == [], (
        f"tach.toml modules still depend on modelling.team_align: {tach_offenders}"
    )

    # Adjacent boundary (Ex-H6): external scripts importing shim still work
    from goalx_backend.data import team_aliases
    from goalx_backend.modelling import team_align as shim_mod

    for symbol in (
        "ALIGNMENT_DEGRADED_COVERAGE",
        "NameIndex",
        "alias_index",
        "match_model_team",
        "team_aliases_watermark",
        "trusted_alias_sets",
    ):
        assert getattr(shim_mod, symbol) is getattr(team_aliases, symbol)


def test_pool_api_flat_split_under_800_loc_and_preserves_routes(
    tmp_path: Path,
) -> None:
    """Ex-H6 / R-12c: api/pool.py flat split <= 800 LOC with all pool routes intact."""
    pool_py = _SRC_ROOT / "api" / "pool.py"
    pool_cmds_py = _SRC_ROOT / "api" / "pool_commands.py"
    assert pool_py.is_file()
    assert pool_cmds_py.is_file(), "Expected flat api/pool_commands.py split module"

    for path in (pool_py, pool_cmds_py):
        loc = len(path.read_text(encoding="utf-8").splitlines())
        assert loc <= 800, f"{path.name} exceeds 800 LOC ({loc} lines)"

    hygiene_path = _REPO_ROOT / "tooling" / "quality" / "package_hygiene.py"
    spec = importlib.util.spec_from_file_location("package_hygiene", hygiene_path)
    assert spec is not None
    assert spec.loader is not None
    hygiene_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hygiene_mod)
    assert hygiene_mod.check_package_hygiene(_SRC_ROOT) == []

    settings = _init_v2_settings(tmp_path)
    conn = connect(settings.db_path, writable_peers=True)
    try:
        pid = pool_store.upsert_pool_period(
            conn, "htft6", "26050", "2027-01-05T14:00:00+00:00"
        )
        pool_store.replace_pool_matches(
            conn,
            pid,
            [
                pool_store.PoolMatchInput(
                    match_seq=seq,
                    source_match_id=None,
                    league="英超",
                    kickoff_utc="2027-01-05T19:45:00+00:00",
                    home_team=f"Home{seq}",
                    away_team=f"Away{seq}",
                    euro_odds=(2.10, 3.30, 3.40),
                )
                for seq in range(1, 7)
            ],
        )
        conn.commit()
    finally:
        conn.close()

    with TestClient(create_app(settings=settings)) as client:
        openapi_doc = client.get("/openapi.json").json()
        assert "/api/v1/pool-states" in openapi_doc["paths"]
        assert "/api/v1/pool/states" in openapi_doc["paths"]
        op_primary = openapi_doc["paths"]["/api/v1/pool-states"]["post"]["operationId"]
        op_alias = openapi_doc["paths"]["/api/v1/pool/states"]["post"]["operationId"]
        assert op_primary != op_alias

        pool_cmds_imports = _imported_modules(pool_cmds_py)
        assert "sys" not in pool_cmds_imports

        periods_resp = client.get(
            "/api/v1/pool/periods", params={"market_code": "htft6"}
        )
        assert periods_resp.status_code == 200
        assert [p["period_no"] for p in periods_resp.json()] == ["26050"]

        sync_status = client.get("/api/v1/pool-sync/status")
        assert sync_status.status_code == 200
        assert sync_status.json()["period_count"] == 1

        state_resp = client.post(
            "/api/v1/pool-states",
            json={
                "period_no": "26050",
                "market_code": "htft6",
                "rollover_in": 250000.0,
            },
        )
        assert state_resp.status_code == 201
        assert state_resp.json()["imported"] is True

        alias_resp = client.post(
            "/api/v1/pool/states",
            json={
                "period_no": "26050",
                "market_code": "htft6",
                "rollover_in": 360000.0,
            },
        )
        assert alias_resp.status_code == 200
        assert alias_resp.json()["imported"] is True

        detail_resp = client.get(
            "/api/v1/pool/periods/26050", params={"market_code": "htft6"}
        )
        assert detail_resp.status_code == 200
        detail_body = detail_resp.json()
        assert detail_body["state"]["rollover_in"] == 360000.0
        assert [s["code"] for s in detail_body["matches"][0]["selections"]] == [
            "hh",
            "hd",
            "ha",
            "dh",
            "dd",
            "da",
            "ah",
            "ad",
            "aa",
        ]


def test_retired_manual_join_route_removed_while_status_and_had_quote_preserved(
    tmp_path: Path,
) -> None:
    """Ex-H6 / R-13: /fixtures/{id}/join retired; /status & /had-quote preserved."""
    settings = _init_v2_settings(tmp_path)
    conn = connect(settings.db_path, writable_peers=True)
    try:
        comp_id = fx_store.upsert_competition(conn, "英超")
        home_id = fx_store.upsert_team(conn, "Liverpool")
        away_id = fx_store.upsert_team(conn, "Everton")
        fid = fx_store.upsert_fixture(
            conn,
            comp_id,
            "2027-01-10T15:00:00+00:00",
            home_id,
            away_id,
        )
        conn.commit()
    finally:
        conn.close()

    app = create_app(settings=settings)
    schema = app.openapi()
    assert "/api/v1/fixtures/{fixture_id}/join" not in schema["paths"]
    assert "ManualJoinPayload" not in schema.get("components", {}).get("schemas", {})
    assert "/api/v1/status" in schema["paths"]
    assert "/api/v1/fixtures/{fixture_id}/had-quote" in schema["paths"]

    contract_json = json.loads(
        (_REPO_ROOT / "contracts" / "openapi" / "v1.json").read_text(encoding="utf-8")
    )
    assert "/api/v1/fixtures/{fixture_id}/join" not in contract_json["paths"]
    assert "ManualJoinPayload" not in contract_json.get("components", {}).get(
        "schemas", {}
    )

    with TestClient(app) as client:
        join_resp = client.post(
            f"/api/v1/fixtures/{fid}/join",
            json={"event_id": "evt-retired", "sport_key": "soccer_epl"},
        )
        assert join_resp.status_code in {404, 405}

        status_resp = client.get("/api/v1/status")
        assert status_resp.status_code == 200
        assert status_resp.json()["app_name"] == settings.app_name

        quote_resp = client.get(
            f"/api/v1/fixtures/{fid}/had-quote",
            params={"as_of": "2027-01-10T12:00:00+00:00"},
        )
        assert quote_resp.status_code == 200
        quote_body = quote_resp.json()
        assert quote_body["fixture_id"] == fid
        assert "status" in quote_body
        assert "jc_odds" in quote_body


def test_zero_raw_pragma_sql_in_fixtures_api_and_readonly_dep_in_stake_advice(
    tmp_path: Path,
) -> None:
    """Standards #2 & Smell #1: zero db.execute in api/fixtures.py; ReadOnlyDbDep."""
    from fastapi.routing import APIRoute

    from goalx_backend import db as db_mod
    from goalx_backend.api import bets as bets_api
    from goalx_backend.api import deps as api_deps

    # 1. Zero hidden API routes (include_in_schema=False) on any /api/* endpoint:
    settings = _init_v2_settings(tmp_path)
    app = create_app(settings=settings)
    hidden_api_routes = [
        route.path
        for route in app.routes
        if isinstance(route, APIRoute)
        and route.path.startswith("/api/")
        and not route.include_in_schema
    ]
    assert hidden_api_routes == []

    # 2. Zero .execute(...) calls in api/fixtures.py; db.reference_db_path works:
    fixtures_py = _SRC_ROOT / "api" / "fixtures.py"
    fixtures_tree = ast.parse(
        fixtures_py.read_text(encoding="utf-8"), filename=str(fixtures_py)
    )
    execute_lines = [
        node.lineno
        for node in ast.walk(fixtures_tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "execute"
    ]
    assert execute_lines == [], f"Raw .execute() in api/fixtures.py: {execute_lines}"

    conn = connect(settings.db_path, readonly=True)
    try:
        ref_path = db_mod.reference_db_path(conn, fallback_db_path=settings.db_path)
        expected_ref = (
            settings.db_path.parent.parent / "reference" / "reference.sqlite"
        ).resolve()
        assert ref_path is not None
        assert ref_path.resolve() == expected_ref
    finally:
        conn.close()

    legacy_conn = connect(tmp_path / "legacy.db")
    try:
        assert (
            db_mod.reference_db_path(
                legacy_conn, fallback_db_path=tmp_path / "legacy.db"
            )
            is None
        )
        assert (
            db_mod.reference_db_path(legacy_conn, fallback_db_path=settings.db_path)
            == settings.db_path.parent.parent / "reference" / "reference.sqlite"
        )
    finally:
        legacy_conn.close()

    # 3. stake_advice uses ReadOnlyDbDep and api/bets.py does not import db.connect:
    bets_imports = _imported_modules(_SRC_ROOT / "api" / "bets.py")
    assert "goalx_backend.db.connect" not in bets_imports
    stake_route = next(
        route
        for route in bets_api.router.routes
        if isinstance(route, APIRoute) and route.path == "/api/v1/stake-advice"
    )
    dep_calls = [d.call for d in stake_route.dependant.dependencies]
    assert api_deps.get_readonly_db in dep_calls
