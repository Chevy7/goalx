"""只读：扫一遍 JC SP 历史 bronze，存每个官方 ID 的 latest 行（原始 JSON），落 /tmp。

之后所有分析只读这个副本，不再碰生产 bronze。
"""

import gzip
import json
import sys
import time
from pathlib import Path

SRC = Path("/Users/chevy/goalx-data/bronze/jc/sp_history.ndjson.gz")
DST = Path("/tmp/goalx-ticket01/out/jc_latest.jsonl")

t0 = time.time()
latest: dict[str, str] = {}
n = 0
bad = 0
versions: dict[str, int] = {}
providers: dict[str, int] = {}
with gzip.open(SRC, mode="rt", encoding="utf-8") as fh:
    for line in fh:
        if not line.strip():
            continue
        n += 1
        try:
            row = json.loads(line)
        except Exception:  # noqa: BLE001
            bad += 1
            continue
        if not isinstance(row, dict):
            bad += 1
            continue
        sid = row.get("sid")
        if not isinstance(sid, str) or not sid:
            bad += 1
            continue
        versions[str(row.get("parser_version"))] = versions.get(str(row.get("parser_version")), 0) + 1
        providers[str(row.get("provider"))] = providers.get(str(row.get("provider")), 0) + 1
        latest[sid] = line.rstrip("\n")  # 后行胜出（与 _load_jc_rows 同规则）
print(json.dumps({"lines": n, "bad": bad, "distinct_sids": len(latest), "seconds": round(time.time() - t0, 1),
                  "parser_versions": versions, "providers": providers}, ensure_ascii=False))
with DST.open("w", encoding="utf-8") as out:
    for sid in sorted(latest):
        out.write(latest[sid] + "\n")
print("wrote", DST, DST.stat().st_size)
