"""
football-data.co.uk 历史导入（票 21 起底座；票 46 扩联赛 + 十年窗）。

列口径（ADR 0007）：FTR 赛果；PSC*（Pinnacle 收盘）为公允基准，
AvgC*（市场均值收盘）兜底；PSH*（Pinnacle 早期）开→收
漂移镜（票 46 增补裁决，v19 落列；实测 1617 起文件即含该组列）。
AvgC 自 1920 季起才有列——1617-1819 三季仅 PSC/PSH（票 51 报告按此
标注覆盖）。日期格式 dd/mm/YY 或 dd/mm/YYYY，utf-8-sig。

票 73 扩列（v20）：O/U 多书均值开/收（Avg>2.5 族，线固按 2.5）、
亚盘多书均值两端点（AHh/AHCh 均值盘口线，主队视角）与源T 单书全程
轨迹互补非重复（research/27 原判）；半场比分/射门/射正/角球/犯规/
红黄牌/裁判同源捎带（老季文件缺列 → None）。

覆盖实测（2026-09-20，票 46）：五大+N1 全季可得；扩联赛 E1 英冠/P1 葡超/
T1 土超/B1 比甲/SC0 苏超均含 PSC 收盘列（2526 季 200 实测）。美职/巴甲/
墨超/日职不在 fd.co.uk 标准季目录（404）——竞彩混编的美洲/日职场次收盘
基准仍缺口（结构限制，语料用途记 docs/票 46 Answer）。
"""

from __future__ import annotations

import csv
import io
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from loguru import logger

from goalx_backend.config import Settings
from goalx_backend.data import results as rs_store

# 五大 + N1 荷甲（票 26 模型线）+ 票 46 扩联赛（竞彩混编频率排序：
# 英冠/葡超/土超/比甲/苏超——清单待人追认，增删只动本元组）
FD_COMPETITIONS: tuple[str, ...] = (
    "E0",
    "D1",
    "SP1",
    "I1",
    "F1",
    "N1",
    "E1",
    "P1",
    "T1",
    "B1",
    "SC0",
)
# 十年窗（票 46）：2016/17 起 + 当季；早期季新联赛可能缺文件（404 跳过
# 计数，failed_files 可查）。每季初维护惯例不变：新赛季加一年
SEASONS: tuple[str, ...] = (
    "1617",
    "1718",
    "1819",
    "1920",
    "2021",
    "2122",
    "2223",
    "2324",
    "2425",
    "2526",
    "2627",
)


@dataclass
class HistImportStats:
    """一次历史导入的统计。"""

    rows: int = 0
    written: int = 0
    skipped: int = 0
    failed_files: int = 0


def parse_csv(
    text: str, competition: str, season: str
) -> tuple[list[dict[str, object]], int]:
    """
    解析一份 fd CSV → 行字典列表；返回 (rows, skipped)。

    清洗规则：utf-8-sig 去头；缺比分/赛果的行跳过；PSC/AvgC 空值转 None。
    """
    reader = csv.DictReader(io.StringIO(text))
    rows: list[dict[str, object]] = []
    skipped = 0
    for rec in reader:
        fthg = _parse_int(rec.get("FTHG"))
        ftag = _parse_int(rec.get("FTAG"))
        ftr = (rec.get("FTR") or "").strip().upper()
        date = _parse_date(rec.get("Date") or "")
        home = (rec.get("HomeTeam") or "").strip()
        away = (rec.get("AwayTeam") or "").strip()
        if fthg is None or ftag is None or ftr not in ("H", "D", "A") or not date:
            skipped += 1
            continue
        if not home or not away:
            skipped += 1
            continue
        htr = (rec.get("HTR") or "").strip().upper()
        rows.append(
            {
                "competition": competition,
                "season": season,
                "match_date": date,
                "home_team": home,
                "away_team": away,
                "fthg": fthg,
                "ftag": ftag,
                "ftr": ftr,
                "psc_home": _parse_float(rec.get("PSCH")),
                "psc_draw": _parse_float(rec.get("PSCD")),
                "psc_away": _parse_float(rec.get("PSCA")),
                "psh_home": _parse_float(rec.get("PSH")),
                "psh_draw": _parse_float(rec.get("PSD")),
                "psh_away": _parse_float(rec.get("PSA")),
                "avgc_home": _parse_float(rec.get("AvgCH")),
                "avgc_draw": _parse_float(rec.get("AvgCD")),
                "avgc_away": _parse_float(rec.get("AvgCA")),
                # 票 73 扩列：O/U 多书均值开/收（线固按 2.5，列名自带）
                "avg_ou_over": _parse_float(rec.get("Avg>2.5")),
                "avg_ou_under": _parse_float(rec.get("Avg<2.5")),
                "avgc_ou_over": _parse_float(rec.get("AvgC>2.5")),
                "avgc_ou_under": _parse_float(rec.get("AvgC<2.5")),
                # 亚盘多书均值两端点（AHh/AHCh 为均值盘口线，主队视角）
                "ah_line": _parse_float(rec.get("AHh")),
                "avg_ah_home": _parse_float(rec.get("AvgAHH")),
                "avg_ah_away": _parse_float(rec.get("AvgAHA")),
                "ahc_line": _parse_float(rec.get("AHCh")),
                "avgc_ah_home": _parse_float(rec.get("AvgCAHH")),
                "avgc_ah_away": _parse_float(rec.get("AvgCAHA")),
                # 每商亚盘开/收（hhad-impl I-02；2019/20 起列，老季→None）。
                # pinn_* 降级：fd 站方自述 2025-07 起 Pinnacle 上游 API 故障，
                # 2526+ 当季列过期（migrations.HIST_PERBOOK_AH_COLUMNS 注释同源）
                "pinn_ah_home": _parse_float(rec.get("PAHH")),
                "pinn_ah_away": _parse_float(rec.get("PAHA")),
                "pinn_ahc_home": _parse_float(rec.get("PCAHH")),
                "pinn_ahc_away": _parse_float(rec.get("PCAHA")),
                "b365_ah_home": _parse_float(rec.get("B365AHH")),
                "b365_ah_away": _parse_float(rec.get("B365AHA")),
                "b365_ahc_home": _parse_float(rec.get("B365CAHH")),
                "b365_ahc_away": _parse_float(rec.get("B365CAHA")),
                "max_ah_home": _parse_float(rec.get("MaxAHH")),
                "max_ah_away": _parse_float(rec.get("MaxAHA")),
                "max_ahc_home": _parse_float(rec.get("MaxCAHH")),
                "max_ahc_away": _parse_float(rec.get("MaxCAHA")),
                "bfe_ah_home": _parse_float(rec.get("BFEAHH")),
                "bfe_ah_away": _parse_float(rec.get("BFEAHA")),
                "bfe_ahc_home": _parse_float(rec.get("BFECAHH")),
                "bfe_ahc_away": _parse_float(rec.get("BFECAHA")),
                # 半场/比赛统计（老季缺列 → None）
                "hthg": _parse_int(rec.get("HTHG")),
                "htag": _parse_int(rec.get("HTAG")),
                "htr": htr if htr in ("H", "D", "A") else None,
                "referee": (rec.get("Referee") or "").strip() or None,
                "shots_home": _parse_int(rec.get("HS")),
                "shots_away": _parse_int(rec.get("AS")),
                "shots_on_target_home": _parse_int(rec.get("HST")),
                "shots_on_target_away": _parse_int(rec.get("AST")),
                "corners_home": _parse_int(rec.get("HC")),
                "corners_away": _parse_int(rec.get("AC")),
                "fouls_home": _parse_int(rec.get("HF")),
                "fouls_away": _parse_int(rec.get("AF")),
                "yellow_home": _parse_int(rec.get("HY")),
                "yellow_away": _parse_int(rec.get("AY")),
                "red_home": _parse_int(rec.get("HR")),
                "red_away": _parse_int(rec.get("AR")),
            }
        )
    return rows, skipped


def _parse_int(value: str | None) -> int | None:
    """解析整数列，空/无效返回 None。"""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _parse_float(value: str | None) -> float | None:
    """解析浮点列，空/无效返回 None。"""
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _parse_date(value: str) -> str:
    """Fd 日期（dd/mm/YY 或 dd/mm/YYYY）→ ISO 日期。"""
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(value.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def import_history(
    conn: sqlite3.Connection,
    settings: Settings,
    client: httpx.Client,
    *,
    competitions: tuple[str, ...] = FD_COMPETITIONS,
    seasons: tuple[str, ...] = SEASONS,
    fetch: Callable[[str], str] | None = None,
) -> HistImportStats:
    """
    批量拉取并 upsert 历史 CSV（幂等可重跑，票 21 验收）。

    单文件拉取失败（如新赛季文件未发布 404）跳过并计数，不中断其余文件；
    失败文件下次重跑幂等补上。
    """
    stats = HistImportStats()
    for season in seasons:
        for competition in competitions:
            url = f"{settings.fd_base_url}/{season}/{competition}.csv"
            try:
                if fetch is not None:
                    text = fetch(url)
                else:
                    response = client.get(url, timeout=30.0, follow_redirects=True)
                    response.raise_for_status()
                    text = response.content.decode("utf-8-sig", errors="replace")
            except httpx.HTTPError as exc:
                stats.failed_files += 1
                logger.warning("fdhist fetch failed, skipped: {} ({})", url, exc)
                continue
            rows, skipped = parse_csv(text, competition, season)
            stats.rows += len(rows)
            stats.skipped += skipped
            stats.written += rs_store.upsert_hist_matches(conn, rows)
            time.sleep(0.5)  # 对源站礼貌限速
    conn.commit()
    return stats


# Ticket 14 (D-3): 额外 10 年联赛 CSV（football-data.co.uk/new/<CODE>.csv）
EXTRA_LEAGUE_CODES: tuple[str, ...] = (
    "JPN",
    "USA",
    "BRA",
    "ARG",
    "MEX",
    "SWE",
    "NOR",
    "FIN",
    "DNK",
    "AUT",
    "SWZ",
    "POL",
    "CHN",
)


_YEAR_DIGITS = 4


def _normalize_extra_season(raw: str, match_date: str) -> str:
    cleaned = raw.strip()
    if "/" in cleaned:
        parts = cleaned.split("/", 1)
        if len(parts[0]) == _YEAR_DIGITS and len(parts[1]) == _YEAR_DIGITS:
            return f"{parts[0][2:]}{parts[1][2:]}"
    return cleaned or match_date[:_YEAR_DIGITS]


def _first_float(rec: dict[str, str | None], *keys: str) -> float | None:
    for key in keys:
        val = _parse_float(rec.get(key))
        if val is not None:
            return val
    return None


def parse_extra_csv(
    text: str, competition: str, *, min_year: int = 2016
) -> tuple[list[dict[str, object]], int]:
    """Parse ``football-data.co.uk/new/<CODE>.csv`` (US/Asia/Nordic 10y archive)."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    rows: list[dict[str, object]] = []
    skipped = 0
    for rec in reader:
        fthg = _parse_int(rec.get("HG"))
        ftag = _parse_int(rec.get("AG"))
        ftr = (rec.get("Res") or "").strip().upper()
        date = _parse_date(rec.get("Date") or "")
        home = (rec.get("Home") or "").strip()
        away = (rec.get("Away") or "").strip()
        if fthg is None or ftag is None or ftr not in ("H", "D", "A") or not date:
            skipped += 1
            continue
        if not home or not away or int(date[:4]) < min_year:
            skipped += 1
            continue
        season = _normalize_extra_season(rec.get("Season") or "", date)
        hthg = _parse_int(rec.get("HTHG"))
        htag = _parse_int(rec.get("HTAG"))
        if hthg is not None and htag is not None:
            htr: str | None = "H" if hthg > htag else ("A" if hthg < htag else "D")
        else:
            htr = None
        rows.append(
            {
                "competition": competition,
                "season": season,
                "match_date": date,
                "home_team": home,
                "away_team": away,
                "fthg": fthg,
                "ftag": ftag,
                "ftr": ftr,
                # Closing columns accept *C* closing markers only (not PH/AvgH).
                "psc_home": _parse_float(rec.get("PSCH")),
                "psc_draw": _parse_float(rec.get("PSCD")),
                "psc_away": _parse_float(rec.get("PSCA")),
                "psh_home": _first_float(rec, "PSH", "PH"),
                "psh_draw": _first_float(rec, "PSD", "PD"),
                "psh_away": _first_float(rec, "PSA", "PA"),
                "avgc_home": _parse_float(rec.get("AvgCH")),
                "avgc_draw": _parse_float(rec.get("AvgCD")),
                "avgc_away": _parse_float(rec.get("AvgCA")),
                "avg_ou_over": _parse_float(rec.get("Avg>2.5")),
                "avg_ou_under": _parse_float(rec.get("Avg<2.5")),
                "avgc_ou_over": _parse_float(rec.get("AvgC>2.5")),
                "avgc_ou_under": _parse_float(rec.get("AvgC<2.5")),
                "ah_line": _parse_float(rec.get("AHh")),
                "avg_ah_home": _parse_float(rec.get("AvgAHH")),
                "avg_ah_away": _parse_float(rec.get("AvgAHA")),
                "ahc_line": _parse_float(rec.get("AHCh")),
                "avgc_ah_home": _parse_float(rec.get("AvgCAHH")),
                "avgc_ah_away": _parse_float(rec.get("AvgCAHA")),
                "pinn_ah_home": _parse_float(rec.get("PAHH")),
                "pinn_ah_away": _parse_float(rec.get("PAHA")),
                "pinn_ahc_home": _parse_float(rec.get("PCAHH")),
                "pinn_ahc_away": _parse_float(rec.get("PCAHA")),
                "b365_ah_home": _parse_float(rec.get("B365AHH")),
                "b365_ah_away": _parse_float(rec.get("B365AHA")),
                "b365_ahc_home": _parse_float(rec.get("B365CAHH")),
                "b365_ahc_away": _parse_float(rec.get("B365CAHA")),
                "max_ah_home": _parse_float(rec.get("MaxAHH")),
                "max_ah_away": _parse_float(rec.get("MaxAHA")),
                "max_ahc_home": _parse_float(rec.get("MaxCAHH")),
                "max_ahc_away": _parse_float(rec.get("MaxCAHA")),
                "bfe_ah_home": _parse_float(rec.get("BFEAHH")),
                "bfe_ah_away": _parse_float(rec.get("BFEAHA")),
                # BFECH/BFECD are 1X2 Home/Draw — NEVER fallback into AH columns!
                "bfe_ahc_home": _parse_float(rec.get("BFECAHH")),
                "bfe_ahc_away": _parse_float(rec.get("BFECAHA")),
                "hthg": hthg,
                "htag": htag,
                "htr": htr,
                "referee": None,
                "shots_home": None,
                "shots_away": None,
                "shots_on_target_home": None,
                "shots_on_target_away": None,
                "corners_home": None,
                "corners_away": None,
                "fouls_home": None,
                "fouls_away": None,
                "yellow_home": None,
                "yellow_away": None,
                "red_home": None,
                "red_away": None,
            }
        )
    return rows, skipped


def import_extra_leagues(
    conn: sqlite3.Connection,
    settings: Settings,
    client: httpx.Client | None,
    *,
    competitions: tuple[str, ...] = EXTRA_LEAGUE_CODES,
    min_year: int = 2016,
    fetch: Callable[[str], str] | None = None,
    sleeper: Callable[[float], None] = time.sleep,
) -> HistImportStats:
    """Import extra 10-year league CSVs idempotently into ``hist_matches``."""
    stats = HistImportStats()
    base = settings.fd_extra_base_url.rstrip("/")
    for competition in competitions:
        url = f"{base}/{competition}.csv"
        try:
            if fetch is not None:
                text = fetch(url)
            else:
                if client is None:
                    msg = "import_extra_leagues requires client when fetch is None"
                    raise ValueError(msg)
                response = client.get(url, timeout=30.0, follow_redirects=True)
                response.raise_for_status()
                text = response.content.decode("utf-8-sig", errors="replace")
        except (httpx.HTTPError, ValueError) as exc:
            stats.failed_files += 1
            logger.warning("fdhist extra fetch failed, skipped: {} ({})", url, exc)
            continue
        rows, skipped = parse_extra_csv(text, competition, min_year=min_year)
        stats.rows += len(rows)
        stats.skipped += skipped
        stats.written += rs_store.upsert_hist_matches(conn, rows)
        sleeper(0.5)
    conn.commit()
    return stats


def hist_team_names(conn: sqlite3.Connection, competition: str) -> list[str]:
    """某 fd 联赛在库的全部队名（别名匹配候选集）。"""
    seen: set[str] = set()
    for r in rs_store.hist_all_dicts(conn):
        if r.get("competition") != competition:
            continue
        if r.get("home_team") is not None:
            seen.add(str(r["home_team"]))
        if r.get("away_team") is not None:
            seen.add(str(r["away_team"]))
    return sorted(seen)


def recent_team_matches(
    conn: sqlite3.Connection, competition: str, team: str, *, limit: int = 6
) -> list[Any]:
    """某队最近 N 场已赛（当前赛季优先，跨季自然衔接）。"""
    cols = ("season", "match_date", "home_team", "away_team", "fthg", "ftag", "ftr")
    matched = [
        r
        for r in rs_store.hist_all_dicts(conn)
        if r.get("competition") == competition
        and (r.get("home_team") == team or r.get("away_team") == team)
    ]
    matched.sort(key=lambda r: str(r.get("match_date", "")), reverse=True)
    return [
        rs_store.HistRow(cols, tuple(r.get(c) for c in cols)) for r in matched[:limit]
    ]


def h2h_matches(
    conn: sqlite3.Connection, competition: str, home: str, away: str, *, limit: int = 6
) -> list[Any]:
    """两队最近 N 次同联赛交锋。"""
    cols = ("season", "match_date", "home_team", "away_team", "fthg", "ftag", "ftr")
    matched = [
        r
        for r in rs_store.hist_all_dicts(conn)
        if r.get("competition") == competition
        and (
            (r.get("home_team") == home and r.get("away_team") == away)
            or (r.get("home_team") == away and r.get("away_team") == home)
        )
    ]
    matched.sort(key=lambda r: str(r.get("match_date", "")), reverse=True)
    return [
        rs_store.HistRow(cols, tuple(r.get(c) for c in cols)) for r in matched[:limit]
    ]
