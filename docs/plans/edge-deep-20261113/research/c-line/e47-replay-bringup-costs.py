#!/usr/bin/env python3
# E-47 bring-up 作废调用的 cost_ledger 补账（e47-gate1-aborted-attempts.jsonl 里
# 带 cost 的记录——API 已消费但主库写锁期间未入账；同构 record_cost 行形态，
# note=model/surface/scout/e47-gate1/bringup）。用法：从工作树根
#   uv run python .scratch/edge-deep-20261113/research/c-line/e47-replay-bringup-costs.py

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE / "e47-gate1-aborted-attempts.jsonl"


def main() -> int:
    from goalx_backend.data.results import record_cost
    from goalx_backend.db import atomic
    from goalx_backend.llm import client as llm_client

    rows = []
    for line in ARCHIVE.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if "cost_cny" in r:  # 只有 API 完成（有 usage）的记录可补账
            # ts=本地时区 ISO → UTC 秒精度（生产 utc_now_iso 同格式）
            t = dt.datetime.fromisoformat(r["ts"]).astimezone(dt.UTC).replace(microsecond=0)
            rows.append({
                "model": r["model"], "surface": r["surface"],
                "prompt_tokens": r["prompt_tokens"],
                "completion_tokens": r["completion_tokens"],
                "estimated_cny": r["cost_cny"],
                "occurred_at": t.isoformat(),
            })
    print("补账行：%d（另 2 次 glm_chat 写锁失败调用无 usage 不可补，报告脚注披露）" % len(rows))
    for attempt in range(1, 121):
        try:
            rw = sqlite3.connect("data/goalx.db", timeout=120.0)
            rw.row_factory = sqlite3.Row
            with atomic(rw):
                for s in rows:
                    record_cost(
                        rw, llm_client.COST_CATEGORY,
                        units=float(s["prompt_tokens"] + s["completion_tokens"]),
                        amount_cny=s["estimated_cny"],
                        note="%s/%s/%s/e47-gate1/bringup" % (s["model"], s["surface"], "scout"),
                        meta={"model": s["model"], "surface": s["surface"],
                              "purpose": "scout",
                              "prompt_tokens": s["prompt_tokens"],
                              "completion_tokens": s["completion_tokens"]},
                        occurred_at=s["occurred_at"],
                    )
            rw.close()
            print("补账完成（attempt=%d）：¥%.4f" % (attempt, sum(r["estimated_cny"] for r in rows)))
            return 0
        except sqlite3.OperationalError:
            print("写锁仍占用（attempt=%d/120），60s 后重试" % attempt, flush=True)
            time.sleep(60.0)
    print("120 次未得写锁——稍后重跑本脚本")
    return 1


if __name__ == "__main__":
    sys.exit(main())
