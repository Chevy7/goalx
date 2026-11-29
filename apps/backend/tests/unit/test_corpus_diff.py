"""两层语料前后差分测试（票 04）：Silver 欧赔 / Gold 特征 / 自算 Elo。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from goalx_backend.data.ingest import corpus_diff as cd

KICK = datetime(2025, 1, 1, 19, 0, tzinfo=UTC)


def _row(sid: str, order: int, **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "sid": sid,
        "bookmaker_id": "book-a",
        "market": "1x2",
        "published_at": KICK - timedelta(days=1, minutes=order),
        "observed_at": KICK + timedelta(days=30),
        "source_order": order,
        "kickoff": KICK,
        "odds_home": 2.1,
        "odds_draw": 3.4,
        "odds_away": 3.6,
        "kelly_home": None,
        "kelly_draw": None,
        "kelly_away": None,
        "line_raw": None,
        "line": None,
        "home_water": None,
        "away_water": None,
        "minute": -1440 + order,
        "score": "",
        "status": "",
        "competition": "英超",
        "season": "2024-25",
    }
    row.update(overrides)
    return row


BEFORE = [
    _row("u", 0),
    _row("c", 1),
    _row("c", 2),
    _row("c", 3),
    _row("c", 4),
    _row("c", 5),
    _row("c", 7),
    _row("g", 0, published_at=KICK - timedelta(days=400)),
    _row("x", 0),
]
AFTER = [
    _row("u", 0),
    _row("c", 1, published_at=KICK - timedelta(days=2)),  # 重定年
    _row("c", 2, odds_home=2.2),  # 价格变
    _row("c", 3, observed_at=KICK + timedelta(days=40)),  # 仅观测时刻变
    _row("c", 4, kickoff=KICK + timedelta(hours=1)),  # 仅归属变
    _row("c", 6),  # 新增行
    _row("c", 7),  # 不变
    _row("g", 0, published_at=KICK - timedelta(days=2)),  # 远期行重定年回开球前
    _row("y", 0, competition="西甲", season="2016-17"),
    _row("y", 1, competition="西甲", season="2016-17"),
]


_TZ = pa.timestamp("us", tz="UTC")
#: 与生产银层同名同型的列（全 None 的列要显式给类型，否则落成 null 类型）
_SCHEMA = pa.schema(
    [
        pa.field("sid", pa.string()),
        pa.field("bookmaker_id", pa.string()),
        pa.field("market", pa.string()),
        pa.field("published_at", _TZ),
        pa.field("observed_at", _TZ),
        pa.field("source_order", pa.int32()),
        pa.field("kickoff", _TZ),
        pa.field("odds_home", pa.float64()),
        pa.field("odds_draw", pa.float64()),
        pa.field("odds_away", pa.float64()),
        pa.field("kelly_home", pa.float64()),
        pa.field("kelly_draw", pa.float64()),
        pa.field("kelly_away", pa.float64()),
        pa.field("line_raw", pa.string()),
        pa.field("line", pa.float64()),
        pa.field("home_water", pa.float64()),
        pa.field("away_water", pa.float64()),
        pa.field("minute", pa.int16()),
        pa.field("score", pa.string()),
        pa.field("status", pa.string()),
        pa.field("competition", pa.string()),
        pa.field("season", pa.string()),
    ]
)


def _write_odds(root: Path, rows: list[dict[str, Any]]) -> Path:
    for (competition, season), group in sorted(
        _grouped(rows).items(), key=lambda item: str(item[0])
    ):
        part = root / f"season={season}" / f"competition={competition}"
        part.mkdir(parents=True)
        pq.write_table(group, part / "data.parquet")
    (root / "_meta.json").write_text('{"silver_version": "x", "built_at": "t"}')
    return root


def _grouped(rows: list[dict[str, Any]]) -> dict[tuple[str, str], pa.Table]:
    out: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        out.setdefault((str(row["competition"]), str(row["season"])), []).append(row)
    return {
        key: pa.Table.from_pylist(group).cast(_SCHEMA) for key, group in out.items()
    }


@pytest.fixture
def odds_dirs(tmp_path: Path) -> tuple[Path, Path]:
    return _write_odds(tmp_path / "before", BEFORE), _write_odds(
        tmp_path / "after", AFTER
    )


def test_odds_diff_row_kinds_and_sids(
    tmp_path: Path, odds_dirs: tuple[Path, Path]
) -> None:
    """整场去向与行级去向各一例：重定年/价格/观测/归属/新增/删除分开计，
    只在一侧的场整场计新增/删除；远期行前后对照。"""
    summary, rows = cd.diff_layer("odds", *odds_dirs, temp_dir=tmp_path / "tmp")
    assert summary["sids"] == {
        "sid_added": 1,
        "sid_removed": 1,
        "sid_unchanged": 1,
        "sid_changed": 2,
    }
    assert summary["rows"] == {
        "n_before": 9,
        "n_after": 10,
        "added": 3,
        "removed": 2,
        "redated": 2,
        "value_changed": 1,
        "observed_changed": 1,
        "meta_changed": 1,
        "unchanged": 2,
    }
    assert summary["far_rows"] == {
        "rows_before": 1,
        "rows_after": 0,
        "sids_before": 1,
        "sids_after": 0,
        "sids_resolved": 1,
        "sids_new_far": 0,
    }
    by_sid = {str(row["sid"]): row for row in rows}
    assert (by_sid["c"]["redated"], by_sid["c"]["value_changed"]) == (1, 1)
    assert (by_sid["c"]["observed_changed"], by_sid["c"]["meta_changed"]) == (1, 1)
    assert (by_sid["c"]["added"], by_sid["c"]["removed"], by_sid["c"]["unchanged"]) == (
        1,
        1,
        1,
    )
    assert by_sid["y"]["added"] == 2
    assert by_sid["y"]["n_before"] == 0
    assert by_sid["x"]["removed"] == 1
    assert by_sid["x"]["n_after"] == 0
    assert (by_sid["g"]["far_before"], by_sid["g"]["far_after"]) == (1, 0)
    assert by_sid["g"]["redated"] == 1
    assert summary["by_competition"]["西甲"] == {
        "added": 2,
        "removed": 0,
        "redated": 0,
        "value_changed": 0,
    }
    assert summary["by_season"]["2016-17"]["added"] == 2
    assert summary["meta_before"]["silver_version"] == "x"
    assert [row["sid"] for row in summary["outlier_sids"]] == ["g"]


def test_odds_diff_identical_sides_is_all_unchanged(
    tmp_path: Path, odds_dirs: tuple[Path, Path]
) -> None:
    """before=after：逐场全不变（快照自测口径），远期行两侧相同。"""
    before, _after = odds_dirs
    summary, rows = cd.diff_layer(
        "odds", before, before, temp_dir=tmp_path / "tmp", chunk_sids=2
    )
    assert summary["sids"] == {
        "sid_added": 0,
        "sid_removed": 0,
        "sid_unchanged": 4,
        "sid_changed": 0,
    }
    assert summary["rows"]["unchanged"] == 9
    assert summary["rows"]["added"] == summary["rows"]["removed"] == 0
    assert all(row["verdict"] == "sid_unchanged" for row in rows)
    assert (summary["far_rows"]["rows_before"], summary["far_rows"]["rows_after"]) == (
        1,
        1,
    )


def _write_keyed(root: Path, rows: list[dict[str, Any]]) -> Path:
    root.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist(rows), root / "data.parquet")
    return root


def test_keyed_diff_gold_and_elo(tmp_path: Path) -> None:
    """键控小表：入样变动（新增/删除场）与逐列变动；版本戳不参与比对。"""
    before = _write_keyed(
        tmp_path / "g-before",
        [
            {"sid": "a", "league": "英超", "elo_home_pre": 1500.0, "version": "v3"},
            {"sid": "b", "league": "英超", "elo_home_pre": 1400.0, "version": "v3"},
            {"sid": "d", "league": "英超", "elo_home_pre": None, "version": "v3"},
        ],
    )
    after = _write_keyed(
        tmp_path / "g-after",
        [
            {"sid": "a", "league": "英超", "elo_home_pre": 1500.0, "version": "v4"},
            {"sid": "b", "league": "西甲", "elo_home_pre": 1400.0, "version": "v4"},
            {"sid": "c", "league": "英超", "elo_home_pre": 1600.0, "version": "v4"},
        ],
    )
    summary, detail = cd.diff_layer("gold", before, after, temp_dir=tmp_path / "tmp")
    assert summary["keys"] == {
        "added": 1,
        "removed": 1,
        "changed": 1,
        "unchanged": 1,
    }
    assert summary["changed_columns"] == {"league": 1}
    assert summary["columns_only_before"] == []
    assert summary["columns_only_after"] == []
    assert sorted(detail, key=lambda row: str(row["key"])) == [
        {"key": "b", "kind": "changed", "changed_columns": ["league"]},
        {"key": "c", "kind": "added", "changed_columns": []},
        {"key": "d", "kind": "removed", "changed_columns": []},
    ]
    elo_summary, elo_detail = cd.diff_layer(
        "elo", before, before, temp_dir=tmp_path / "tmp"
    )
    assert elo_summary["keys"]["unchanged"] == 3
    assert elo_detail == []
    with pytest.raises(ValueError, match="未知层"):
        cd.diff_layer("nope", before, after, temp_dir=tmp_path / "tmp")


def test_cli_layer_diff_writes_summary_and_detail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], odds_dirs: tuple[Path, Path]
) -> None:
    """CLI：汇总与逐 sid 明细分别落盘，stdout 回显汇总（远期 sid 只回显个数）。"""
    import json

    from goalx_backend import cli, tasks

    before, after = odds_dirs
    out = tmp_path / "ev" / "silver-odds-diff.json"
    args = cli.build_parser().parse_args(
        [
            "srct-odds-silver-diff",
            "--layer",
            "odds",
            "--before",
            str(before),
            "--after",
            str(after),
            "--out",
            str(out),
            "--chunk-sids",
            "2",
        ]
    )
    cli._cmd_srct_odds_silver_diff(args)
    printed = json.loads(capsys.readouterr().out)
    assert printed["sids"]["sid_unchanged"] == 1
    assert printed["outlier_sids"] == 1  # stdout 只回显远期 sid 的个数
    summary = json.loads(out.read_text(encoding="utf-8"))
    assert summary["layer"] == "odds"
    assert summary["files"]["summary"] == str(out)
    detail = [
        json.loads(line)
        for line in (tmp_path / "ev" / "silver-odds-diff.detail.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert {row["sid"] for row in detail} == {"c", "g", "u", "x", "y"}
    # gold/elo 层同一入口
    # --out 必填：缺省不往 CWD 落文件（主检出目录下跑也不留痕）
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(
            ["srct-odds-silver-diff", "--before", "b", "--after", "a"]
        )
    gold_out = tmp_path / "gold-diff.json"
    keyed = _write_keyed(
        tmp_path / "k",
        [{"sid": "a", "league": "英超", "elo_home_pre": 1.0, "version": "v"}],
    )
    report = tasks.corpus_layer_diff(
        layer="elo", before=keyed, after=keyed, out=gold_out
    )
    assert report["keys"]["unchanged"] == 1
    assert (tmp_path / "gold-diff.detail.jsonl").read_text(encoding="utf-8") == ""
