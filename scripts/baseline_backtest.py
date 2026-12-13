# -*- coding: utf-8 -*-
"""R960 预注册回测：用「过去」建的币种基线，能否预测「未来」的真实浏览。

预注册判据（跑之前写死）：
  · 主判据：测试段（12-08 起）Spearman(基线分数, 该币测试段浏览中位) —— 越高越好；
  · 覆盖守卫：变体必须覆盖测试段 >=70% 的帖（否则样本被切成小集合，分数不可比）；
  · 决策：只有某变体主判据 >= 现行基线 + 0.05 且覆盖达标，才申请换版；
  · 对照：`--ref` 指定的参照表（默认线上当前表）；决策当次用的是换版前的
    12-03 快照（已换下，复现需自行喂旧件）。

只读：用 content_stats.jsonl × metrics.jsonl（都按仓库根定位，可在任意 cwd 跑）。
用法：python scripts/baseline_backtest.py [--metrics 路径]
"""
import json
import os
import statistics as st
import sys
from collections import defaultdict
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CS = os.path.join(ROOT, "content_stats.jsonl")
MET = os.path.join(ROOT, "metrics.jsonl")
if "--metrics" in sys.argv:
    MET = sys.argv[sys.argv.index("--metrics") + 1]
# --ref 指向要评估的参照表（默认=线上当前表）；换版前的旧快照用来复现当次决策
REF = os.path.join(ROOT, "token_engagement.json")
if "--ref" in sys.argv:
    REF = sys.argv[sys.argv.index("--ref") + 1]
TRAIN_END = "2026-12-04"
TEST_START = "2026-12-08"
MIN_TEST_N = 3
K = 4


def spearman(x, y):
    def rank(v):
        s = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(s):
            j = i
            while j + 1 < len(s) and v[s[j + 1]] == v[s[i]]:
                j += 1
            avg = (i + j) / 2.0 + 1
            for k in range(i, j + 1):
                r[s[k]] = avg
            i = j + 1
        return r
    rx, ry = rank(x), rank(y)
    mx, my = st.mean(rx), st.mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return num / den if den else 0.0


def load():
    cs = {}
    for line in open(CS, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        d = json.loads(line)
        v = d.get("views")
        if isinstance(v, int) and v >= 0 and d.get("content_id"):
            cs[str(d["content_id"])] = v
    rows = []
    for line in open(MET, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        d = json.loads(line)
        if d.get("outcome") != "binance_published" or not d.get("ts"):
            continue
        cid = str(d.get("content_id") or "")
        toks = d.get("tokens") or []
        if cid in cs and toks:
            rows.append((d["ts"], str(toks[0]).upper().replace("$", ""), cs[cid]))
    return rows


def main():
    rows = load()
    train = [r for r in rows if r[0][:10] <= TRAIN_END]
    test = [r for r in rows if r[0][:10] >= TEST_START]
    print("训练帖 %d / 测试帖 %d" % (len(train), len(test)))
    tr = defaultdict(list)
    for _, t, v in train:
        tr[t].append(v)
    te = defaultdict(list)
    for _, t, v in test:
        te[t].append(v)
    te_med = {t: st.median(v) for t, v in te.items() if len(v) >= MIN_TEST_N}
    print("测试段可比币（n>=%d）%d 个" % (MIN_TEST_N, len(te_med)))
    if len(te_med) < 5:
        print("样本过少，结论不可用")
        return

    cur = json.load(open(REF, encoding="utf-8"))["tokens"]
    A = {t: r["median_views"] for t, r in cur.items()
         if (r.get("n") or 0) >= 4 and isinstance(r.get("median_views"), (int, float))}
    gm = st.median([v for vs in tr.values() for v in vs]) or 1.0
    B = {t: st.median(v) for t, v in tr.items() if len(v) >= 4}
    C = {t: (sum(v) + K * gm) / (len(v) + K) for t, v in tr.items() if len(v) >= 4}
    D = {t: st.median(v) for t, v in tr.items() if len(v) >= 8}

    for name, sc in (("A 参照表(默认当前表)", A), ("B 训练段裸中位 min4", B),
                     ("C 训练段收缩 k=4", C), ("D 训练段裸中位 min8", D)):
        ks = sorted(set(sc) & set(te_med))
        if len(ks) < 5:
            print("%-22s 可比币 %d（不足）" % (name, len(ks)))
            continue
        rho = spearman([sc[k] for k in ks], [te_med[k] for k in ks])
        cover = sum(1 for _, t, _ in test if t in sc) / len(test)
        print("%-22s 可比币 %2d  Spearman %+.3f  测试段覆盖 %.1f%%  %s"
              % (name, len(ks), rho, cover * 100,
                 "覆盖不足" if cover < 0.70 else ""))


if __name__ == "__main__":
    main()
