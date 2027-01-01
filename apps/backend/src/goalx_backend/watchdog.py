"""
serve 栈守护（edge-correct-20261118 票 15）：防晚间死亡丢整晚拍点。

2026-11-20 诊断坐实：prefect server+schedules 死亡窗口跨夜，晨检 09:05
才发现——晚间死亡丢整晚拍点（不可回填面）。本模块周期判定 goalx serve
栈三进程健康，按三态行动（deployment 定拍 */30 挂 schedules.py，手动/
演练入口 ``goalx watchdog``）：

- healthy：三进程全在，no-op（debug 一行，常态静默）；
- partial：任一在、任一缺——**零动作**+WARNING（含存活进程清单）。红线
  （2026-09-22 多栈事故先例）：``task serve-schedules`` 不做存量判别，
  serve 存活时再拉起=双 Runner 抢活；部分存活只告警待人，绝不自动补。
  **唯一例外**（2026-11-23）：外部入口 ``main``（launchd）以
  ``external=True`` 运行——**恰好只缺调度进程**（prefect server 与 API 在役）
  时走 dead 同一套锁内拉起，落账 ``reason=schedules-only``。调度进程单独
  死亡时原只能告警（实录：06:18 被外部信号停掉后断档 2h50m、漏 7 拍，
  看门狗连报 5 次「部分存活」零动作）。serve 内定拍不走例外；
- dead：三进程全无——**flock 拉起互斥**（``.scratch/watchdog.lock``，
  持锁跨 spawn+确认窗；锁内重探见调度进程在役、或见 serve-schedules
  进程树（task 包装层在而其 python 不可见）即 abort——他方已拉起/正在
  起，不重复拉）
  → **异己 goalx 栈守卫**（任一 venv 的 goalx 实体在场即 hold 拒绝，
  防多栈）→ ``task serve-schedules`` 拉起（PREFECT_HOME/PREFECT_API_URL
  语义由 Taskfile 环境承载，此处不传），拉起落账 ``.scratch/watchdog.log``
  （晨检第 31 项读 24h 拉起次数；pid 字段 pgid 语义——start_new_session
  下 task 包装进程即进程组长，收队姿势 ``kill -- -<pid>`` TERM 整组）。

**双 Runner 的最后一道闸不在本模块**：调度进程入口 ``schedules.main``
自带单实例锁（``.scratch/serve.lock``）——看门狗拉起撞上人手重启、或包装
层阶段签名还不可见时，后到的 python 进程拿不到锁即退出（2026-11-26
correctness 审查 F1/F2：单靠重探看不到「正在起」的进程）。

**维护标记** ``.scratch/watchdog.hold``（只对外部入口生效）：在场则仅缺
调度与全死两条拉起面都不动作——计划内停栈的显式出口，崩溃与人为停机在
进程面上无法区分；残留会让下一次夜间单死复现「只告警不救」，故每个外部
周期都 WARNING，晨检第 31 项亮黄。用完务必删除。

进程判别按命令行 **venv 路径**，不按端口（ditto 占 Prefect 默认 4200，
goalx 专端口 4201 只是旁证）：goalx 三组件的实体进程=argv[0] 是本 venv
解释器（本模块运行所在 ``sys.prefix``，如 ``/…/goalx/.venv``）且组件签名
出现在 ``-c`` 之前的参数里——ditto 的 prefect server / uv·task 包装进程
（``uv run --no-sync python -m …``）不以该路径开头，天然排除；``pgrep -a``
列出的探测者自身与祖先 shell 也不会因命令文本里嵌着签名而误判在役。
``pgrep`` 须带 ``-a``：macOS 默认排除自身与全部祖先进程，serve 内定拍的
祖先正是调度进程——不带则内部视角恒判调度缺席（2026-11-23 实录 68 个
周期全报 ``missing: ['schedules']``，同刻外部探测健康；修后至 11-26 约
165 周期全 healthy）。

watchdog 自身跑在 serve 进程里，deployment 路径能观察到的常态是 healthy
或 partial（server+schedules 缺席 API），且以 ``external=False`` 运行：
宿主就是调度进程，它不在时定拍也不在；内部视角不许有拉起权。dead 与
「仅缺调度进程」两个拉起面都服务外部触发（launchd 每 30 分钟、
``goalx watchdog`` 演练）。
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol

from loguru import logger

from goalx_backend.config import get_settings
from goalx_backend.data import ops_alerts
from goalx_backend.errors import GoalxError

type WatchdogVerdict = Literal[
    "healthy",
    "dead",
    "unresponsive_hang",
    "foreign_or_held",
]

HEALTHY = "healthy"
PARTIAL = "partial"
DEAD = "dead"
UNRESPONSIVE_HANG = "unresponsive_hang"
FOREIGN_OR_HELD = "foreign_or_held"

DEFAULT_READYZ_URL = "http://127.0.0.1:8000/readyz"
DEFAULT_READYZ_TIMEOUT_SECONDS = 3.0
DEFAULT_MAX_HEARTBEAT_STALENESS_SECONDS = 600.0

SCHEDULES = "schedules"
API = "api"

#: 组件签名（D-5 单进程 Granian + 内嵌 APScheduler；Prefect 4201 已废除）
_COMPONENT_SIGNATURES: tuple[tuple[str, str], ...] = ((API, "-m goalx_backend.server"),)

#: 拉起面组件（单进程 `task server` 同时承载 API 与内嵌 APScheduler）
_SERVE_COMPONENTS = (API,)

#: 异己 goalx 栈签名（任一 venv 的 goalx 实体在场即拒绝拉起——多栈防线）
_FOREIGN_SIGNATURES = ("-m goalx_backend.server", "-m goalx_backend.schedules")
_ANY_VENV_HINT = "/.venv/bin/"

_EVIDENCE_MAX_CHARS = 160
_PGREP_TIMEOUT_SECONDS = 10.0
_CONFIRM_SECONDS = 90.0
_POLL_SECONDS = 3.0

WATCHDOG_LOG_NAME = "watchdog.log"
_LOCK_NAME = "watchdog.lock"
_FOREIGN_LEDGER_MAX_CHARS = 400

#: 仅缺调度进程的拉起原因（watchdog.log ``event=pullup reason=`` 取值，与 dead 同形）
SCHEDULES_ONLY = "schedules-only"

#: 维护标记生效时的动作原因（出参 ``reason``；不落拉起账）
MAINTENANCE_HOLD = "maintenance-hold"

#: 维护标记文件名：外部入口见到它即不拉起（仅缺调度与全死两条拉起面都管；
#: 计划内停栈的显式出口——崩溃与人为停机在进程面上无法区分）
HOLD_NAME = "watchdog.hold"

#: serve-schedules 启动树的 go-task 包装进程命令行（整行恰为这两个词——
#: 命令文本里提到它的 shell/grep/编辑器不算）。它是调度进程树整个生命
#: 周期都在的父进程：调度 python 在役时栈是 healthy，走不到拉起分支；
#: 到了拉起分支还见到它=这棵树的 python 不可见（人手重启的头半秒/上次
#: 拉起卡在 server 健康检查），再拉即重复起。漏认（绝对路径起 task）
#: 无害：双 Runner 由 serve 单实例闸兜底
_LAUNCH_CMD = ("task", "server")


class ProbeError(GoalxError, RuntimeError):
    """进程枚举失败（pgrep 缺席/非零退出/超时）——fail-closed 零动作。"""

    default_http_status = 503


@dataclass(frozen=True)
class StackHealth:
    """goalx serve 栈三态判定结果（纯由命令行清单推导）。"""

    status: str  # HEALTHY | PARTIAL | DEAD
    alive: tuple[str, ...]
    missing: tuple[str, ...]
    evidence: tuple[str, ...]  # "组件=命中命令行(截断)"——WARNING/取证用
    # 异己 goalx 栈（任一 venv 的 goalx 实体，非本 venv）命令行清单（截断）
    # ——dead 拉起守卫用（F2 多栈防线）；缺省空（直构测试形态）
    foreign: tuple[str, ...] = ()
    # serve-schedules 启动树在途（命令行整行 == task serve-schedules）——锁内
    # 重探见到即中止，防看门狗与人手/上一次拉起重复起；缺省 False
    launching: bool = False


@dataclass(frozen=True)
class PullupResult:
    """一次拉起动作的结果（watchdog.log 落账字段源）。"""

    outcome: str  # up / timeout / exit:<rc> / spawn-error:<因> / confirm-error:<因>
    pid: int | None
    state_after: str  # 确认窗末次探测栈态（spawn-error/confirm-error 时 "unknown"）


class _ProcLike(Protocol):
    """Popen 注入口（测试 stub；subprocess.Popen 结构兼容）。"""

    @property
    def pid(self) -> int: ...

    def poll(self) -> int | None: ...


def venv_marker() -> str:
    """Goalx venv 路径（本进程 sys.prefix 解析）——goalx 实体进程判别标记。"""
    return str(Path(sys.prefix).resolve())


def _is_component(cmd: str, venv_marker: str, signature: str) -> bool:
    """
    实体进程判别：命令行以本 venv 解释器路径开头，且签名出现在 ``-c`` 之前。

    锚定解释器前缀——``pgrep -a`` 会列出探测者自身的命令行与祖先 shell，
    其命令文本里可能恰好嵌着签名：shell 以 shell 路径开头、``-c`` 之后是
    代码文本，二者都不算在役（误判在役=掩盖真死亡）。按前缀匹配而不按
    空白切分：venv 路径含空格时切分会让真进程永远匹配不上（误判缺席=
    盲拉起，比误判在役危险）。
    """
    if not (cmd == venv_marker or cmd.startswith(venv_marker + "/")):
        return False
    return signature in cmd.split(" -c ", 1)[0]


def classify_stack(cmdlines: Sequence[str], *, venv_marker: str) -> StackHealth:
    """
    纯函数三态判定：命令行清单 + venv 判别标记 → healthy/partial/dead。

    组件在役=存在实体进程（argv[0] 为本 venv 解释器且参数含组件签名，
    见 :func:`_is_component`——ditto 的 prefect server、uv/task 包装进程、
    祖先 shell 不误计）。空标记拒绝（空串匹配一切命令行，判别失效=可能盲
    拉起双栈）。附带异己 goalx 栈清单（任一 venv 的 goalx 实体、非本
    venv——ditto 无 goalx 签名不误计，uv/task 包装进程无 venv 路径不计）
    与 serve-schedules 启动树在途旗。
    """
    if not venv_marker:
        raise ValueError("venv_marker 为空：空标记匹配一切命令行，判别失效")
    alive: list[str] = []
    missing: list[str] = []
    evidence: list[str] = []
    for component, signature in _COMPONENT_SIGNATURES:
        matched = next(
            (cmd for cmd in cmdlines if _is_component(cmd, venv_marker, signature)),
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
    foreign = tuple(
        cmd[:_EVIDENCE_MAX_CHARS]
        for cmd in cmdlines
        if _ANY_VENV_HINT in cmd
        and venv_marker not in cmd
        and any(signature in cmd for signature in _FOREIGN_SIGNATURES)
    )
    launching = any(tuple(cmd.split()) == _LAUNCH_CMD for cmd in cmdlines)
    return StackHealth(
        status=status,
        alive=tuple(alive),
        missing=tuple(missing),
        evidence=tuple(evidence),
        foreign=foreign,
        launching=launching,
    )


def list_process_cmdlines() -> list[str]:
    """
    Pgrep 全量进程命令行（``pgrep -a -fl '.*'``，"PID 命令行"逐行取命令行）。

    ``-a`` 纳入祖先进程：macOS pgrep 默认排除自身与**全部祖先**——serve 进程
    内的定拍跑在调度进程的子进程里，调度进程正是它 pgrep 的祖先，缺 ``-a``
    则恒判 ``schedules`` 缺席（2026-11-23 实录：serve 内 68 个周期全报
    ``missing: ['schedules']``，外部探测同刻健康）。

    非零退出/超时/pgrep 缺席一律 ProbeError——枚举不可用≠无进程，调用方
    fail-closed 零动作，不得把失败当空清单去拉起。
    """
    pgrep = shutil.which("pgrep")
    if pgrep is None:
        raise ProbeError("pgrep 不在 PATH（which 解析失败）")
    try:
        result = subprocess.run(  # noqa: S603 which 解析后的固定参数只读枚举
            [pgrep, "-a", "-fl", ".*"],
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


def pullup_lock_path() -> Path:
    """拉起互斥锁文件路径（主仓库 .scratch/watchdog.lock）。"""
    return default_repo_root() / ".scratch" / _LOCK_NAME


def hold_marker_path() -> Path:
    """
    维护标记路径（主仓库 .scratch/watchdog.hold）。

    在场=外部入口两条拉起面都不拉起。
    """
    return default_repo_root() / ".scratch" / HOLD_NAME


@contextmanager
def _flock_exclusive(path: Path) -> Generator[None]:
    """
    独占 flock 锁（阻塞获取；进程退出自动释放）。

    flock 按打开文件描述互斥——同进程两把 fd 亦互斥（并发周期能真串行化，
    POSIX record lock 无此性质故取 flock）；Popen close_fds 默认不向拉起
    子进程泄漏锁 fd，锁随本周期 with 块释放。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _serve_up(health: StackHealth) -> bool:
    """serve-schedules 承载的两组件（prefect server+schedules）是否在役。"""
    return all(component in health.alive for component in _SERVE_COMPONENTS)


def _launchd_safe_env() -> dict[str, str]:
    """Ensure Homebrew / user-local tool directories exist on PATH under launchd."""
    env = dict(os.environ)
    existing = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    seen = set(existing)
    for extra in (
        "/opt/homebrew/bin",
        "/usr/local/bin",
        str(Path.home() / ".local" / "bin"),
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ):
        if extra not in seen:
            existing.append(extra)
            seen.add(extra)
    env["PATH"] = os.pathsep.join(existing)
    return env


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
      start_new_session ⇒ task 包装进程即新会话/进程组长（pid==pgid），
      收队姿势 ``kill -- -<pid>``（TERM 整组）——只 pkill 包装进程会留
      孤儿 Runner 抢活（9-22 事故实录）；
    - 确认窗内轮询 serve 两组件在役即 "up"；task 包装进程退出即
      "exit:<rc>"（起失败）；窗尽仍未见即 "timeout"——超时**不 kill**：
      宁可留人查。
    """
    root = repo_root if repo_root is not None else default_repo_root()
    serve_log = root / ".scratch" / "goalx-server.log"
    serve_log.parent.mkdir(parents=True, exist_ok=True)
    spawn_env = _launchd_safe_env()
    with serve_log.open("a", encoding="utf-8") as sink:
        try:
            proc = popen(
                ["task", "server"],
                cwd=root,
                env=spawn_env,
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
    checks = max(1, int(confirm_seconds / poll_seconds))
    for _ in range(checks):
        try:
            health = probe()
        except ProbeError as exc:
            return _confirm_error(proc.pid, exc)
        if _serve_up(health):
            return PullupResult("up", proc.pid, health.status)
        rc = proc.poll()
        if rc is not None:
            return PullupResult(f"exit:{rc}", proc.pid, health.status)
        sleep(poll_seconds)
    # timeout 的 state_after 取离窗尽最近一次探测（锁内重探语义同源）
    try:
        return PullupResult("timeout", proc.pid, probe().status)
    except ProbeError as exc:
        return _confirm_error(proc.pid, exc)


def _confirm_error(pid: int, exc: ProbeError) -> PullupResult:
    """
    确认窗内探测失败≠拉起失败：包装层已在跑，pid 如实留账。

    记成 ``spawn-error`` 且 pid=n/a 会让照账处置的人再起一个（2026-11-26
    correctness F9）。
    """
    logger.error(
        "watchdog 拉起确认窗内探测失败（serve 已 spawn，pid={}）：{}", pid, exc
    )
    return PullupResult(f"confirm-error:{type(exc).__name__}", pid, "unknown")


def append_ledger_event(path: Path, *, now: datetime, event: str, detail: str) -> None:
    """事件落账一行（append-only；晨检只计 event=pullup 行，他事件旁证）。"""
    stamp = now.astimezone(UTC).isoformat(timespec="seconds")
    line = f"{stamp} event={event} {detail}\n"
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


def count_recent_unresponsive_hangs(
    path: Path, *, now: datetime, hours: float = 24.0
) -> int:
    """Count ``event=unresponsive-hang`` ledger entries within the past ``hours``."""
    if not path.is_file():
        return 0
    aware_now = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    cutoff = aware_now - timedelta(hours=hours)
    count = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stamp, _, rest = line.partition(" ")
        if not rest.startswith("event=unresponsive-hang "):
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


def scheduler_heartbeat_path(corpus_root: Path | None = None) -> Path:
    """Canonical on-disk heartbeat file written by ``EmbeddedScheduler``."""
    root = corpus_root if corpus_root is not None else get_settings().corpus_root
    return root / "runtime" / "scheduler_heartbeat.json"


_HEARTBEAT_STOPPED_SENTINEL = "__scheduler_not_running__"


def default_heartbeat_file_probe(
    heartbeat_path: Path | None = None,
) -> str | None:
    """Read ``<corpus_root>/runtime/scheduler_heartbeat.json`` heartbeat timestamp."""
    path = heartbeat_path if heartbeat_path is not None else scheduler_heartbeat_path()
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("scheduler_heartbeat.json must be a JSON object")
    if raw.get("running") is not True:
        return _HEARTBEAT_STOPPED_SENTINEL
    hb = raw.get("heartbeat_at")
    return hb if isinstance(hb, str) and hb.strip() else None


def default_readyz_probe(
    url: str = DEFAULT_READYZ_URL,
    *,
    timeout: float = DEFAULT_READYZ_TIMEOUT_SECONDS,
) -> tuple[int, dict[str, object]]:
    """Probe local ``/readyz`` endpoint over HTTP with bounded timeout."""
    req = urllib.request.Request(url, method="GET")  # noqa: S310 local loopback probe
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            status = int(resp.status)
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body_raw = exc.read().decode("utf-8", errors="replace")
        try:
            decoded = json.loads(body_raw)
            parsed: dict[str, object] = decoded if isinstance(decoded, dict) else {}
        except json.JSONDecodeError:
            parsed = {"detail": body_raw[:200]}
        return int(exc.code), parsed
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("readyz response must be a JSON object")
    return status, data


def _parse_iso_utc(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=UTC) if raw.tzinfo is None else raw.astimezone(UTC)
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (
        parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    )


def _validate_heartbeat_value(
    hb_raw: object,
    *,
    now: datetime,
    max_heartbeat_staleness_seconds: float,
) -> str | None:
    if hb_raw is None:
        return "heartbeat_missing"
    if hb_raw == _HEARTBEAT_STOPPED_SENTINEL:
        return "scheduler_not_running"
    hb_dt = _parse_iso_utc(hb_raw)
    if hb_dt is None:
        return "heartbeat_invalid"
    aware_now = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    age_seconds = (aware_now - hb_dt).total_seconds()
    if age_seconds > max_heartbeat_staleness_seconds:
        return f"heartbeat_stale:{int(age_seconds)}s"
    return None


def _check_external_heartbeat_freshness(
    body: dict[str, object],
    *,
    heartbeat_probe: Callable[[], datetime | str | None] | None,
    now: datetime,
    max_heartbeat_staleness_seconds: float,
) -> str | None:
    running = body.get("scheduler_running")
    if running not in (True, "true"):
        return (
            "heartbeat_missing"
            if "heartbeat_at" not in body and "scheduler_running" not in body
            else "scheduler_not_running"
        )
    http_err = _validate_heartbeat_value(
        body.get("heartbeat_at"),
        now=now,
        max_heartbeat_staleness_seconds=max_heartbeat_staleness_seconds,
    )
    if http_err is not None:
        return http_err
    probe_fn = (
        heartbeat_probe if heartbeat_probe is not None else default_heartbeat_file_probe
    )
    try:
        file_hb: object = probe_fn()
    except Exception as exc:
        return f"heartbeat_probe_error:{type(exc).__name__}"
    return _validate_heartbeat_value(
        file_hb,
        now=now,
        max_heartbeat_staleness_seconds=max_heartbeat_staleness_seconds,
    )


def _check_heartbeat_freshness(
    body: dict[str, object],
    *,
    heartbeat_probe: Callable[[], datetime | str | None] | None,
    now: datetime,
    max_heartbeat_staleness_seconds: float,
    external: bool = False,
) -> str | None:
    if external:
        return _check_external_heartbeat_freshness(
            body,
            heartbeat_probe=heartbeat_probe,
            now=now,
            max_heartbeat_staleness_seconds=max_heartbeat_staleness_seconds,
        )
    if heartbeat_probe is not None:
        try:
            hb_raw: object = heartbeat_probe()
        except Exception as exc:
            return f"heartbeat_probe_error:{type(exc).__name__}"
        return _validate_heartbeat_value(
            hb_raw,
            now=now,
            max_heartbeat_staleness_seconds=max_heartbeat_staleness_seconds,
        )
    hb_raw = body.get("heartbeat_at")
    if hb_raw is None:
        return (
            "heartbeat_missing"
            if body.get("scheduler_running") in (True, "true")
            else None
        )
    return _validate_heartbeat_value(
        hb_raw,
        now=now,
        max_heartbeat_staleness_seconds=max_heartbeat_staleness_seconds,
    )


def _evaluate_liveness_triad(
    *,
    readyz_probe: Callable[[], tuple[int, dict[str, object]]],
    heartbeat_probe: Callable[[], datetime | str | None] | None,
    now: datetime,
    max_heartbeat_staleness_seconds: float,
    external: bool = False,
) -> str | None:
    """Return hang reason string when ``/readyz`` or heartbeat fails; else None."""
    try:
        status_code, body = readyz_probe()
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return f"readyz_error:{type(exc).__name__}"
    if status_code != 200 or body.get("status") != "ready":  # noqa: PLR2004
        return f"readyz_status:{status_code}"
    return _check_heartbeat_freshness(
        body,
        heartbeat_probe=heartbeat_probe,
        now=now,
        max_heartbeat_staleness_seconds=max_heartbeat_staleness_seconds,
        external=external,
    )


def _emit_hang_alert_safely(
    alert_fn: Callable[[str, str], object] | None,
    *,
    reason: str,
    alive: tuple[str, ...],
) -> None:
    if alert_fn is None:
        return
    title = "GoalX 服务假死告警 (unresponsive_hang)"
    body = (
        f"进程在役 ({list(alive)}) 但探活失败：{reason}。"
        "看门狗仅告警留账，严禁盲目双启第二实例。"
    )
    try:
        alert_fn(title, body)
    except Exception as exc:
        logger.error("watchdog alert dispatch failed: {}", exc)


def _handle_healthy_triad(  # noqa: PLR0913
    health: StackHealth,
    *,
    readyz_probe: Callable[[], tuple[int, dict[str, object]]] | None,
    heartbeat_probe: Callable[[], datetime | str | None] | None,
    alert_fn: Callable[[str, str], object] | None,
    max_heartbeat_staleness_seconds: float,
    log_path: Path,
    now: datetime,
    external: bool = False,
) -> dict[str, object]:
    probe_http = readyz_probe if readyz_probe is not None else default_readyz_probe
    hang_reason = _evaluate_liveness_triad(
        readyz_probe=probe_http,
        heartbeat_probe=heartbeat_probe,
        now=now,
        max_heartbeat_staleness_seconds=max_heartbeat_staleness_seconds,
        external=external,
    )
    if hang_reason is not None:
        logger.error(
            "watchdog: unresponsive_hang——进程在役 {} 但探活失败 ({})，仅告警不拉起",
            list(health.alive),
            hang_reason,
        )
        _append_ledger_safely(
            log_path,
            now=now,
            event="unresponsive-hang",
            detail=(
                f"reason={hang_reason} outcome=alert_only alive={list(health.alive)}"
            ),
        )
        _emit_hang_alert_safely(alert_fn, reason=hang_reason, alive=health.alive)
        return {
            "state": HEALTHY,
            "verdict": UNRESPONSIVE_HANG,
            "action": "alert_only",
            "reason": hang_reason,
            "alive": list(health.alive),
        }
    logger.debug("watchdog: 栈健康（{} 全在役）", "/".join(health.alive))
    return {
        "state": HEALTHY,
        "verdict": HEALTHY,
        "action": "noop",
        "alive": list(health.alive),
    }


def _handle_foreign_stack(
    health: StackHealth, *, log_path: Path, now: datetime
) -> dict[str, object]:
    logger.warning(
        "watchdog: 异己 goalx 栈在场（任一 venv 实体）——拒绝拉起"
        + "（防多栈/孤儿 Runner），清单：{}",
        list(health.foreign),
    )
    _append_ledger_safely(
        log_path,
        now=now,
        event="foreign-hold",
        detail=(
            f"reason=foreign-stack outcome=hold state_after={health.status}"
            + f" foreign_n={len(health.foreign)} foreign="
            + " ; ".join(health.foreign)[:_FOREIGN_LEDGER_MAX_CHARS]
        ),
    )
    return {
        "state": health.status,
        "verdict": FOREIGN_OR_HELD,
        "action": "hold",
        "foreign": list(health.foreign),
    }


def run_watchdog_cycle(  # noqa: PLR0913 - explicit testable probes
    *,
    probe: Callable[[], StackHealth] = probe_stack,
    spawn: Callable[[], PullupResult] = pull_up_stack,
    readyz_probe: Callable[[], tuple[int, dict[str, object]]] | None = None,
    heartbeat_probe: Callable[[], datetime | str | None] | None = None,
    alert_fn: Callable[[str, str], object] | None = None,
    max_heartbeat_staleness_seconds: float = DEFAULT_MAX_HEARTBEAT_STALENESS_SECONDS,
    log_path: Path | None = None,
    lock_path: Path | None = None,
    now: datetime | None = None,
    external: bool = False,
    hold_path: Path | None = None,
) -> dict[str, object]:
    """
    一个守护周期：进程签名 + ``/readyz`` + 调度心跳三联四态判定。

    四态 ``verdict``（与既有 ``state`` / ``action`` 兼容并行）：
    - ``healthy``：本 venv 进程唯一在役 ∧ /readyz 200 ∧ 心跳新鲜 → no-op；
    - ``dead``：无本栈进程且无维护标记/异己栈 → 锁内复核后安全拉起；
    - ``unresponsive_hang``：进程在役但 /readyz 超时/异常或心跳陈旧 →
      写入 ``event=unresponsive-hang`` 台账并调用 ``alert_fn``，**绝不拉起**；
    - ``foreign_or_held``：维护标记（外部入口）或异己工作树进程在场 → 零动作。
    """
    resolved_now = now or datetime.now(UTC)
    resolved_log = log_path if log_path is not None else watchdog_log_path()
    hold = _external_hold(external, hold_path)
    held = hold is not None and hold.exists()
    try:
        health = probe()
    except ProbeError as exc:
        logger.error("watchdog 进程探测失败，零动作（fail-closed）：{}", exc)
        return {"state": "probe-error", "action": "none", "error": str(exc)}
    if held:
        return {
            "state": health.status,
            "verdict": FOREIGN_OR_HELD,
            "action": "hold",
            "reason": MAINTENANCE_HOLD,
            **({"alive": list(health.alive)} if health.alive else {}),
        }
    if health.foreign:
        return _handle_foreign_stack(health, log_path=resolved_log, now=resolved_now)
    if health.status == HEALTHY:
        return _handle_healthy_triad(
            health,
            readyz_probe=readyz_probe,
            heartbeat_probe=heartbeat_probe,
            alert_fn=alert_fn,
            max_heartbeat_staleness_seconds=max_heartbeat_staleness_seconds,
            log_path=resolved_log,
            now=resolved_now,
            external=external,
        )
    lock = lock_path if lock_path is not None else pullup_lock_path()
    schedules_only = health.missing == (SCHEDULES,)
    if health.status == PARTIAL and not (external and not held and schedules_only):
        logger.warning(
            "watchdog: 栈部分存活——零动作（部分存活不动，防多栈/孤儿 Runner），"
            + "缺席 {}；存活进程：{}",
            list(health.missing),
            list(health.evidence),
        )
        return {
            "state": PARTIAL,
            "verdict": FOREIGN_OR_HELD,
            "action": "hold",
            "alive": list(health.alive),
            "missing": list(health.missing),
            "evidence": list(health.evidence),
        }
    return _locked_pullup_action(
        probe=probe,
        spawn=spawn,
        log=resolved_log,
        lock=lock,
        now=resolved_now,
        reason=SCHEDULES_ONLY if schedules_only else DEAD,
        hold=hold,
    )


def _external_hold(external: bool, hold_path: Path | None) -> Path | None:
    """
    外部入口的维护标记路径；内部入口恒 None（不触文件系统）。

    标记在场即告警——栈健康时也报：遗留的标记会让下一次夜间单死复现
    2026-11-23 的「只告警不救」，必须可见。
    """
    if not external:
        return None
    resolved = hold_path if hold_path is not None else hold_marker_path()
    if resolved.exists():
        logger.warning(
            "watchdog: 维护标记在场（{}）——不拉起；维护结束务必删除", resolved
        )
    return resolved


def _locked_pullup_action(
    *,
    probe: Callable[[], StackHealth],
    spawn: Callable[[], PullupResult],
    log: Path,
    lock: Path,
    now: datetime,
    reason: str,
    hold: Path | None = None,
) -> dict[str, object]:
    """
    拉起处置：互斥锁内「重探 → 异己守卫 → spawn+确认窗 → 落账」。

    dead 与仅缺调度进程共用。``reason`` 进账（dead / schedules-only），
    首探栈态由它推出（仅缺调度进程是 partial，不是 dead），出参与日志如实。
    ``hold``=外部入口的维护标记路径（内部入口 None 不查）：锁内复核，
    首探之后才建的标记也认。
    """
    state = PARTIAL if reason == SCHEDULES_ONLY else DEAD
    with _flock_exclusive(lock):
        try:
            recheck = probe()
        except ProbeError as exc:
            logger.error("watchdog 锁内重探失败，零动作（fail-closed）：{}", exc)
            return {"state": "probe-error", "action": "none", "error": str(exc)}
        if hold is not None and hold.exists():
            logger.warning("watchdog: 锁内复核见维护标记在场（{}）——不拉起", hold)
            return {
                "state": state,
                "verdict": FOREIGN_OR_HELD,
                "action": "hold",
                "reason": MAINTENANCE_HOLD,
            }
        if API in recheck.alive:
            logger.warning(
                "watchdog: 锁内重探见 API 进程在役（{}）——中止拉起"
                + "（他方已拉起，防双栈）",
                recheck.status,
            )
            return {
                "state": state,
                "verdict": HEALTHY,
                "action": "abort",
                "recheck": recheck.status,
            }
        if recheck.launching and not recheck.foreign:
            logger.warning(
                "watchdog: 锁内重探见 task server 进程树在途"
                + "（包装层在、python 不可见）——中止拉起，不重复拉"
            )
            return {
                "state": state,
                "verdict": DEAD,
                "action": "abort",
                "recheck": recheck.status,
            }
        if recheck.foreign:
            logger.warning(
                "watchdog: 异己 goalx 栈在场（任一 venv 实体）——拒绝拉起"
                + "（防多栈/孤儿 Runner），清单：{}",
                list(recheck.foreign),
            )
            _append_ledger_safely(
                log,
                now=now,
                event="foreign-hold",
                detail=(
                    f"reason=foreign-stack outcome=hold state_after={recheck.status}"
                    + f" foreign_n={len(recheck.foreign)} foreign="
                    + " ; ".join(recheck.foreign)[:_FOREIGN_LEDGER_MAX_CHARS]
                ),
            )
            return {
                "state": state,
                "verdict": FOREIGN_OR_HELD,
                "action": "hold",
                "foreign": list(recheck.foreign),
            }
        logger.warning(
            "watchdog: {}——task server 拉起",
            "栈全死（单进程 API 皆无）" if reason == DEAD else "仅调度进程缺席",
        )
        try:
            result = spawn()
        except (
            Exception
        ) as exc:  # 拉起面任何异常都落账可见，不炸周期（flow 失败面弱于账）
            logger.exception("watchdog 拉起异常")
            result = PullupResult(
                outcome=f"spawn-error:{type(exc).__name__}",
                pid=None,
                state_after="unknown",
            )
    # pid 字段 pgid 语义：start_new_session ⇒ pid==pgid（收队 kill -- -<pid>）
    pid_note = f"{result.pid}(pgid)" if result.pid is not None else "n/a"
    _append_ledger_safely(
        log,
        now=now,
        event="pullup",
        detail=(
            f"reason={reason} outcome={result.outcome}"
            + f" pid={pid_note} state_after={result.state_after}"
        ),
    )
    return {
        "state": state,
        "verdict": DEAD,
        "action": "pullup",
        "outcome": result.outcome,
        "pid": result.pid,
        "state_after": result.state_after,
    }


def _append_ledger_safely(
    path: Path, *, now: datetime, event: str, detail: str
) -> None:
    """落账（OSError 只告警不炸周期——拉起已执行/拒绝已定，账面不回滚）。"""
    try:
        append_ledger_event(path, now=now, event=event, detail=detail)
    except OSError as exc:
        logger.error("watchdog 落账失败（event={}，动作已定）：{}", event, exc)


def _default_alert_fn(title: str, body: str) -> object:
    return ops_alerts.emit_alert(
        get_settings(),
        fingerprint="watchdog_unresponsive_hang",
        title=title,
        body=body,
        severity="critical",
    )


def main(probe_only: bool = False) -> int:
    """
    手动/演练入口（``python -m goalx_backend.watchdog`` / ``goalx watchdog``）。

    rc：周期态 probe-error / unresponsive_hang、拉起 spawn-error / confirm-error
    返 1（演练脚本/launchd 可判失败）；其余 0；probe-only 成功恒 0。
    """
    if probe_only:
        health = probe_stack()
        payload: dict[str, object] = {
            "status": health.status,
            "alive": list(health.alive),
            "missing": list(health.missing),
            "evidence": list(health.evidence),
            "foreign": list(health.foreign),
            "launching": health.launching,
        }
        rc = 0
    else:
        # 外部入口（launchd 每 30 分钟/手动演练）：唯一打开「仅缺调度进程」
        # 自愈、维护标记与双通道假死告警的地方——serve 内定拍已移出默认集
        payload = run_watchdog_cycle(external=True, alert_fn=_default_alert_fn)
        outcome = str(payload.get("outcome", ""))
        failed = (
            payload.get("state") == "probe-error"
            or payload.get("verdict") == UNRESPONSIVE_HANG
            or outcome.startswith(("spawn-error", "confirm-error"))
        )
        rc = 1 if failed else 0
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return rc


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
