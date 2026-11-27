"""只读：看一份竞彩计算器原始响应的结构（在售行的字段：名字 + 赔率是否同条）。"""

import gzip
import json
import sys
from pathlib import Path

D = Path("/Users/chevy/Desktop/code/goalx/data/observations/sporttery")
files = sorted(D.glob("*.json.gz"))
# 找一份较大的（在售场次多）
files = sorted(files, key=lambda p: -p.stat().st_size)[:3]
for f in files[:1]:
    with gzip.open(f, "rt", encoding="utf-8") as fh:
        obj = json.load(fh)
    print("file:", f.name, "top keys:", list(obj.keys())[:10] if isinstance(obj, dict) else type(obj))
    payload = obj.get("payload", obj) if isinstance(obj, dict) else obj
    print("payload keys:", list(payload.keys())[:12] if isinstance(payload, dict) else type(payload))
    v = payload.get("value") if isinstance(payload, dict) else None
    print("value keys:", list(v.keys()) if isinstance(v, dict) else type(v))
    days = (v or {}).get("matchInfoList") or []
    print("days:", len(days))
    row = days[0]["subMatchList"][0] if days and days[0].get("subMatchList") else None
    if row:
        print("row keys:", list(row.keys()))
        print(json.dumps(row, ensure_ascii=False)[:2500])
