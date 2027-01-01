"""A1 dcaribou 冻结快照接入测试（feature-mining 票 08）。

- 校验：fixture 驱动的微型 CSV.gz（行数窗+冻结日期+表头漂移守卫）；
- 下载：httpx MockTransport（200 流式 / 404 清晰错误）；
- 落库：研究库 bronze 全量替换 + run 台账（append-only）。
实测行数/冻结日期常数源自 2026-11-15 R2 直下核对（research/03 A1 段）。
"""

from __future__ import annotations

import gzip
import hashlib
import sqlite3
from pathlib import Path

import httpx
import pytest

from goalx_backend.data.ingest import tm_snapshot


@pytest.fixture(autouse=True)
def _seed_retired_tm_snap_tables(db: sqlite3.Connection) -> None:
    from apps.backend.tests.conftest import seed_retired_archive_tables

    seed_retired_archive_tables(
        db,
        (
            "tm_snap_players",
            "tm_snap_player_valuations",
            "tm_snap_competitions",
            "tm_snap_clubs",
            "tm_snap_games",
            "tm_snap_appearances",
            "tm_snap_transfers",
            "tm_snap_game_lineups",
            "tm_snap_runs",
        ),
    )


def _write_csv_gz(path: Path, header: str, rows: list[str]) -> Path:
    payload = header + "\n" + "".join(r + "\n" for r in rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(payload.encode("utf-8")))
    return path


def _players_fixture(dir_: Path, *, dob_max: str = "2003-01-01") -> Path:
    header = (
        '"player_id","first_name","last_name","name","last_season",'
        '"current_club_id","player_code","country_of_birth","city_of_birth",'
        '"country_of_citizenship","date_of_birth","sub_position","position",'
        '"foot","height_in_cm","contract_expiration_date","agent_name",'
        '"image_url","international_caps","international_goals",'
        '"current_national_team_id","url","current_club_domestic_competition_id",'
        '"current_club_name","market_value_in_eur","highest_market_value_in_eur"'
    )
    rows = [
        '"10","Miroslav","Klose","Miroslav Klose","2015","398",'
        '"miroslav-klose","Poland","Opole  ","Germany","1978-06-09 00:00:00",'
        '"Centre-Forward","Attack","right","184",,"ASBW","https://img",,,'
        ',"https://tm/10","IT1","Lazio","1000000","30000000"',
        f'"11","Test","Player","Test Player","2025","11",'
        f'"test-player","England","","England","{dob_max} 00:00:00",'
        f'"Goalkeeper","Goalkeeper","right","190",,,,,,"https://tm/11",'
        f'"GB1","Arsenal FC","500000","800000"',
    ]
    return _write_csv_gz(dir_ / "players" / "players.csv.gz", header, rows)


def _valuations_fixture(dir_: Path, *, max_date: str = "2026-06-12") -> Path:
    header = (
        '"player_id","date","market_value_in_eur","current_club_name",'
        '"current_club_id","player_club_domestic_competition_id"'
    )
    rows = [
        '"405973","2000-01-20","150000","Unknown","3057","BE1"',
        f'"405973","{max_date}","9000000","Club FC","3057","BE1"',
    ]
    return _write_csv_gz(
        dir_ / "player_valuations" / "player_valuations.csv.gz", header, rows
    )


def _spec(table: str, **overrides: object) -> tm_snapshot.TableSpec:
    """冻结基线规格的微型版（行数窗收窄到 fixture 体量，其余语义不变）。"""
    base = tm_snapshot._TABLE_SPECS[table]
    fields = {
        "columns": base.columns,
        "rows_window": base.rows_window,
        "date_column": base.date_column,
        "date_floor": base.date_floor,
        "freeze_date": base.freeze_date,
    }
    fields.update(overrides)
    return tm_snapshot.TableSpec(**fields)  # type: ignore[arg-type]


class TestValidateTable:
    """validate_table：行数窗 + 冻结日期 + 表头守卫。"""

    def test_players_stat_reports_rows_and_dob_range(self, tmp_path: Path) -> None:
        path = _players_fixture(tmp_path)
        stat = tm_snapshot.validate_table(
            "players", path, spec=_spec("players", rows_window=(0, 10))
        )
        assert stat.table == "players"
        assert stat.rows == 2
        assert stat.min_date == "1978-06-09"
        assert stat.max_date == "2003-01-01"
        assert stat.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()

    def test_player_valuations_freeze_date_is_exact(self, tmp_path: Path) -> None:
        stat = tm_snapshot.validate_table(
            "player_valuations",
            _valuations_fixture(tmp_path),
            spec=_spec("player_valuations", rows_window=(0, 10)),
        )
        assert stat.max_date == "2026-06-12"

    def test_freeze_date_drift_raises_clear_error(self, tmp_path: Path) -> None:
        path = _valuations_fixture(tmp_path, max_date="2026-06-13")
        with pytest.raises(tm_snapshot.SnapshotValidationError) as exc:
            tm_snapshot.validate_table(
                "player_valuations",
                path,
                spec=_spec("player_valuations", rows_window=(0, 10)),
            )
        # 清晰错误：表名 + 期望 vs 实得（URL 失效/上游重发布时可定位）
        assert "player_valuations" in str(exc.value)
        assert "2026-06-12" in str(exc.value)
        assert "2026-06-13" in str(exc.value)

    def test_row_count_outside_window_raises(self, tmp_path: Path) -> None:
        header = ",".join(tm_snapshot._TABLE_COLUMNS["competitions"])
        rows = [
            ",".join(
                [
                    f'"X{i}"',
                    f'"c{i}"',
                    f'"name{i}"',
                    '"first_tier"',
                    '"domestic_league"',
                    '"1"',
                    '"England"',
                    '"X1"',
                    '"europa"',
                    '"18"',
                    '"https://tm"',
                ]
            )
            for i in range(3)
        ]
        path = _write_csv_gz(
            tmp_path / "competitions" / "competitions.csv.gz", header, rows
        )
        # competitions 实测 65 行，窗 62..68——3 行必出窗
        with pytest.raises(tm_snapshot.SnapshotValidationError) as exc:
            tm_snapshot.validate_table("competitions", path)
        assert "rows" in str(exc.value)

    def test_header_drift_raises(self, tmp_path: Path) -> None:
        header = '"player_id","name"'  # 缺列 = 上游改版/错档
        path = _write_csv_gz(
            tmp_path / "players" / "players.csv.gz", header, ['"1","X"']
        )
        with pytest.raises(tm_snapshot.SnapshotValidationError) as exc:
            tm_snapshot.validate_table("players", path)
        assert "columns" in str(exc.value)

    def test_unknown_table_name_raises(self, tmp_path: Path) -> None:
        path = _write_csv_gz(tmp_path / "x" / "x.csv.gz", '"a"', ['"1"'])
        with pytest.raises(ValueError, match="未知表"):
            tm_snapshot.validate_table("nope", path)


class TestDownload:
    """download_table：MockTransport 三分支（ok / 404 / 重试后成功）。"""

    def _client(self, handler) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handler))

    def test_download_writes_file_and_sha(self, tmp_path: Path) -> None:
        comp_header = ",".join(
            f'"{c}"' for c in tm_snapshot._TABLE_COLUMNS["competitions"]
        )
        body = gzip.compress(
            f"{comp_header}\n"
            '"GB1","premier-league","premier-league",'
            '"first_tier","domestic_league","250","England","GB1","europa",'
            '"20","https://tm"\n'.encode()
        )

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path.endswith("/data/competitions.csv.gz")
            return httpx.Response(200, content=body)

        with self._client(handler) as client:
            path = tm_snapshot.download_table(
                client, table="competitions", dest_dir=tmp_path
            )
        assert path.name == "competitions.csv.gz"
        assert path.read_bytes() == body
        assert (
            tm_snapshot.validate_table(
                "competitions", path, spec=_spec("competitions", rows_window=(0, 10))
            ).rows
            == 1
        )

    def test_download_404_raises_clear_url_error(self, tmp_path: Path) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404)

        with self._client(handler) as client:
            with pytest.raises(tm_snapshot.SnapshotUrlError) as exc:
                tm_snapshot.download_table(client, table="players", dest_dir=tmp_path)
        assert "players.csv.gz" in str(exc.value)
        assert "404" in str(exc.value)
        assert str(exc.value.url).endswith("/data/players.csv.gz")


def _mini_fixture(dir_: Path, table: str) -> Path:
    """八表通用微型档（1 行；日期列按规格给冻结日/合法日）。"""
    spec = tm_snapshot._TABLE_SPECS[table]
    date_value = spec.freeze_date or "2020-01-01"
    header = ",".join(f'"{c}"' for c in spec.columns)
    row = ",".join(
        f'"{date_value}"' if c == spec.date_column else '"1"' for c in spec.columns
    )
    return _write_csv_gz(dir_ / table / f"{table}.csv.gz", header, [row])


class TestRequireValidatedBronze:
    """F1：bronze 面一致性闸——混合面/缺台账 fail-loud。"""

    def _conn(self, tmp_path: Path) -> sqlite3.Connection:
        from apps.backend.tests.conftest import seed_retired_archive_tables

        from goalx_backend.db import connect_research

        conn = connect_research(tmp_path / "research.db")
        seed_retired_archive_tables(
            conn,
            (
                "tm_snap_players",
                "tm_snap_player_valuations",
                "tm_snap_competitions",
                "tm_snap_clubs",
                "tm_snap_games",
                "tm_snap_appearances",
                "tm_snap_transfers",
                "tm_snap_game_lineups",
                "tm_snap_runs",
            ),
        )
        return conn

    def test_full_face_passes_gate(self, tmp_path: Path) -> None:
        conn = self._conn(tmp_path)
        stats = {
            t: tm_snapshot.validate_table(
                t, _mini_fixture(tmp_path, t), spec=_spec(t, rows_window=(0, 10))
            )
            for t in tm_snapshot.SNAPSHOT_TABLES
        }
        written = tm_snapshot.load_bronze(conn, stats)
        tm_snapshot.record_run(conn, base_url="https://x", stats=stats, written=written)
        tm_snapshot.require_validated_bronze(conn)  # 全八面一致 → 过闸

    def test_partial_load_mixed_face_rejected(self, tmp_path: Path) -> None:
        # 第 2 表注入 IntegrityError（club_id 重复 PK）→ 混合面无台账 → 拒
        conn = self._conn(tmp_path)
        good = tm_snapshot.validate_table(
            "competitions",
            _mini_fixture(tmp_path, "competitions"),
            spec=_spec("competitions", rows_window=(0, 10)),
        )
        dup_header = ",".join(f'"{c}"' for c in tm_snapshot._TABLE_COLUMNS["clubs"])
        dup_rows = [
            ",".join('"1"' for _ in tm_snapshot._TABLE_COLUMNS["clubs"]),
            ",".join('"1"' for _ in tm_snapshot._TABLE_COLUMNS["clubs"]),
        ]
        dup_clubs = _write_csv_gz(
            tmp_path / "clubs" / "clubs.csv.gz", dup_header, dup_rows
        )
        bad = tm_snapshot.validate_table(
            "clubs", dup_clubs, spec=_spec("clubs", rows_window=(0, 10))
        )
        with pytest.raises(sqlite3.IntegrityError):
            tm_snapshot.load_bronze(conn, {"competitions": good, "clubs": bad})
        with pytest.raises(RuntimeError, match="validated"):
            tm_snapshot.require_validated_bronze(conn)

    def test_count_drift_rejected(self, tmp_path: Path) -> None:
        # 台账后 bronze 被削（模拟混合面残留）→ 行数不符 → 拒
        conn = self._conn(tmp_path)
        stats = {
            t: tm_snapshot.validate_table(
                t, _mini_fixture(tmp_path, t), spec=_spec(t, rows_window=(0, 10))
            )
            for t in tm_snapshot.SNAPSHOT_TABLES
        }
        written = tm_snapshot.load_bronze(conn, stats)
        tm_snapshot.record_run(conn, base_url="https://x", stats=stats, written=written)
        conn.execute(
            "DELETE FROM tm_snap_competITIONS WHERE 1=1".replace(
                "competITIONS", "competitions"
            )
        )
        with pytest.raises(RuntimeError, match="混合面"):
            tm_snapshot.require_validated_bronze(conn)


class TestDownloadRobustness:
    """F5/F6：损坏档重下 + 5xx 重试（4xx 立即失败）。"""

    def test_corrupt_existing_file_triggers_redownload(self, tmp_path: Path) -> None:
        # F5：既有档 gzip 损坏（BadGzipFile）→ 不硬崩，走重下
        comp_header = ",".join(
            f'"{c}"' for c in tm_snapshot._TABLE_COLUMNS["competitions"]
        )
        comp_rows = [
            f'"X{i}","lg{i}","league{i}",'
            f'"first_tier","domestic_league","250","England","X1","europa",'
            f'"20","https://tm"'
            for i in range(65)
        ]
        body = gzip.compress(
            (f"{comp_header}\n" + "".join(r + "\n" for r in comp_rows)).encode()
        )
        target = tmp_path / "competitions" / "competitions.csv.gz"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"not-gzip-at-all")

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=body)

        from apps.backend.tests.conftest import seed_retired_archive_tables

        from goalx_backend.db import connect_research

        conn = connect_research(tmp_path / "research.db")
        seed_retired_archive_tables(
            conn,
            (
                "tm_snap_players",
                "tm_snap_player_valuations",
                "tm_snap_competitions",
                "tm_snap_clubs",
                "tm_snap_games",
                "tm_snap_appearances",
                "tm_snap_transfers",
                "tm_snap_game_lineups",
                "tm_snap_runs",
            ),
        )
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            summary = tm_snapshot.sync_snapshot(
                conn,
                downloads_dir=tmp_path,
                tables=("competitions",),
                client=client,
                sleeper=lambda _s: None,
            )
        assert summary["tables"]["competitions"] == 65  # 重下成功过窗

    def test_5xx_retries_then_succeeds(self, tmp_path: Path) -> None:
        # F6：500×2 → 200 成功（tenacity 重试）；sleeper 注入免真实等待
        attempts: list[int] = []
        comp_header = ",".join(
            f'"{c}"' for c in tm_snapshot._TABLE_COLUMNS["competitions"]
        )
        body = gzip.compress(f"{comp_header}\n".encode())

        def handler(request: httpx.Request) -> httpx.Response:
            attempts.append(1)
            if len(attempts) <= 2:
                return httpx.Response(500)
            return httpx.Response(200, content=body)

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            path = tm_snapshot.download_table(
                client,
                table="competitions",
                dest_dir=tmp_path,
                sleeper=lambda _s: None,
            )
        assert path.exists()
        assert len(attempts) == 3

    def test_404_fails_immediately_without_retry(self, tmp_path: Path) -> None:
        attempts: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            attempts.append(1)
            return httpx.Response(404)

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(tm_snapshot.SnapshotUrlError):
                tm_snapshot.download_table(
                    client,
                    table="competitions",
                    dest_dir=tmp_path,
                    sleeper=lambda _s: None,
                )
        assert len(attempts) == 1  # URL 失效是确定态，不重试


class TestLoadBronze:
    """load_bronze：研究库全量替换 + run 台账。"""

    def _research_conn(self, tmp_path: Path) -> sqlite3.Connection:
        from apps.backend.tests.conftest import seed_retired_archive_tables

        from goalx_backend.db import connect_research

        conn = connect_research(tmp_path / "research.db")
        seed_retired_archive_tables(
            conn,
            (
                "tm_snap_players",
                "tm_snap_player_valuations",
                "tm_snap_competitions",
                "tm_snap_clubs",
                "tm_snap_games",
                "tm_snap_appearances",
                "tm_snap_transfers",
                "tm_snap_game_lineups",
                "tm_snap_runs",
            ),
        )
        return conn

    def test_load_players_and_valuations_with_ledger(self, tmp_path: Path) -> None:
        conn = self._research_conn(tmp_path)
        files = {
            "players": _players_fixture(tmp_path),
            "player_valuations": _valuations_fixture(tmp_path),
        }
        stats = {
            t: tm_snapshot.validate_table(t, p, spec=_spec(t, rows_window=(0, 10)))
            for t, p in files.items()
        }
        written = tm_snapshot.load_bronze(conn, stats)
        assert written["players"] == 2
        assert written["player_valuations"] == 2
        row = conn.execute(
            "SELECT player_id, name, date_of_birth FROM tm_snap_players"
            " WHERE player_id = 10"
        ).fetchone()
        assert row is not None
        assert row["name"] == "Miroslav Klose"
        assert row["date_of_birth"].startswith("1978-06-09")
        # 重跑 = 全量替换（快照语义），不叠加
        written2 = tm_snapshot.load_bronze(conn, stats)
        assert written2["players"] == 2
        n = conn.execute("SELECT COUNT(*) AS n FROM tm_snap_players").fetchone()
        assert n is not None
        assert n["n"] == 2
        tm_snapshot.record_run(conn, base_url="https://example.test", stats=stats)
        run = tm_snapshot.latest_run(conn)
        assert run is not None
        assert run["status"] == "validated"
        assert "players" in str(run["tables"])
