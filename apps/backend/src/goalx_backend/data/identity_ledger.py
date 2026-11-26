"""
身份日账的纯逻辑（srct-identity-followup 批 3）：自然日封账、绿判、结案窗。

批 5 观测面原按滚动 24h 窗、以「Bronze 总数 − 面表总数」判处置差额，
并把成功写入的 Odds API 观测数当外呼数——同数不同 ID、只有失败请求、
缺字段日报、漏跑都会被 `all(...) == 0` 判绿（复审）。本模块把封账口径
钉死：

- **封账日**=北京时间已结束的自然日（晨检当日 08:50 出昨天的账）；
- **绿**=`schema_version` 对版 ∧ `complete` ∧ 必需日门齐全 ∧ 全为 0
  ——缺字段、证据缺失、关键任务漏跑一律不计通过；
- **七日结案窗**=连续 7 个完整绿日、覆盖一个完整周末（周六与周日都在
  窗内）、且窗内至少一场走完「发现→锚前确认→同锚合格数据→正式完场」
  的真实新售生命周期；任一日不绿即从该日重新起算。

证据件路径沿用 ``identity_repair.batch5_observe_path``（读写同一出处）。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, cast

from goalx_backend.data.identity_repair import batch5_observe_path

#: 日账结构版本（口径变更时递增；旧版文件按不绿处理，不冒充可比）
LEDGER_VERSION = 2

#: 必需日门（缺任一键=日报不完整，不计通过）
REQUIRED_GATES = (
    "new_id_disposal_gap",
    "untrusted_into_strict_consumers",
    "odds_api_http_attempts",
    "unaccounted_miss_rows",
    "missed_required_runs",
)

#: 结案窗：连续完整自然日数（须覆盖一个完整周末）
CLOSURE_DAYS = 7
#: ``datetime.weekday()`` 口径的周六/周日（周一=0）
SATURDAY, SUNDAY = 5, 6
_CRON_FIELDS = 5
_DAYS_PER_WEEK = 7
_MINUTES_PER_DAY = 24 * 60

BEIJING = timezone(timedelta(hours=8))


def day_bounds_utc(day: str) -> tuple[str, str]:
    """北京时间自然日 → [起, 止) 的 UTC ISO 界（左闭右开）。"""
    start = datetime.fromisoformat(day).replace(tzinfo=BEIJING).astimezone(UTC)
    end = start + timedelta(days=1)
    return start.isoformat(), end.isoformat()


def previous_day(now: datetime) -> str:
    """北京时间已结束的自然日（``now`` 的北京前一日）。"""
    return (now.astimezone(BEIJING) - timedelta(days=1)).date().isoformat()


def next_cron_after(cron: str, now: datetime) -> str | None:
    """
    5 段 cron（Asia/Shanghai）在 ``now`` 之后的下一个触发时刻（UTC ISO）。

    只支持本模块用到的形态：``分 时 * * 星期``（星期 0-7，cron 口径
    0=周日；支持 ``*``）。其余形态返回 None（不猜）。逐分钟步进上限 8 天。
    """
    parts = cron.split()
    if len(parts) != _CRON_FIELDS:
        return None
    minute, hour, _dom, _mon, dow = parts
    if not (minute.isdigit() and hour.isdigit()):
        return None
    allowed_days: tuple[int, ...]
    if dow == "*":
        allowed_days = tuple(range(_DAYS_PER_WEEK))
    elif dow.isdigit():
        allowed_days = (int(dow) % _DAYS_PER_WEEK,)
    else:
        return None
    moment = now.astimezone(BEIJING).replace(second=0, microsecond=0) + timedelta(
        minutes=1
    )
    for _ in range(8 * _MINUTES_PER_DAY):
        cron_weekday = (moment.weekday() + 1) % _DAYS_PER_WEEK  # 周一=0 → cron 周一=1
        if cron_weekday in allowed_days and (moment.hour, moment.minute) == (
            int(hour),
            int(minute),
        ):
            return moment.astimezone(UTC).isoformat()
        moment += timedelta(minutes=1)
    return None


def read_ledger(store_root: Path, day: str) -> dict[str, Any] | None:
    """读某日证据件；缺席/坏 JSON/非对象体=None（不抛、不当绿）。"""
    path = batch5_observe_path(store_root, day)
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else None


def ledger_problems(evidence: dict[str, Any] | None) -> list[str]:
    """日账不绿的原因（空=绿）：结构版本、完整性、必需日门、越门值逐项具名。"""
    if evidence is None:
        return ["证据件缺席或坏读"]
    problems: list[str] = []
    if evidence.get("schema_version") != LEDGER_VERSION:
        problems.append(
            f"schema_version={evidence.get('schema_version')}!={LEDGER_VERSION}"
        )
    if evidence.get("complete") is not True:
        problems.append("日报不完整（缺字段/证据缺失）")
        problems.extend(
            f"缺证据: {e}" for e in cast("list[str]", evidence.get("errors") or [])
        )
    gates = cast("dict[str, Any]", evidence.get("gates") or {})
    missing = [key for key in REQUIRED_GATES if key not in gates]
    if missing:
        problems.append(f"缺日门: {missing}")
    problems.extend(
        f"{key}={gates[key]}"
        for key in REQUIRED_GATES
        if key in gates and int(gates[key]) != 0
    )
    return problems


def green_streak_before(store_root: Path, day: str) -> list[str]:
    """``day`` 之前连续绿的自然日（新→旧）；首个非绿/缺口日止。上限两月。"""
    streak: list[str] = []
    cursor = datetime.fromisoformat(day)
    for _ in range(60):
        cursor -= timedelta(days=1)
        previous = cursor.date().isoformat()
        if ledger_problems(read_ledger(store_root, previous)):
            break
        streak.append(previous)
    return streak


def closure_window(store_root: Path, day: str) -> dict[str, Any]:
    """
    截至 ``day``（含当日证据件）的结案窗读数。

    ``green_days``=以 ``day`` 为末端往前数的连续绿日；``restarts``=连续证据
    史内打断连续的非绿日及其原因（隔离/漏跑等负例触发即在此显形并重起）；
    回扫止于第一份缺席的证据件——此前没有观测史，不算重起。
    ``closure_ready``=连续 ≥7 ∧ 覆盖完整周末 ∧ 窗内 ≥1 场完整真实生命周期。
    """
    green: list[str] = []
    restarts: list[dict[str, Any]] = []
    lifecycles: list[dict[str, Any]] = []
    scanning = True
    cursor = datetime.fromisoformat(day) + timedelta(days=1)
    for _ in range(60):
        cursor -= timedelta(days=1)
        current = cursor.date().isoformat()
        evidence = read_ledger(store_root, current)
        if evidence is None:
            break  # 无观测史：连续证据到此为止
        problems = ledger_problems(evidence)
        if problems:
            scanning = False
            restarts.append({"day": current, "reasons": problems[:4]})
            continue
        if scanning:
            green.append(current)
            lifecycles.extend(
                {"day": current, **row} for row in _complete_lifecycles(evidence)
            )
    weekdays = {datetime.fromisoformat(d).weekday() for d in green}  # 周一=0
    weekend = SATURDAY in weekdays and SUNDAY in weekdays
    return {
        "through_day": day,
        "green_days": green,
        "consecutive_green": len(green),
        "weekend_covered": weekend,
        "lifecycles": lifecycles,
        "restarts": restarts,
        "closure_ready": len(green) >= CLOSURE_DAYS and weekend and bool(lifecycles),
    }


def _complete_lifecycles(evidence: dict[str, Any] | None) -> list[dict[str, Any]]:
    """日账里走完四步的生命周期行（形状不对=空，不猜）。"""
    lifecycle = cast("dict[str, object] | None", (evidence or {}).get("lifecycle"))
    rows: object = lifecycle.get("complete") if isinstance(lifecycle, dict) else None
    if not isinstance(rows, list):
        return []
    return [
        dict(cast("dict[str, Any]", row))
        for row in cast("list[object]", rows)
        if isinstance(row, dict)
    ]
