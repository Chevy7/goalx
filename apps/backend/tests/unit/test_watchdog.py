"""serve 栈守护测试（edge-correct-20261118 票 15）：三态判定与动作分支。

判定纯函数用注入的命令行清单测（不真起进程）——ditto 判别（venv 路径
而非端口）、uv/task 包装进程不计入是两个核心漏判面。动作分支（healthy
no-op / partial 零动作 / dead 拉起+落账 / 复核翻态 abort / 探测失败
fail-closed）注入 probe/spawn stub；pgrep 枚举与拉起确认窗全 stub——
测试绝不触真实 task 拉起（防多栈事故红线在测试层同样成立）。
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from goalx_backend import flows
from goalx_backend import watchdog as wd

NOW = datetime(2026, 11, 20, 1, 5, tzinfo=UTC)  # 北京 09:05

MARKER = "/Users/chevy/Desktop/code/goalx/.venv"
GOALX_SERVER_CMD = (
    f"{MARKER}/bin/python3 {MARKER}/bin/prefect server start"
    " --host 127.0.0.1 --port 4201"
)
GOALX_SCHEDULES_CMD = f"{MARKER}/bin/python3 -m goalx_backend.schedules"
GOALX_API_CMD = (
    f"{MARKER}/bin/python3 -m goalx_backend.server goalx_backend.main:app"
    " --interface asgi --host 127.0.0.1 --port 8000"
)
# ditto 的 prefect server：同签名不同 venv 路径（4200 端口）——不得计入
DITTO_SERVER_CMD = (
    "/Users/chevy/Desktop/code/ditto/.venv/bin/python3"
    " /Users/chevy/Desktop/code/ditto/.venv/bin/prefect server start"
    " --host 127.0.0.1 --port 4200"
)
# 异己 goalx 栈（goalx worktree 自有 venv 的 serve 实体）：本栈三态判 dead，
# 但拉起守卫必须拒绝（F2 多栈防线）
FOREIGN_SCHEDULES_CMD = (
    "/Users/chevy/Desktop/code/goalx.worktrees/local-x/.venv/bin/python3"
    " -m goalx_backend.schedules"
)
# uv/task 包装进程：命令行含组件签名但无 venv 路径——不得计入
WRAPPER_CMDS = (
    "uv run --no-sync prefect server start --host 127.0.0.1 --port 4201",
    "uv run --no-sync python -m goalx_backend.schedules",
    "nohup task serve-schedules",
)
NOISE_CMDS = (
    "/usr/libexec/logd",
    "pgrep -fl .*",
    "/Applications/Vim.app/Contents/MacOS/Vim /repo/schedules.py",
)


def _health(cmdlines: list[str]) -> wd.StackHealth:
    """注入命令行清单的三态判定快捷口。"""
    return wd.classify_stack(cmdlines, venv_marker=MARKER)


def test_classify_healthy_with_ditto_and_wrappers_present() -> None:
    """三进程全在=healthy；ditto server/包装进程同场不扰动判定。"""
    health = _health(
        [
            GOALX_SERVER_CMD,
            GOALX_SCHEDULES_CMD,
            GOALX_API_CMD,
            DITTO_SERVER_CMD,
            *WRAPPER_CMDS,
            *NOISE_CMDS,
        ]
    )
    assert health.status == wd.HEALTHY
    assert health.alive == (wd.PREFECT_SERVER, wd.SCHEDULES, wd.API)
    assert health.missing == ()
    assert len(health.evidence) == 3
    # 本栈全在役：无异己信号（ditto/包装进程不含 goalx 签名，foreign 空）
    assert health.foreign == ()


def test_classify_ditto_server_is_not_goalx_server() -> None:
    """ditto 的 prefect server（4200）不冒充 goalx server——全缺=dead。"""
    health = _health([DITTO_SERVER_CMD, *NOISE_CMDS])
    assert health.status == wd.DEAD
    assert wd.PREFECT_SERVER in health.missing
    assert health.evidence == ()
    # ditto 是异己 prefect 非 goalx：不触发异己 goalx 守卫
    assert health.foreign == ()


def test_classify_foreign_goalx_stack_detected() -> None:
    """F2：异 venv 的 goalx 实体不进本栈三态（仍 dead）但进 foreign 清单。"""
    health = _health([FOREIGN_SCHEDULES_CMD, DITTO_SERVER_CMD, *WRAPPER_CMDS])
    assert health.status == wd.DEAD  # 本 venv 三组件全缺
    assert len(health.foreign) == 1
    assert "goalx_backend.schedules" in health.foreign[0]
    # uv/task 包装进程（无 venv 路径）不算异己实体
    assert not any("uv run" in item for item in health.foreign)


@pytest.mark.parametrize(
    ("cmdlines", "expected_missing"),
    [
        ([GOALX_SERVER_CMD, GOALX_SCHEDULES_CMD], (wd.API,)),
        ([GOALX_SCHEDULES_CMD, GOALX_API_CMD], (wd.PREFECT_SERVER,)),
        ([GOALX_SERVER_CMD, GOALX_API_CMD], (wd.SCHEDULES,)),
    ],
    ids=["api-dead", "server-dead", "schedules-dead"],
)
def test_classify_partial_variants(
    cmdlines: list[str], expected_missing: tuple[str, ...]
) -> None:
    """任一在任一缺=partial，缺席名单准确（供 WARNING/人工处置）。"""
    health = _health(cmdlines)
    assert health.status == wd.PARTIAL
    assert health.missing == expected_missing
    assert set(expected_missing).isdisjoint(health.alive)


def test_classify_wrapper_processes_do_not_count() -> None:
    """仅 uv/task 包装进程（无 venv 路径）不算在役——判 dead。"""
    assert _health(list(WRAPPER_CMDS)).status == wd.DEAD


def test_classify_empty_marker_rejected() -> None:
    """空 venv 标记拒绝（空串匹配一切命令行=判别失效，盲拉起风险）。"""
    with pytest.raises(ValueError, match="venv_marker"):
        wd.classify_stack([GOALX_API_CMD], venv_marker="")


def test_list_process_cmdlines_parses_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """pgrep "PID 命令行" 解析；非零退出/二进制缺席/超时一律 ProbeError。"""
    argv_seen: list[str] = []

    def fake_run_ok(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        # macOS pgrep -a -fl 输出形如 "PID 命令行"（单空格分隔；无空格行=壳行跳过）
        argv_seen.extend(str(part) for part in args[0])
        return subprocess.CompletedProcess(
            args, 0, "123 /bin/launchd\n456 /venv/bin/python -m x\nbogus\n", ""
        )

    monkeypatch.setattr(wd.subprocess, "run", fake_run_ok)
    assert wd.list_process_cmdlines() == ["/bin/launchd", "/venv/bin/python -m x"]
    # -a 纳入祖先进程：macOS pgrep 默认排除自身与全部祖先——serve 内定拍的
    # 祖先即调度进程，缺 -a 则永远判缺席（2026-11-23 实录 68 周期全误报）
    assert argv_seen[1:] == ["-a", "-fl", ".*"]

    def fake_run_norc(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 1, "", "")

    monkeypatch.setattr(wd.subprocess, "run", fake_run_norc)
    with pytest.raises(wd.ProbeError, match="rc=1"):
        wd.list_process_cmdlines()

    def fake_run_missing(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("pgrep")

    monkeypatch.setattr(wd.subprocess, "run", fake_run_missing)
    with pytest.raises(wd.ProbeError, match="pgrep 枚举失败"):
        wd.list_process_cmdlines()

    def fake_run_timeout(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd="pgrep", timeout=10)

    monkeypatch.setattr(wd.subprocess, "run", fake_run_timeout)
    with pytest.raises(wd.ProbeError, match="pgrep 枚举失败"):
        wd.list_process_cmdlines()

    # pgrep 不在 PATH：which 解析失败先挡（不触 subprocess；放末段防
    # which→None 补丁污染前述分支）
    monkeypatch.setattr(wd.shutil, "which", lambda _name: None)
    with pytest.raises(wd.ProbeError, match="不在 PATH"):
        wd.list_process_cmdlines()


def _boom_spawn() -> wd.PullupResult:
    raise AssertionError("此态不得拉起")


def test_cycle_healthy_noop(tmp_path: Path) -> None:
    """healthy=no-op：不拉起、不落账（debug 静默，常态零增长）。"""

    def probe() -> wd.StackHealth:
        return _health([GOALX_SERVER_CMD, GOALX_SCHEDULES_CMD, GOALX_API_CMD])

    out = wd.run_watchdog_cycle(
        probe=probe, spawn=_boom_spawn, log_path=tmp_path / "watchdog.log", now=NOW
    )
    assert out["action"] == "noop"
    assert out["state"] == wd.HEALTHY
    assert not (tmp_path / "watchdog.log").exists()


def test_cycle_partial_holds_zero_action(tmp_path: Path) -> None:
    """partial=零动作+告警清单（红线：部分存活不动）；不落账。"""

    def probe() -> wd.StackHealth:
        return _health([GOALX_SCHEDULES_CMD])

    out = wd.run_watchdog_cycle(
        probe=probe, spawn=_boom_spawn, log_path=tmp_path / "watchdog.log", now=NOW
    )
    assert out["action"] == "hold"
    assert out["missing"] == [wd.PREFECT_SERVER, wd.API]
    evidence = cast("list[str]", out["evidence"])
    assert any(item.startswith("schedules=") for item in evidence)
    assert not (tmp_path / "watchdog.log").exists()


def test_cycle_dead_pulls_up_and_logs(tmp_path: Path) -> None:
    """dead=锁内重探仍 dead 才拉起+落账（时间戳/原因/outcome/pid 齐全，
    pid 标 pgid 语义——F4）。"""
    spawned: list[str] = []

    def probe() -> wd.StackHealth:
        return _health([])

    def spawn() -> wd.PullupResult:
        spawned.append("called")
        return wd.PullupResult("up", 4242, "partial")

    out = wd.run_watchdog_cycle(
        probe=probe,
        spawn=spawn,
        log_path=tmp_path / "watchdog.log",
        lock_path=tmp_path / "watchdog.lock",
        now=NOW,
    )
    assert spawned == ["called"]
    assert out == {
        "state": wd.DEAD,
        "action": "pullup",
        "outcome": "up",
        "pid": 4242,
        "state_after": "partial",
    }
    line = (tmp_path / "watchdog.log").read_text(encoding="utf-8")
    assert line.startswith(NOW.isoformat(timespec="seconds"))
    assert " event=pullup reason=dead outcome=up pid=4242(pgid)" in line


def test_cycle_dead_spawn_crash_still_logs(tmp_path: Path) -> None:
    """拉起面异常不炸周期且落账 spawn-error（动作账面优先于 flow 失败面）。"""

    def probe() -> wd.StackHealth:
        return _health([])

    def spawn() -> wd.PullupResult:
        raise RuntimeError("task exploded")

    out = wd.run_watchdog_cycle(
        probe=probe,
        spawn=spawn,
        log_path=tmp_path / "watchdog.log",
        lock_path=tmp_path / "watchdog.lock",
        now=NOW,
    )
    assert out["action"] == "pullup"
    assert out["outcome"] == "spawn-error:RuntimeError"
    assert out["state_after"] == "unknown"
    assert "outcome=spawn-error:RuntimeError" in (tmp_path / "watchdog.log").read_text(
        encoding="utf-8"
    )


def test_cycle_dead_recheck_flip_aborts(tmp_path: Path) -> None:
    """dead 锁内重探见 serve 组件在役=abort（他方已拉起——防双栈闸）。"""
    states: Iterator[wd.StackHealth] = iter(
        [_health([]), _health([GOALX_SERVER_CMD, GOALX_SCHEDULES_CMD])]
    )

    def probe() -> wd.StackHealth:
        return next(states)

    out = wd.run_watchdog_cycle(
        probe=probe,
        spawn=_boom_spawn,
        log_path=tmp_path / "watchdog.log",
        lock_path=tmp_path / "watchdog.lock",
        now=NOW,
    )
    assert out == {"state": wd.DEAD, "action": "abort", "recheck": wd.PARTIAL}
    assert not (tmp_path / "watchdog.log").exists()


def test_cycle_foreign_goalx_stack_blocks_spawn(tmp_path: Path) -> None:
    """F2：异 venv goalx 实体在场+本 venv 全缺——拒绝拉起（hold+清单落账）。"""

    def probe() -> wd.StackHealth:
        return _health([FOREIGN_SCHEDULES_CMD])

    out = wd.run_watchdog_cycle(
        probe=probe,
        spawn=_boom_spawn,
        log_path=tmp_path / "watchdog.log",
        lock_path=tmp_path / "watchdog.lock",
        now=NOW,
    )
    assert out["action"] == "hold"
    assert out["state"] == wd.DEAD
    foreign = cast("list[str]", out["foreign"])
    assert len(foreign) == 1
    assert "goalx_backend.schedules" in foreign[0]
    line = (tmp_path / "watchdog.log").read_text(encoding="utf-8")
    assert "event=foreign-hold" in line
    assert "foreign_n=1" in line
    # 拒绝不进拉起账（晨检计数只认 event=pullup）
    assert wd.count_recent_pullups(tmp_path / "watchdog.log", now=NOW) == 0


def test_cycle_pullup_mutex_serializes_double_spawn(tmp_path: Path) -> None:
    """F1：并发双周期经 flock 串行化——spawn 恰一次；后到者锁内重探见
    serve 组件在役即 abort 不动作。"""
    a_in_spawn = threading.Event()
    release_a = threading.Event()
    serve_up = threading.Event()
    spawn_calls: list[int] = []
    counts: dict[str, int] = {"a": 0, "b": 0}
    results: dict[str, dict[str, object]] = {}

    def make_probe(tag: str) -> Callable[[], wd.StackHealth]:
        def probe() -> wd.StackHealth:
            counts[tag] += 1
            if serve_up.is_set():
                return _health([GOALX_SERVER_CMD, GOALX_SCHEDULES_CMD])
            return _health([])

        return probe

    def spawn() -> wd.PullupResult:
        spawn_calls.append(1)
        a_in_spawn.set()
        assert release_a.wait(timeout=10)  # A 持锁停在确认窗内
        serve_up.set()
        return wd.PullupResult("up", 5150, wd.PARTIAL)

    def run_cycle(tag: str) -> None:
        results[tag] = wd.run_watchdog_cycle(
            probe=make_probe(tag),
            spawn=spawn,
            log_path=tmp_path / "watchdog.log",
            lock_path=tmp_path / "watchdog.lock",
            now=NOW,
        )

    thread_a = threading.Thread(target=run_cycle, args=("a",))
    thread_a.start()
    assert a_in_spawn.wait(timeout=10)  # A 已持锁、在 spawn 确认窗内
    thread_b = threading.Thread(target=run_cycle, args=("b",))
    thread_b.start()
    # B 首探完成（counts.b>=1）即已抵锁口；无互斥则此刻 B 会径直再 spawn
    deadline = time.monotonic() + 10
    while counts["b"] < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.1)  # 让 B 真正阻塞在 flock
    assert len(spawn_calls) == 1
    release_a.set()
    thread_a.join(timeout=10)
    thread_b.join(timeout=10)
    assert not thread_a.is_alive()
    assert not thread_b.is_alive()
    assert len(spawn_calls) == 1  # 后到者锁内重探不动作
    assert results["a"]["action"] == "pullup"
    assert results["b"] == {"state": wd.DEAD, "action": "abort", "recheck": wd.PARTIAL}
    assert (tmp_path / "watchdog.log").read_text(encoding="utf-8").count(
        "event=pullup"
    ) == 1


def test_cycle_probe_error_fails_closed(tmp_path: Path) -> None:
    """探测失败=零动作（fail-closed：枚举不可用≠无进程，不得盲拉起）。"""

    def probe() -> wd.StackHealth:
        raise wd.ProbeError("pgrep rc=1")

    out = wd.run_watchdog_cycle(
        probe=probe, spawn=_boom_spawn, log_path=tmp_path / "watchdog.log", now=NOW
    )
    assert out["action"] == "none"
    assert out["state"] == "probe-error"
    assert not (tmp_path / "watchdog.log").exists()


def test_count_recent_pullups_window(tmp_path: Path) -> None:
    """24h 窗计数：窗内 event=pullup 计、过期不计、坏行/他事件跳过；缺席=0。"""
    log = tmp_path / "watchdog.log"
    log.write_text(
        "\n".join(
            [
                f"{(NOW - timedelta(hours=30)).isoformat(timespec='seconds')}"
                " event=pullup reason=dead outcome=up pid=1 state_after=partial",
                f"{(NOW - timedelta(hours=2)).isoformat(timespec='seconds')}"
                " event=pullup reason=dead outcome=timeout pid=2 state_after=dead",
                "garbage-no-fields",
                f"{(NOW - timedelta(hours=1)).isoformat(timespec='seconds')}"
                " event=other reason=x",
                "not-a-date event=pullup reason=dead outcome=up pid=3 state_after=x",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    assert wd.count_recent_pullups(log, now=NOW) == 1
    assert wd.count_recent_pullups(tmp_path / "absent.log", now=NOW) == 0


class _FakeProc:
    """Popen stub：pid 固定；exit_rc=None 恒运行，否则 poll 即退出码。"""

    def __init__(self, exit_rc: int | None = None) -> None:
        self.pid = 5150
        self.exit_rc = exit_rc

    def poll(self) -> int | None:
        return self.exit_rc


def test_pull_up_stack_confirms_up(tmp_path: Path) -> None:
    """拉起=task serve-schedules 后台 daemon（脱离会话+日志追加）；确认窗内
    serve 两组件在役即 up。"""
    captured: dict[str, Any] = {}

    def fake_popen(*args: Any, **kwargs: Any) -> _FakeProc:
        captured.update(kwargs)
        return _FakeProc()

    states: Iterator[wd.StackHealth] = iter(
        [_health([]), _health([GOALX_SERVER_CMD, GOALX_SCHEDULES_CMD])]
    )

    def probe() -> wd.StackHealth:
        return next(states)

    result = wd.pull_up_stack(
        repo_root=tmp_path,
        probe=probe,
        popen=fake_popen,
        sleep=lambda _seconds: None,
    )
    # up 的 state_after=partial：serve 两组件在役即 up——API 是独立
    # task server 不在 serve-schedules 拉起面（缺 API 由下周期 partial 告警）
    assert result == wd.PullupResult("up", 5150, wd.PARTIAL)
    # daemon 语义：仓库根 cwd + 脱离会话 + 输出追加 prefect-serve.log
    assert captured["cwd"] == tmp_path
    assert captured["start_new_session"] is True
    assert Path(captured["stdout"].name).name == "prefect-serve.log"
    assert Path(captured["stdout"].name).parent == tmp_path / ".scratch"


def test_pull_up_stack_timeout_never_kills(tmp_path: Path) -> None:
    """确认窗尽仍无 serve 组件=timeout——绝不 kill 包装进程（孤儿 Runner 先例）。"""

    def probe() -> wd.StackHealth:
        return _health([GOALX_API_CMD])

    result = wd.pull_up_stack(
        repo_root=tmp_path,
        probe=probe,
        popen=lambda *args, **kwargs: _FakeProc(),
        sleep=lambda _seconds: None,
        confirm_seconds=0.4,
        poll_seconds=0.2,
    )
    assert result.outcome == "timeout"
    assert result.state_after == wd.PARTIAL


def test_pull_up_stack_wrapper_exit_reported(tmp_path: Path) -> None:
    """task 包装进程退出（起失败）=exit:<rc> 落账可见。"""

    def probe() -> wd.StackHealth:
        return _health([])

    result = wd.pull_up_stack(
        repo_root=tmp_path,
        probe=probe,
        popen=lambda *args, **kwargs: _FakeProc(exit_rc=2),
        sleep=lambda _seconds: None,
    )
    assert result == wd.PullupResult("exit:2", 5150, wd.DEAD)


def test_pull_up_stack_spawn_error(tmp_path: Path) -> None:
    """task 二进制缺席（OSError）=spawn-error 落账，不炸周期。"""

    def boom(*args: Any, **kwargs: Any) -> _FakeProc:
        raise OSError(2, "No such file or directory")

    def probe() -> wd.StackHealth:
        return _health([])

    result = wd.pull_up_stack(
        repo_root=tmp_path,
        probe=probe,
        popen=boom,
        sleep=lambda _seconds: None,
    )
    assert result.outcome.startswith("spawn-error:")
    assert "FileNotFoundError(2)" in result.outcome
    assert result.pid is None
    assert result.state_after == "unknown"


def test_main_probe_and_cycle(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """手动入口：--probe 只读报态；缺省跑一周期（JSON 出参同源）。外部入口
    （launchd 同款）必须开启「仅缺调度进程」自愈。"""
    monkeypatch.setattr(
        wd,
        "probe_stack",
        lambda: _health([GOALX_SERVER_CMD, GOALX_SCHEDULES_CMD, GOALX_API_CMD]),
    )
    assert wd.main(probe_only=True) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == wd.HEALTHY
    assert payload["missing"] == []

    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(
        wd,
        "run_watchdog_cycle",
        lambda **kwargs: seen.append(kwargs) or {"state": wd.PARTIAL, "action": "hold"},
    )
    assert wd.main() == 0
    assert json.loads(capsys.readouterr().out) == {
        "state": wd.PARTIAL,
        "action": "hold",
    }
    assert seen == [{"external": True}]


def test_stack_watchdog_flow_is_thin_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """flow 薄壳：裸编排体（.fn）直通 run_watchdog_cycle 返回体；serve 内
    路径不开自愈（宿主在时它才在跑，且内部视角不许有拉起权）。"""
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(
        wd,
        "run_watchdog_cycle",
        lambda **kwargs: seen.append(kwargs) or {"state": wd.HEALTHY, "action": "noop"},
    )
    assert flows.stack_watchdog_flow.fn() == {"state": wd.HEALTHY, "action": "noop"}
    assert seen == [{}]


def test_main_rc_semantics(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """F5：周期 probe-error/spawn-error 返 1；健康周期与 probe-only 返 0。"""
    monkeypatch.setattr(
        wd,
        "run_watchdog_cycle",
        lambda **kwargs: {
            "state": "probe-error",
            "action": "none",
            "error": "pgrep rc=1",
        },
    )
    assert wd.main() == 1
    capsys.readouterr()
    monkeypatch.setattr(
        wd,
        "run_watchdog_cycle",
        lambda **kwargs: {
            "state": wd.DEAD,
            "action": "pullup",
            "outcome": "spawn-error:FileNotFoundError(2)",
            "pid": None,
            "state_after": "unknown",
        },
    )
    assert wd.main() == 1
    capsys.readouterr()
    monkeypatch.setattr(
        wd,
        "run_watchdog_cycle",
        lambda **kwargs: {"state": wd.HEALTHY, "action": "noop"},
    )
    assert wd.main() == 0
    capsys.readouterr()
    monkeypatch.setattr(
        wd,
        "probe_stack",
        lambda: _health([GOALX_SERVER_CMD, GOALX_SCHEDULES_CMD, GOALX_API_CMD]),
    )
    assert wd.main(probe_only=True) == 0


# ---------------------------------------------------------------------------
# 2026-11-23 仅缺调度进程自愈（外部入口专属；serve 内路径不开）


def _schedules_dead() -> wd.StackHealth:
    """prefect server + API 在役、仅调度进程缺席（2026-11-23 06:18 实录形态）。"""
    return _health([GOALX_SERVER_CMD, GOALX_API_CMD])


def _selfheal_cycle(
    tmp_path: Path,
    *,
    probe: Callable[[], wd.StackHealth],
    spawn: Callable[[], wd.PullupResult] = _boom_spawn,
) -> dict[str, object]:
    """开自愈的一周期快捷口（维护标记指向 tmp——测试绝不触真实标记路径）。"""
    return wd.run_watchdog_cycle(
        probe=probe,
        spawn=spawn,
        log_path=tmp_path / "watchdog.log",
        lock_path=tmp_path / "watchdog.lock",
        now=NOW,
        external=True,
        hold_path=tmp_path / "watchdog.hold",
    )


def test_cycle_schedules_only_holds_without_selfheal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """serve 内路径（缺省不开自愈）：仅缺调度进程仍只告警，且不触标记路径。"""

    def _boom_marker() -> Path:
        raise AssertionError("未开自愈不得解析维护标记路径")

    monkeypatch.setattr(wd, "hold_marker_path", _boom_marker)
    out = wd.run_watchdog_cycle(
        probe=_schedules_dead,
        spawn=_boom_spawn,
        log_path=tmp_path / "watchdog.log",
        now=NOW,
    )
    assert out["action"] == "hold"
    assert out["missing"] == [wd.SCHEDULES]
    assert not (tmp_path / "watchdog.log").exists()


def test_cycle_schedules_only_pulls_up_when_enabled(tmp_path: Path) -> None:
    """外部入口开自愈：仅缺调度进程→走 dead 同款锁内拉起+落账，原因可辨。"""
    spawned: list[int] = []

    def spawn() -> wd.PullupResult:
        spawned.append(1)
        return wd.PullupResult("up", 5151, wd.HEALTHY)

    out = _selfheal_cycle(tmp_path, probe=_schedules_dead, spawn=spawn)
    assert spawned == [1]
    assert out == {
        "state": wd.PARTIAL,
        "action": "pullup",
        "outcome": "up",
        "pid": 5151,
        "state_after": wd.HEALTHY,
    }
    line = (tmp_path / "watchdog.log").read_text(encoding="utf-8")
    assert "event=pullup reason=schedules-only outcome=up pid=5151(pgid)" in line
    # 晨检第 31 项只认 event=pullup：自愈拉起同样计入
    assert wd.count_recent_pullups(tmp_path / "watchdog.log", now=NOW) == 1


def test_cycle_selfheal_is_narrow_to_schedules_only(tmp_path: Path) -> None:
    """自愈只认「恰好缺调度进程」：调度+API 同缺仍只告警（不扩红线）。"""

    def probe() -> wd.StackHealth:
        return _health([GOALX_SERVER_CMD])

    out = _selfheal_cycle(tmp_path, probe=probe)
    assert out["action"] == "hold"
    assert out["missing"] == [wd.SCHEDULES, wd.API]
    assert not (tmp_path / "watchdog.log").exists()


def test_cycle_schedules_only_hold_marker_blocks(tmp_path: Path) -> None:
    """维护标记在场=不自愈（崩溃与计划内停调度在进程面上不可区分——
    计划内停调度的显式出口）；不落账。"""
    (tmp_path / "watchdog.hold").touch()
    out = _selfheal_cycle(tmp_path, probe=_schedules_dead)
    assert out["action"] == "hold"
    assert out["reason"] == wd.MAINTENANCE_HOLD  # 与全死/锁内复核同形
    assert out["missing"] == [wd.SCHEDULES]
    assert not (tmp_path / "watchdog.log").exists()


def test_cycle_schedules_only_recheck_runner_alive_aborts(tmp_path: Path) -> None:
    """锁内重探见调度进程在役（他方已拉起）=abort，绝不双 Runner。"""
    states: Iterator[wd.StackHealth] = iter(
        [
            _schedules_dead(),
            _health([GOALX_SERVER_CMD, GOALX_SCHEDULES_CMD, GOALX_API_CMD]),
        ]
    )
    out = _selfheal_cycle(tmp_path, probe=lambda: next(states))
    assert out == {"state": wd.PARTIAL, "action": "abort", "recheck": wd.HEALTHY}
    assert not (tmp_path / "watchdog.log").exists()


def test_cycle_schedules_only_foreign_stack_blocks(tmp_path: Path) -> None:
    """多栈防线对自愈同样生效：异己 goalx 栈在场即拒绝拉起（hold+清单落账）。"""

    def probe() -> wd.StackHealth:
        return _health([GOALX_SERVER_CMD, GOALX_API_CMD, FOREIGN_SCHEDULES_CMD])

    out = _selfheal_cycle(tmp_path, probe=probe)
    assert out["action"] == "hold"
    assert out["state"] == wd.PARTIAL
    foreign = cast("list[str]", out["foreign"])
    assert len(foreign) == 1
    assert "event=foreign-hold" in (tmp_path / "watchdog.log").read_text(
        encoding="utf-8"
    )
    assert wd.count_recent_pullups(tmp_path / "watchdog.log", now=NOW) == 0


def test_cycle_dead_recheck_runner_only_alive_aborts(tmp_path: Path) -> None:
    """dead 锁内重探收紧：只要本 venv 调度进程在役即中止——原判据要求
    server+调度同时在役，调度在而 server 缺时会再拉一个 Runner。"""
    states: Iterator[wd.StackHealth] = iter(
        [_health([]), _health([GOALX_SCHEDULES_CMD])]
    )

    out = wd.run_watchdog_cycle(
        probe=lambda: next(states),
        spawn=_boom_spawn,
        log_path=tmp_path / "watchdog.log",
        lock_path=tmp_path / "watchdog.lock",
        now=NOW,
    )
    assert out == {"state": wd.DEAD, "action": "abort", "recheck": wd.PARTIAL}
    assert not (tmp_path / "watchdog.log").exists()


# ---------------------------------------------------------------------------
# 2026-11-26 correctness 审查批修（F1–F5、F9）


#: serve 拉起包装层的真实命令行（go-task 进程，恰两个词）
LAUNCH_WRAPPER_CMD = "task serve-schedules"


def test_classify_launch_wrapper_in_flight_flag() -> None:
    """拉起包装层在途旗：命令行尾两词恰为 task serve-schedules 才算——命令
    文本里提到它的 shell/编辑器不算（否则任何一次 grep 都会挡住拉起）。"""
    inflight = _health([GOALX_SERVER_CMD, GOALX_API_CMD, LAUNCH_WRAPPER_CMD])
    assert inflight.launching is True
    noisy = f"/bin/zsh -c . snapshot; ps aux | grep {LAUNCH_WRAPPER_CMD}"
    assert _health([GOALX_SERVER_CMD, GOALX_API_CMD, noisy]).launching is False


def test_classify_signature_must_sit_on_venv_interpreter_prefix() -> None:
    """F4：pgrep -a 会列出探测者自身与祖先 shell——命令文本里嵌着签名不算
    在役（误判在役=掩盖真死亡）。只有 argv[0] 是本 venv 解释器、且签名在
    -c 之前的参数里才算；前缀相邻的 venv（.venv-x）也不是本 venv。"""
    prober = f'{MARKER}/bin/python3 -I -c import x; sig="{GOALX_SCHEDULES_CMD}"'
    ancestor_shell = f"/bin/zsh -c . snap; {GOALX_SCHEDULES_CMD} --drill"
    sibling_venv = (
        "/Users/chevy/Desktop/code/goalx/.venv-x/bin/python3 -m goalx_backend.schedules"
    )
    health = _health(
        [GOALX_SERVER_CMD, GOALX_API_CMD, prober, ancestor_shell, sibling_venv]
    )
    assert wd.SCHEDULES in health.missing  # 三者都不是在役的调度进程
    assert health.status == wd.PARTIAL
    assert not any(item.startswith("schedules=") for item in health.evidence)


def test_cycle_schedules_only_inflight_wrapper_aborts(tmp_path: Path) -> None:
    """F1：人手重启正处于 uv/task 包装层阶段（python 子进程还没露头，签名
    不可见）——锁内重探必须看见包装层并中止，否则拉起第二个 Runner。"""
    states: Iterator[wd.StackHealth] = iter(
        [
            _schedules_dead(),
            _health(
                [
                    GOALX_SERVER_CMD,
                    GOALX_API_CMD,
                    LAUNCH_WRAPPER_CMD,
                    "uv run --no-sync python -m goalx_backend.schedules",
                ]
            ),
        ]
    )
    out = _selfheal_cycle(tmp_path, probe=lambda: next(states))
    assert out == {"state": wd.PARTIAL, "action": "abort", "recheck": wd.PARTIAL}
    assert not (tmp_path / "watchdog.log").exists()


def test_cycle_no_respawn_while_pullup_inflight(tmp_path: Path) -> None:
    """F2：上一次拉起的包装层还卡着（server 假死，健康检查未返回）——后续
    周期不得再拉一个；逐周期再拉=包装层堆积，server 一恢复全部放行。"""
    spawned: list[str] = []
    wrapper_up = threading.Event()

    def probe() -> wd.StackHealth:
        lines = [GOALX_SERVER_CMD, GOALX_API_CMD]
        if wrapper_up.is_set():
            lines.append(LAUNCH_WRAPPER_CMD)
        return _health(lines)

    def spawn() -> wd.PullupResult:
        spawned.append("called")
        wrapper_up.set()
        return wd.PullupResult("timeout", 7001, wd.PARTIAL)

    first = _selfheal_cycle(tmp_path, probe=probe, spawn=spawn)
    assert first["action"] == "pullup"
    assert first["outcome"] == "timeout"
    for _ in range(2):  # 之后每个周期：包装层仍在，不重复拉
        later = _selfheal_cycle(tmp_path, probe=probe, spawn=spawn)
        assert later == {"state": wd.PARTIAL, "action": "abort", "recheck": wd.PARTIAL}
    assert spawned == ["called"]
    assert wd.count_recent_pullups(tmp_path / "watchdog.log", now=NOW) == 1


def test_cycle_hold_marker_created_after_first_probe(tmp_path: Path) -> None:
    """F3：首探之后（等锁期间/重探之前）才建的维护标记——锁内复核要认，
    不拉起、不落账。"""
    hold = tmp_path / "watchdog.hold"
    calls: list[int] = []

    def probe() -> wd.StackHealth:
        calls.append(1)
        if len(calls) == 2:  # 锁内重探这一刻标记已存在
            hold.touch()
        return _schedules_dead()

    out = _selfheal_cycle(tmp_path, probe=probe)
    assert out == {"state": wd.PARTIAL, "action": "hold", "reason": wd.MAINTENANCE_HOLD}
    assert not (tmp_path / "watchdog.log").exists()


def test_cycle_hold_marker_blocks_dead_pullup_too(tmp_path: Path) -> None:
    """F5：维护标记对外部入口的两条拉起面都生效——全死也不拉（计划内全停
    栈不必再去卸 launchd）；不落账。"""
    (tmp_path / "watchdog.hold").touch()
    out = _selfheal_cycle(tmp_path, probe=lambda: _health([]))
    assert out == {"state": wd.DEAD, "action": "hold", "reason": wd.MAINTENANCE_HOLD}
    assert not (tmp_path / "watchdog.log").exists()


def test_cycle_hold_marker_is_inert_for_internal_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """serve 内入口不看标记（也不触标记路径）：全死照旧拉起——该形态在
    serve 内本不可达，此处钉住内部/外部语义不串。"""

    def _boom_marker() -> Path:
        raise AssertionError("内部入口不得解析维护标记路径")

    def spawn() -> wd.PullupResult:
        return wd.PullupResult("up", 7002, wd.HEALTHY)

    monkeypatch.setattr(wd, "hold_marker_path", _boom_marker)
    out = wd.run_watchdog_cycle(
        probe=lambda: _health([]),
        spawn=spawn,
        log_path=tmp_path / "watchdog.log",
        lock_path=tmp_path / "watchdog.lock",
        now=NOW,
    )
    assert out == {
        "state": wd.DEAD,
        "action": "pullup",
        "outcome": "up",
        "pid": 7002,
        "state_after": wd.HEALTHY,
    }


def test_pull_up_stack_confirm_probe_error_keeps_pid(tmp_path: Path) -> None:
    """F9：Popen 已成功、确认窗内探测失败——包装层在跑，pid 如实留账；
    记成 spawn-error+pid=n/a 会诱导照账处置的人再起一个。"""

    def probe() -> wd.StackHealth:
        raise wd.ProbeError("pgrep rc=3")

    result = wd.pull_up_stack(
        repo_root=tmp_path,
        probe=probe,
        popen=lambda *args, **kwargs: _FakeProc(),
        sleep=lambda _seconds: None,
    )
    assert result == wd.PullupResult("confirm-error:ProbeError", 5150, "unknown")


def test_main_rc_confirm_error_is_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """confirm-error 与 spawn-error 同判失败（rc=1）：拉起结果未知。"""
    monkeypatch.setattr(
        wd,
        "run_watchdog_cycle",
        lambda **kwargs: {
            "state": wd.DEAD,
            "action": "pullup",
            "outcome": "confirm-error:ProbeError",
            "pid": 5150,
            "state_after": "unknown",
        },
    )
    assert wd.main() == 1
    capsys.readouterr()


# ---------------------------------------------------------------------------
# 2026-11-26 复核小修


def test_classify_tolerates_whitespace_in_venv_path() -> None:
    """复核 R2：venv 路径含空格时真进程不得被判缺席（按前缀匹配，不按空白
    切分——误判缺席=盲拉起，比误判在役危险）。"""
    marker = "/Users/x/My Repo/.venv"
    health = wd.classify_stack(
        [f"{marker}/bin/python3 -m goalx_backend.schedules"], venv_marker=marker
    )
    assert wd.SCHEDULES in health.alive
    # 解释器前缀之后的代码文本里嵌签名仍不算
    prober = f'{marker}/bin/python3 -I -c import x; sig="-m goalx_backend.schedules"'
    health = wd.classify_stack([prober], venv_marker=marker)
    assert wd.SCHEDULES in health.missing


def test_cycle_foreign_stack_diagnosed_before_launch_wrapper(tmp_path: Path) -> None:
    """复核 R1：异己 goalx 栈与 serve-schedules 包装层同在——按真实原因
    （异己栈）告警落账，不被含糊的「拉起在途」抢先。别的 checkout 的包装层
    同样命中在途旗。"""

    def probe() -> wd.StackHealth:
        return _health(
            [GOALX_SERVER_CMD, GOALX_API_CMD, FOREIGN_SCHEDULES_CMD, LAUNCH_WRAPPER_CMD]
        )

    out = _selfheal_cycle(tmp_path, probe=probe)
    assert out["action"] == "hold"
    assert len(cast("list[str]", out["foreign"])) == 1
    assert "event=foreign-hold" in (tmp_path / "watchdog.log").read_text(
        encoding="utf-8"
    )
    assert wd.count_recent_pullups(tmp_path / "watchdog.log", now=NOW) == 0
