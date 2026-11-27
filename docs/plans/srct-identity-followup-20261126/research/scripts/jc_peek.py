"""只读：看几个已知样本的 JC latest 载荷完整结构（列表截断）。"""

import json
import sys

WANT = sys.argv[1:] or ["1026099", "83544"]


def shrink(obj, depth=0):
    """列表只留首尾各 2 个，长字符串截断。"""
    if isinstance(obj, dict):
        return {k: shrink(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, list):
        if len(obj) > 4:
            return [shrink(x, depth + 1) for x in obj[:2]] + [f"...({len(obj) - 4} more)..."] + [shrink(x, depth + 1) for x in obj[-2:]]
        return [shrink(x, depth + 1) for x in obj]
    if isinstance(obj, str) and len(obj) > 200:
        return obj[:200] + f"...({len(obj)} chars)"
    return obj


for line in open("/tmp/goalx-ticket01/out/jc_latest.jsonl", encoding="utf-8"):
    row = json.loads(line)
    if row.get("sid") in WANT:
        print(json.dumps(shrink(row), ensure_ascii=False, indent=1))
        print("=" * 80)
