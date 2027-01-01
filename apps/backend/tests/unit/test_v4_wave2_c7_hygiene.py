"""v4 Wave 2 focused tests for Ticket 07 (Ex-C7).

Covers package hygiene, GoalxError single-root hierarchy, HandicapLine polarity,
and RFC 9457 FastAPI error responses.
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
from fastapi.testclient import TestClient

from goalx_backend.config import Settings
from goalx_backend.data.kernel_reads import srct_ah_line_to_kernel
from goalx_backend.data.propline_proof import _spreads_quote
from goalx_backend.db import connect, migrate
from goalx_backend.errors import GoalxError
from goalx_backend.handicap import HandicapLine, InvalidHandicapLineError
from goalx_backend.main import create_app

_REPO_ROOT = Path(__file__).resolve().parents[4]
_SRC_ROOT = _REPO_ROOT / "apps" / "backend" / "src" / "goalx_backend"
_HYGIENE_PATH = _REPO_ROOT / "tooling" / "quality" / "package_hygiene.py"


def _load_hygiene() -> ModuleType:
    spec = importlib.util.spec_from_file_location("package_hygiene", _HYGIENE_PATH)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_package_hygiene_passes_repo_and_flags_violations(tmp_path: Path) -> None:
    hygiene = _load_hygiene()
    assert hygiene.check_package_hygiene(_SRC_ROOT) == []

    bad = tmp_path / "pkg"
    bad.mkdir()
    (bad / "foo_helpers.py").write_text("x = 1\n", encoding="utf-8")
    (bad / "bar_v2.py").write_text(
        "class OrphanError(ValueError):\n    pass\n",
        encoding="utf-8",
    )
    (bad / "dup_a.py").write_text(
        "class GoalxError(Exception):\n    pass\n"
        "class ClashError(GoalxError):\n    pass\n",
        encoding="utf-8",
    )
    (bad / "dup_b.py").write_text(
        "class ClashError(GoalxError):\n    pass\n",
        encoding="utf-8",
    )

    violations = hygiene.check_package_hygiene(bad)
    joined = "\n".join(violations)
    assert "foo_helpers.py" in joined
    assert "bar_v2.py" in joined
    assert "OrphanError" in joined
    assert "ClashError" in joined


def test_all_custom_exceptions_inherit_goalx_error() -> None:
    # Sanity check direct AST + runtime root contract
    hygiene = _load_hygiene()
    name_v, all_classes = hygiene._scan_sources(_SRC_ROOT)
    assert name_v == []
    is_exc, inherits_goalx = hygiene._classify_exceptions(all_classes)
    custom = {name for name in all_classes if name in is_exc and name != "GoalxError"}
    assert len(custom) >= 40
    assert custom <= inherits_goalx

    # Confirm concrete runtime class check
    assert issubclass(InvalidHandicapLineError, GoalxError)
    # Double-check GoalxError is importable and AST-visible
    tree = ast.parse((_SRC_ROOT / "errors.py").read_text(encoding="utf-8"))
    assert any(
        isinstance(n, ast.ClassDef) and n.name == "GoalxError" for n in ast.walk(tree)
    )


def test_handicap_line_polarity_and_boundary_conversion() -> None:
    srct_give_one = HandicapLine.from_srct_concede(+1.0)
    std_give_one = HandicapLine.from_standard(-1.0)
    assert srct_give_one == std_give_one == HandicapLine(standard_line=-1.0)
    assert srct_give_one.srct_concede == 1.0
    assert srct_give_one.srct_home_concede == 1.0
    assert srct_give_one.home_adjusted_margin(1, 0) == 0.0
    assert srct_give_one.home_adjusted_margin(2, 0) == 1.0

    srct_recv_half = HandicapLine.from_srct_concede(-0.5)
    std_recv_half = HandicapLine.from_standard(+0.5)
    assert srct_recv_half == std_recv_half == HandicapLine(standard_line=0.5)
    margin = srct_recv_half.home_adjusted_margin(0, 0)
    assert margin == 0.5
    assert margin > 0.0

    assert HandicapLine.from_srct_concede(-0.0).standard_line == 0.0
    assert srct_ah_line_to_kernel(1.0) == -1.0
    assert srct_ah_line_to_kernel(-0.5) == 0.5
    assert srct_ah_line_to_kernel(0.0) == 0.0
    assert srct_ah_line_to_kernel(0.33) is None

    with pytest.raises(InvalidHandicapLineError):
        HandicapLine.from_standard(0.33)
    with pytest.raises(InvalidHandicapLineError):
        HandicapLine.from_standard(float("nan"))

    # PropLine boundary normalizes standard home spread via HandicapLine
    market = {
        "key": "spreads",
        "line_type": "main",
        "outcomes": [
            {
                "name": "Arsenal",
                "side": "home",
                "point": -1.0,
                "price": 1.95,
                "book_version": "1",
            },
            {
                "name": "Chelsea",
                "side": "away",
                "point": 1.0,
                "price": 1.95,
                "book_version": "1",
            },
        ],
    }
    quote = _spreads_quote(market, "arsenal", "chelsea")
    assert quote is not None
    assert quote.line == std_give_one.standard_line == -1.0

    bad_market = {
        "key": "spreads",
        "line_type": "main",
        "outcomes": [
            {
                "name": "Arsenal",
                "side": "home",
                "point": -0.33,
                "price": 1.95,
                "book_version": "1",
            },
            {
                "name": "Chelsea",
                "side": "away",
                "point": 0.33,
                "price": 1.95,
                "book_version": "1",
            },
        ],
    }
    assert _spreads_quote(bad_market, "arsenal", "chelsea") is None


def test_fastapi_goalx_error_and_rfc9457_validation_handlers(tmp_path: Path) -> None:
    db_path = tmp_path / "workstation.sqlite"
    conn = connect(db_path)
    migrate(conn)
    conn.execute(
        "INSERT INTO competitions (id, name, tier, created_at) "
        "VALUES (1, 'Premier League', 'tier1', '2027-01-01T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO teams (id, canonical_name, created_at) VALUES "
        "(1, 'Arsenal', '2027-01-01T00:00:00+00:00'), "
        "(2, 'Chelsea', '2027-01-01T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO fixtures (id, competition_id, kickoff_utc, home_team_id, "
        "away_team_id) VALUES (1, 1, '2027-01-05T19:00:00+00:00', 1, 2)"
    )
    conn.commit()
    conn.close()

    settings = Settings(db_path=db_path, corpus_root=tmp_path / "corpus")
    app = create_app(settings)
    client = TestClient(app)

    # 1. Domain exception -> 422 with stable SCREAMING_SNAKE_CASE error_code
    parlay_resp = client.post(
        "/api/v1/bets",
        json={
            "mode": "paper",
            "stake": 10,
            "allow_manual_price": True,
            "legs": [
                {
                    "fixture_id": 1,
                    "market_code": "had",
                    "selection_code": "h",
                    "locked_odds": 2.0,
                },
                {
                    "fixture_id": 1,
                    "market_code": "ttg",
                    "selection_code": "2",
                    "locked_odds": 3.5,
                },
            ],
        },
    )
    assert parlay_resp.status_code == 400
    parlay_body = parlay_resp.json()
    assert parlay_body["error_code"] == "SAME_FIXTURE_PARLAY"
    assert parlay_body["type"] == "urn:goalx:error:same_fixture_parlay"
    assert parlay_body["status"] == 400
    assert "重复出现在串关中" in parlay_body["detail"]

    # 2. RequestValidationError -> 422 with RFC 9457 errors[*].pointer
    bad_resp = client.post("/api/v1/bets", json={"mode": "invalid", "stake": -1})
    assert bad_resp.status_code == 422
    bad_body = bad_resp.json()
    assert bad_body["error_code"] == "VALIDATION_ERROR"
    assert bad_body["status"] == 422
    pointers = [e["pointer"] for e in bad_body["errors"]]
    assert any("mode" in p for p in pointers)
    assert isinstance(bad_body["detail"], list)
