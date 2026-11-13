"""票 14b · 活体抽验：2026-03 断供窗 3 场 + 覆盖窗对照 2 场（只读源站，礼貌低速）。

判定：缺口窗场若**现在**有 XGNON_PENAlTY → H_race（「永久」结论翻案，回补可行）；
仍无 → H_true_gap 维持。对照场应答健全性（活体可达 + 解析正常）。

礼貌约束：单请求间隔 ≥3s，总请求 ≤15（本脚本=5 stats + 2 detail = 7）。
WAF workaround：shell.browser_ssl_context()（Chrome 套件）+ DESKTOP_UA
（日窗脚本 27 连 200 先例）。URL 模板从主库 .env 运行时注入（代称红线：
实名不落码库/输出）。响应体只落 /tmp，不触语料树。

跑法（主库 .env 注入）：
  cd <本工作树> && uv run python docs/plans/edge-research-20261112/research/14b-live-probe.py
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

from goalx_backend.config import get_settings
from goalx_backend.data.ingest import shell
from goalx_backend.data.ingest.srct import (
    _DETAIL_TITLE_MARKER,
    _STATS_JSON_MARKER,
    is_content_404,
)

load_dotenv("/Users/chevy/Desktop/code/goalx/.env")  # 主库真值（本脚本不落输出）

SAMPLES: tuple[tuple[str, str, str, str], ...] = (
    # (sid, 窗口, 联赛, 开球)
    ("2798462", "gap", "英冠", "2026-03-14"),
    ("2791948", "gap", "比甲", "2026-03-15"),
    ("2813079", "gap", "土超", "2026-03-19"),
    ("2798365", "ctrl", "英冠", "2026-01-31"),
    ("2789368", "ctrl", "英超", "2026-01-31"),
)
DETAIL_EXTRA: tuple[str, ...] = ("2798462", "2813079")  # gap 场补打 detail 页
MIN_GAP_SECONDS = 3.5
OUT = Path("/tmp/14b-live-pages")
XG_KINDS = ("EXPECTED_GOALS", "XGOT", "XGNON_PENAlTY", "XGOPEN_PlAY", "XGSET_PlAY")


def stats_xg_kinds(body: bytes) -> tuple[list[str], dict[str, tuple[str, str]] | None]:
    """stats 页 → (在场 xG 键, NP 值)；坏页 raise ValueError。"""
    text = body.decode("utf-8-sig", errors="replace")
    if is_content_404(text):
        raise ValueError("pseudo-404")
    m = re.search(rf"{_STATS_JSON_MARKER}\s*=\s*(\{{.*)", text, re.S)
    if m is None:
        raise ValueError("no jsonData")
    obj, _ = json.JSONDecoder().raw_decode(m.group(1))
    items = (obj.get("techStat") or {}).get("itemList") or []
    kinds = [str(i.get("kind")) for i in items if i.get("kind")]
    present = [k for k in XG_KINDS if k in kinds]
    np_row = next((i for i in items if i.get("kind") == "XGNON_PENAlTY"), None)
    np_vals = (
        (
            str((np_row.get("home") or {}).get("value")),
            str((np_row.get("away") or {}).get("value")),
        )
        if np_row
        else None
    )
    return present, np_vals


def detail_xg_rows(body: bytes) -> list[str]:
    """detail 页 → 技统条 xG 行名清单（value 不入判读，行名足够）。"""
    text = body.decode("utf-8-sig", errors="replace")
    if _DETAIL_TITLE_MARKER not in text or is_content_404(text):
        return []
    rows: list[str] = []
    for data in re.findall(r"<li class='lists'>.*?<div class='data'>(.*?)</div>", text, re.S):
        cells = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c)).strip()
            for c in re.findall(r"<span[^>]*>(.*?)</span>", data, re.S)
        ]
        cells = [c for c in cells if c]
        if len(cells) >= 3 and ("xg" in cells[1].lower() or "预期进球" in cells[1]):
            rows.append(cells[1])
    return rows


def main() -> None:
    settings = get_settings()
    OUT.mkdir(exist_ok=True)
    requests_made = 0
    results: list[str] = []
    with httpx.Client(
        verify=shell.browser_ssl_context(), timeout=20.0, trust_env=True
    ) as client:
        def fetch(label: str, url: str, referer: str | None = None) -> httpx.Response:
            nonlocal requests_made
            if requests_made:
                time.sleep(MIN_GAP_SECONDS)
            headers = {"User-Agent": shell.DESKTOP_UA}
            if referer:
                headers["Referer"] = referer
            requests_made += 1
            return client.get(url, headers=headers)

        for sid, window, league, kickoff in SAMPLES:
            url = str(settings.srct_stats_url).format(sid=sid)
            try:
                r = fetch(f"stats:{sid}", url)
                (OUT / f"{sid}-stats.html").write_bytes(r.content)
                if r.status_code != 200:
                    results.append(f"{sid} {window} {league} {kickoff} stats -> HTTP {r.status_code}")
                    continue
                kinds, np_vals = stats_xg_kinds(r.content)
                np_txt = f" NP值(主,客)={np_vals}" if np_vals else ""
                results.append(
                    f"{sid} {window} {league} {kickoff} stats 200 "
                    f"xG键={','.join(kinds) if kinds else '无'}{np_txt}"
                )
            except Exception as exc:  # noqa: BLE001 单场失败不炸整跑
                results.append(f"{sid} {window} {league} {kickoff} stats -> EXC {type(exc).__name__}: {exc}")
        for sid in DETAIL_EXTRA:
            url = str(settings.srct_detail_url).format(sid=sid)
            try:
                r = fetch(f"detail:{sid}", url)
                (OUT / f"{sid}-detail.html").write_bytes(r.content)
                if r.status_code != 200:
                    results.append(f"{sid} detail -> HTTP {r.status_code}")
                    continue
                rows = detail_xg_rows(r.content)
                results.append(
                    f"{sid} detail 200 技统xG行={rows if rows else '无'}"
                )
            except Exception as exc:  # noqa: BLE001
                results.append(f"{sid} detail -> EXC {type(exc).__name__}: {exc}")
    print(f"总请求 {requests_made}（预算 15）")
    for line in results:
        print(line)


if __name__ == "__main__":
    main()
