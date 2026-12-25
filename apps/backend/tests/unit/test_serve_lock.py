"""serve 单实例闸测试（ops-watchdog-20261123 correctness 审查 F1/F2 批修）。

闸是防双 Runner 的根因修复：看门狗拉起撞人手重启、误起第二个栈时，后到的
python 进程拿不到锁即退出。全部用 tmp 路径——绝不触真实 .scratch/serve.lock。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from goalx_backend import schedules


@pytest.fixture(autouse=True)
def _release_lock_after() -> None:
    """每个用例后关掉本进程持有的锁 fd（等价持锁进程退出）。"""
    yield
    if schedules._SERVE_LOCK.fd is not None:
        os.close(schedules._SERVE_LOCK.fd)
        schedules._SERVE_LOCK.fd = None


def test_lock_path_is_per_checkout_scratch() -> None:
    """锁在主仓库 .scratch/serve.lock（随 checkout 走，worktree 各一把）。"""
    path = schedules.serve_lock_path()
    assert path.name == "serve.lock"
    assert path.parent == Path(__file__).resolve().parents[4] / ".scratch"


def test_second_acquire_is_refused_until_holder_releases(tmp_path: Path) -> None:
    """先到者持锁；同机再取（新 fd，等价第二个进程）被拒；持有者释放后可取。"""
    lock = tmp_path / "serve.lock"
    assert schedules.acquire_serve_lock(lock) is True
    assert schedules.acquire_serve_lock(lock) is False  # 后到的 Runner 退出
    # 持锁进程退出=fd 关闭 → OS 释放 → 不留残锁
    os.close(schedules._SERVE_LOCK.fd)
    schedules._SERVE_LOCK.fd = None
    assert schedules.acquire_serve_lock(lock) is True


def test_lock_unavailable_fails_open(tmp_path: Path) -> None:
    """锁文件自身打不开（OSError）→ 放行并告警：闸是保险，不是可用性前提。
    锁路径压在一个普通文件下面=建目录自然失败，不打全局补丁。"""
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    assert schedules.acquire_serve_lock(blocker / "serve.lock") is True
    assert schedules._SERVE_LOCK.fd is None  # 没拿到 fd 就不占槽


def test_main_refuses_when_lock_held(monkeypatch: pytest.MonkeyPatch) -> None:
    """main() 过不了闸即 SystemExit，不记启动指纹、不 serve（后到的 Runner
    退出——人手重启撞上看门狗拉起时只留一个）。"""
    served: list[object] = []
    fingerprinted: list[int] = []
    monkeypatch.setattr(schedules, "acquire_serve_lock", lambda: False)
    monkeypatch.setattr(schedules, "run_scheduler", lambda *deps: served.extend(deps))
    monkeypatch.setattr(
        schedules, "log_startup_fingerprint", lambda: fingerprinted.append(1)
    )
    with pytest.raises(SystemExit, match="已在役"):
        schedules.main()
    assert served == []
    assert fingerprinted == []


def test_flock_error_other_than_busy_fails_open(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """加锁本身报错（非「已被持有」的 OSError）→ 放行并告警，不拦启动。"""

    def _broken_lock(_fd: int, _op: int) -> None:
        raise OSError(22, "Invalid argument")

    monkeypatch.setattr(schedules.fcntl, "flock", _broken_lock)
    assert schedules.acquire_serve_lock(tmp_path / "serve.lock") is True
    assert schedules._SERVE_LOCK.fd is None
