"""
serve 栈守护（edge-correct-20261118 票 15）：防晚间死亡丢整晚拍点。

2026-11-20 诊断坐实：prefect server+schedules 死亡窗口跨夜，晨检 09:05
才发现——晚间死亡丢整晚拍点（不可回填面）。本模块周期判定 goalx serve
栈三进程健康，按三态行动（deployment 定拍 */30 挂 schedules.py，手动/
演练入口 ``goalx watchdog``）：

- healthy：三进程全在，no-op（debug 一行，常态静默）；
- partial：任一在、任一缺——**零动作**+WARNING（含存活进程清单）。红线
  （2026-09-22 多栈事故先例）：``task serve-schedules`` 不做存量判别，
  serve 存活时再拉起=双 Runner 抢活；部分存活只告警待人，绝不自动补；
- dead：三进程全无——复核仍 dead 才 ``task serve-schedules`` 拉起
  （PREFECT_HOME/PREFECT_API_URL 语义由 Taskfile 环境承载，此处不传），
  拉起落账 ``.scratch/watchdog.log``（晨检第 31 项读 24h 拉起次数）。

进程判别按命令行 **venv 路径**，不按端口（ditto 占 Prefect 默认 4200，
goalx 专端口 4201 只是旁证）：goalx 三组件的实体进程命令行同时含 goalx
venv 路径（本模块运行所在 ``sys.prefix``，如 ``/…/goalx/.venv``）与组件
签名——ditto 的 prefect server / uv·task 包装进程（``uv run --no-sync
python -m …``）不含该路径，天然排除，只认 venv 解释器起的实体进程。

watchdog 自身跑在 serve 进程里，deployment 路径能观察到的常态是 healthy
或 partial（server+schedules 缺席 API）；dead 分支服务外部触发
（``goalx watchdog`` 演练、未来 launchd/远端）与判定口径漂移兜底。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from loguru import logger

HEALTHY = "healthy"
PARTIAL = "partial"
DEAD = "dead"

PREFECT_SERVER = "prefect_server"
SCHEDULES = "schedules"
API = "api"

#: 组件签名（键序即 StackHealth.alive/missing 输出序）
_COMPONENT_SIGNATURES: tuple[tuple[str, str], ...] = (
    (PREFECT_SERVER, "prefect server start"),
    (SCHEDULES, "-m goalx_backend.schedules"),
    (API, "-m goalx_backend.server"),
)

#: serve-schedules 承载的两组件（API 是独立 task server，不在拉起面）
_SERVE_COMPONENTS = (PREFECT_SERVER, SCHEDULES)

_EVIDENCE_MAX_CHARS = 160
_PGREP_TIMEOUT_SECONDS = 10.0
_CONFIRM_SECONDS = 90.0
_POLL_SECONDS = 3.0

WATCHDOG_LOG_NAME = "watchdog.log"


class ProbeError(RuntimeError):
    """进程枚举失败（pgrep 缺席/非零退出/超时）——fail-closed 零动作。"""


@dataclass(frozen=True)
class StackHealth:
    """goalx serve 栈三态判定结果（纯由命令行清单推导）。"""

    status: str  # HEALTHY | PARTIAL | DEAD
    alive: tuple[str, ...]
    missing: tuple[str, ...]
    evidence: tuple[str, ...]  # "组件=命中命令行(截断)"——WARNING/取证用


@dataclass(frozen=True)
class PullupResult:
    """一次拉起动作的结果（watchdog.log 落账字段源）。"""

    outcome: str  # "up" | "timeout" | "exit:<rc>" | "spawn-error:<因>"
    pid: int | None
    state_after: str  # 确认窗末次探测栈态（spawn-error 时 "unknown"）


class _ProcLike(Protocol):
    """Popen 注入口（测试 stub；subprocess.Popen 结构兼容）。"""

    @property
    def pid(self) -> int: ...

    def poll(self) -> int | None: ...


def venv_marker() -> str:
    """Goalx venv 路径（本进程 sys.prefix 解析）——goalx 实体进程判别标记。"""
    return str(Path(sys.prefix).resolve())


def classify_stack(cmdlines: Sequence[str], *, venv_marker: str) -> StackHealth:
    """
    纯函数三态判定：命令行清单 + venv 判别标记 → healthy/partial/dead。

    组件在役=存在命令行**同时**含 venv 标记与组件签名（ditto 的 prefect
    server、uv/task 包装进程不含 goalx venv 路径，不误计）。空标记拒绝
    （空串匹配一切命令行，判别失效=可能盲拉起双栈）。
    """
    if not venv_marker:
        raise ValueError("venv_marker 为空：空标记匹配一切命令行，判别失效")
    alive: list[str] = []
    missing: list[str] = []
    evidence: list[str] = []
    for component, signature in _COMPONENT_SIGNATURES:
        matched = next(
            (cmd for cmd in cmdlines if venv_marker in cmd and signature in cmd),
            None,
        )
        if matched is None:
            missing.append(component)
        else:
            alive.append(component)
            evidence.append(f"{component}={matched[:_EVIDENCE_MAX_CHARS]}")
    if len(alive) == len(_COMPONENT_SIGNATURES):
        status: str = HEALTHY
    elif not alive:
        status = DEAD
    else:
        status = PARTIAL
    return StackHealth(
        status=status,
        alive=tuple(alive),
        missing=tuple(missing),
        evidence=tuple(evidence),
    )


def list_process_cmdlines() -> list[str]:
    """
    Pgrep 全量进程命令行（``pgrep -fl '.*'``，"PID 命令行"逐行取命令行）。

    非零退出/超时/pgrep 缺席一律 ProbeError——枚举不可用≠无进程，调用方
    fail-closed 零动作，不得把失败当空清单去拉起。
    """
    pgrep = shutil.which("pgrep")
    if pgrep is None:
        raise ProbeError("pgrep 不在 PATH（which 解析失败）")
    try:
        result = subprocess.run(  # noqa: S603 which 解析后的固定参数只读枚举
            [pgrep, "-fl", ".*"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_PGREP_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        msg = f"pgrep 枚举失败：{type(exc).__name__} {exc}"
        raise ProbeError(msg) from exc
    if result.returncode != 0:
        msg = f"pgrep rc={result.returncode} stderr={result.stderr.strip()}"
        raise ProbeError(msg)
    cmdlines: list[str] = []
    for line in result.stdout.splitlines():
        _, _, rest = line.partition(" ")
        if rest:
            cmdlines.append(rest)
    return cmdlines


def probe_stack() -> StackHealth:
    """实机探测：pgrep 全量命令行 + 本进程 venv 标记 → 三态判定（只读）。"""
    return classify_stack(list_process_cmdlines(), venv_marker=venv_marker())


def default_repo_root() -> Path:
    """主仓库根（本模块 apps/backend/src/goalx_backend/ 上溯四级）。"""
    return Path(__file__).resolve().parents[4]


def watchdog_log_path() -> Path:
    """Watchdog 落账文件路径（主仓库 .scratch/watchdog.log）。"""
    return default_repo_root() / ".scratch" / WATCHDOG_LOG_NAME


def _serve_up(health: StackHealth) -> bool:
    """serve-schedules 承载的两组件（prefect server+schedules）是否在役。"""
    return all(component in health.alive for component in _SERVE_COMPONENTS)


def pull_up_stack(
    *,
    repo_root: Path | None = None,
    probe: Callable[[], StackHealth] = probe_stack,
    popen: Callable[..., _ProcLike] = subprocess.Popen,
    sleep: Callable[[float], None] = time.sleep,
    confirm_seconds: float = _CONFIRM_SECONDS,
    poll_seconds: float = _POLL_SECONDS,
) -> PullupResult:
    """
    ``task serve-schedules`` 后台拉起（daemon 语义，**绝不 kill**）。

    - 脱离会话（start_new_session）+ 输出追加 ``.scratch/prefect-serve.log``
      （文档化常驻姿势 ``nohup task serve-schedules >> … &`` 的等价物）；
    - 确认窗内轮询 serve 两组件在役即 "up"；task 包装进程退出即
      "exit:<rc>"（起失败）；窗尽仍未见即 "timeout"——超时**不 kill**：
      杀包装进程留孤儿 Runner 抢活是 2026-09-22 事故实录，宁可留人查。
    """
    root = repo_root if repo_root is not None else default_repo_root()
    serve_log = root / ".scratch" / "prefect-serve.log"
    serve_log.parent.mkdir(parents=True, exist_ok=True)
    with serve_log.open("a", encoding="utf-8") as sink:
        try:
            proc = popen(
                ["task", "serve-schedules"],
                cwd=root,
                stdin=subprocess.DEVNULL,
                stdout=sink,
                stderr=sink,
                start_new_session=True,
            )
        except OSError as exc:
            return PullupResult(
                outcome=f"spawn-error:{type(exc).__name__}({exc.errno})",
                pid=None,
                state_after="unknown",
            )
    health = probe()
    checks = max(1, int(confirm_seconds / poll_seconds))
    for _ in range(checks):
        health = probe()
        if _serve_up(health):
            return PullupResult("up", proc.pid, health.status)
        rc = proc.poll()
        if rc is not None:
            return PullupResult(f"exit:{rc}", proc.pid, health.status)
        sleep(poll_seconds)
    return PullupResult("timeout", proc.pid, health.status)


def append_pullup_event(
    path: Path,
    *,
    now: datetime,
    reason: str,
    outcome: str,
    pid: int | None,
    state_after: str,
) -> None:
    """拉起动作落账一行（append-only；晨检按 ts + event=pullup 计数）。"""
    stamp = now.astimezone(UTC).isoformat(timespec="seconds")
    pid_note = pid if pid is not None else "n/a"
    line = (
        f"{stamp} event=pullup reason={reason} outcome={outcome}"
        + f" pid={pid_note} state_after={state_after}\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)


def count_recent_pullups(path: Path, *, now: datetime, hours: float = 24.0) -> int:
    """近 N 小时 event=pullup 行数（文件缺席=0；坏时间戳行跳过，不猜不计数）。"""
    if not path.exists():
        return 0
    cutoff = now - timedelta(hours=hours)
    count = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stamp, _, rest = line.partition(" ")
        if not rest.startswith("event=pullup "):
            continue
        try:
            parsed = datetime.fromisoformat(stamp)
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        if parsed.astimezone(UTC) >= cutoff:
            count += 1
    return count


def run_watchdog_cycle(
    *,
    probe: Callable[[], StackHealth] = probe_stack,
    spawn: Callable[[], PullupResult] = pull_up_stack,
    log_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    """
    一个守护周期：探测 → 三态行动（deployment 定拍与手动触发共用入口）。

    - healthy：no-op（debug 一行——常态静默，serve 日志不涨）；
    - partial：零动作 + WARNING（存活清单供人工；红线：不自动补）；
    - dead：复核仍 dead 才拉起（判定与拉起之间窗口内栈被人工拉起=防双栈
      闸）+ 落账；复核翻态=abort 只告警；
    - 探测失败：零动作（fail-closed——枚举不可用不得盲拉起）。
    """
    resolved_now = now or datetime.now(UTC)
    try:
        health = probe()
    except ProbeError as exc:
        logger.error("watchdog 进程探测失败，零动作（fail-closed）：{}", exc)
        return {"state": "probe-error", "action": "none", "error": str(exc)}
    if health.status == HEALTHY:
        logger.debug("watchdog: 栈健康（{} 全在役）", "/".join(health.alive))
        return {"state": HEALTHY, "action": "noop", "alive": list(health.alive)}
    if health.status == PARTIAL:
        logger.warning(
            "watchdog: 栈部分存活——零动作（部分存活不动，防多栈/孤儿 Runner），"
            + "缺席 {}；存活进程：{}",
            list(health.missing),
            list(health.evidence),
        )
        return {
            "state": PARTIAL,
            "action": "hold",
            "alive": list(health.alive),
            "missing": list(health.missing),
            "evidence": list(health.evidence),
        }
    try:
        recheck = probe()
    except ProbeError as exc:
        logger.error("watchdog dead 复核探测失败，零动作（fail-closed）：{}", exc)
        return {"state": "probe-error", "action": "none", "error": str(exc)}
    if recheck.status != DEAD:
        logger.warning(
            "watchdog: dead 复核翻态为 {} ——中止拉起（防双栈叠加）", recheck.status
        )
        return {"state": DEAD, "action": "abort", "recheck": recheck.status}
    logger.warning("watchdog: 栈全死（三进程皆无）——task serve-schedules 拉起")
    try:
        result = spawn()
    except Exception as exc:  # 拉起面任何异常都落账可见，不炸周期（flow 失败面弱于账）
        logger.exception("watchdog 拉起异常")
        result = PullupResult(
            outcome=f"spawn-error:{type(exc).__name__}",
            pid=None,
            state_after="unknown",
        )
    try:
        append_pullup_event(
            log_path if log_path is not None else watchdog_log_path(),
            now=resolved_now,
            reason=DEAD,
            outcome=result.outcome,
            pid=result.pid,
            state_after=result.state_after,
        )
    except OSError as exc:  # 拉起已成功，落账失败只告警不回滚不炸周期
        logger.error("watchdog 拉起落账失败（动作已执行）：{}", exc)
    return {
        "state": DEAD,
        "action": "pullup",
        "outcome": result.outcome,
        "pid": result.pid,
        "state_after": result.state_after,
    }


def main(probe_only: bool = False) -> int:
    """手动/演练入口（``python -m goalx_backend.watchdog`` / ``goalx watchdog``）。"""
    if probe_only:
        health = probe_stack()
        payload: dict[str, object] = {
            "status": health.status,
            "alive": list(health.alive),
            "missing": list(health.missing),
            "evidence": list(health.evidence),
        }
    else:
        payload = run_watchdog_cycle()
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return 0


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="serve 栈守护（票 15）")
    parser.add_argument(
        "--probe",
        action="store_true",
        help="只读：报栈三态与进程清单，不拉起",
    )
    return parser


if __name__ == "__main__":
    raise SystemExit(main(_build_arg_parser().parse_args().probe))
