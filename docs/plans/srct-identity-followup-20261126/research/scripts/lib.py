"""共享装载函数（只读 /tmp 副本；不碰生产）。"""

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow.parquet as pq

TMP = Path("/tmp/goalx-ticket01")
BJ = timezone(timedelta(hours=8))


def load_catalog():
    """研究库快照 → 已链行列表（dict）。"""
    con = sqlite3.connect(f"file:{TMP / 'research.db'}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    out = {}
    for r in con.execute("SELECT * FROM jc_srct_catalog WHERE status='linked'"):
        d = dict(r)
        d["meta_d"] = json.loads(d["meta"] or "{}")
        out[str(d["jc_match_id"])] = d
    con.close()
    return out


def load_jc():
    """JC latest 紧凑表 → dict（had/hhad 解析成 list，时间转 UTC datetime）。"""
    tbl = pq.read_table(TMP / "out/jc_compact.parquet")
    out = {}
    for b in tbl.to_pylist():
        had = []
        for d, t, h, dd, a in json.loads(b["had"]):
            if d and t and h and dd and a:
                try:
                    ts = datetime.strptime(d + " " + t, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).astimezone(timezone.utc)
                    had.append((ts, float(h), float(dd), float(a)))
                except ValueError:
                    continue
        hhad = []
        for d, t, h, dd, a, gl in json.loads(b["hhad"]):
            if d and t and h and dd and a:
                try:
                    ts = datetime.strptime(d + " " + t, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).astimezone(timezone.utc)
                    hhad.append((ts, float(h), float(dd), float(a), None if gl in ("", None) else int(gl)))
                except ValueError:
                    continue
        out[b["sid"]] = {**b, "had_t": had, "hhad_t": hhad, "results_l": json.loads(b["results"])}
    return out


def load_books():
    """源T 1x2 开盘/收盘 per (sid, book) → dict[sid] -> list of dict。"""
    tbl = pq.read_table(TMP / "out/srct_1x2_books.parquet")
    out = {}
    for r in tbl.to_pylist():
        d = {
            "book": r["bookmaker_id"],
            "competition": r["competition"],
            "kickoff": r["kickoff"],
            "n_events": r["n_events"],
        }
        for k in ("opening", "closing", "last_seen"):
            v = r[k]
            if v is None or v["odds_home"] is None:
                d[k] = None
            else:
                d[k] = (float(v["odds_home"]), float(v["odds_draw"]), float(v["odds_away"]), v["published_at"])
        out.setdefault(r["sid"], []).append(d)
    return out


def norm(h, d, a):
    """赔率三 → 归一隐含概率（按比例去水）。"""
    ih, idd, ia = 1.0 / h, 1.0 / d, 1.0 / a
    s = ih + idd + ia
    return ih / s, idd / s, ia / s
