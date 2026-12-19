#!/usr/bin/env python3
"""R967：晨间目标窗的浏览产出审计（只读）。

用途：把"把配额集中到 BJ 08:00–09:00"这个动作的依据**固化成可复现脚本**，
而不是留在聊天记录里（R909 纪律：数字必须带口径 + n + 统计量，且能被重跑）。

口径说明（重要，勿混用）：
  · 数据源：``content_stats.jsonl``（浏览量累积量，**不是速率**）×
    ``metrics.jsonl`` 的发布行（按 ``content_id`` 联表）。
  · 时区：**北京时间**（BJ）小时 = UTC 小时 + 8。
  · 每个 ``content_id`` 只取**最新快照**的浏览量（累积量取 max，同 id 多快照取最大）。
  · ★ **曝光偏倚控制**：浏览量是累积量，同一份快照里"5 天前的帖"天然比"1 天前的帖"
    浏览多 ⇒ 直接按绝对值比较是在比"活了多久"，不是"写得好不好"。
    本脚本因此额外输出**按曝光天数分层**的表（``--exposure-control``）。

用法：
    python scripts/morning_window_audit.py --stats content_stats.jsonl --metrics metrics.jsonl
    python scripts/morning_window_audit.py --as-of 2026-12-19T00:00:00Z   # 只用该时刻前的快照
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

BJ = timezone(timedelta(hours=8))
UTC = timezone.utc

# 目标窗（北京小时）：08:00–08:59 是实测峰值；09 时是塌陷区。
PEAK_HOURS = (8,)
NEXT_HOURS = (9,)


def _parse_iso(raw):
    if not raw:
        return None
    try:
        t = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return t.astimezone(UTC)


def load_stats(path, as_of=None):
    """content_id → {views, snap_ts}（同 id 取最大浏览 + 最新快照时刻）。"""
    out = {}
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            cid = str(r.get("content_id") or "")
            if not cid:
                continue
            ts = _parse_iso(r.get("ts"))
            if as_of is not None and ts is not None and ts > as_of:
                continue
            v = r.get("views")
            cur = out.get(cid)
            if cur is None:
                out[cid] = {"views": v if isinstance(v, int) else 0, "snap_ts": ts}
            else:
                if isinstance(v, int) and v > (cur["views"] or 0):
                    cur["views"] = v
                if ts is not None and (cur["snap_ts"] is None or ts > cur["snap_ts"]):
                    cur["snap_ts"] = ts
    return out


def load_posts(path):
    """发布行 → [{ts, cid, lang, impact}]（只取带 content_id 的发布行）。"""
    posts = []
    if not os.path.exists(path):
        return posts
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if not str(r.get("outcome", "")).startswith("binance_published"):
                continue
            cid = str(r.get("content_id") or "")
            ts = _parse_iso(r.get("ts"))
            if not cid or ts is None:
                continue
            posts.append({
                "ts": ts,
                "cid": cid,
                "lang": r.get("lang") or "?",
                "impact": r.get("base_impact_score") or r.get("impact_score") or 0,
                "article": bool(r.get("article")),
                "chars": r.get("content_chars"),
            })
    return posts


def _median(xs):
    s = sorted(xs)
    if not s:
        return None
    return s[len(s) // 2]


def sign_test_p(k, n):
    """单侧符号检验 P(X ≥ k | n, p=0.5)，纯整数组合可复现。"""
    if n == 0:
        return None
    from math import comb
    return sum(comb(n, i) for i in range(k, n + 1)) / (2 ** n)


def audit(stats, posts, exposure_control=False, as_of=None):
    joined = []
    for p in posts:
        s = stats.get(p["cid"])
        if not s or not isinstance(s.get("views"), int):
            continue
        joined.append((p, s["views"]))
    return joined


def main(argv=None):
    ap = argparse.ArgumentParser(description="R967 晨间目标窗浏览产出审计（只读）")
    ap.add_argument("--stats", default="content_stats.jsonl")
    ap.add_argument("--metrics", default="metrics.jsonl")
    ap.add_argument("--as-of", default=None,
                    help="只用该 UTC 时刻之前的快照（避免重跑洗白）")
    ap.add_argument("--exposure-control", action="store_true",
                    help="额外输出按曝光天数分层的表（控制累积量偏倚）")
    ap.add_argument("--json", action="store_true")
    ns = ap.parse_args(argv)
    as_of = _parse_iso(ns.as_of) if ns.as_of else None

    stats = load_stats(ns.stats, as_of=as_of)
    posts = load_posts(ns.metrics)
    joined = audit(stats, posts)

    by_hour = defaultdict(list)
    by_day = defaultdict(lambda: {"peak": [], "next": []})
    for p, v in joined:
        bj = p["ts"].astimezone(BJ)
        by_hour[bj.hour].append((v, p))
        d = bj.strftime("%Y-%m-%d")
        if bj.hour in PEAK_HOURS:
            by_day[d]["peak"].append((v, p))
        elif bj.hour in NEXT_HOURS:
            by_day[d]["next"].append((v, p))

    out = {"joined": len(joined), "hours": {}, "peak_vs_next": {}}
    for h in sorted(by_hour):
        vs = [v for v, _ in by_hour[h]]
        out["hours"][h] = {"n": len(vs), "median": _median(vs),
                           "mean": round(sum(vs) / len(vs), 2),
                           "sum": sum(vs)}

    wins = valid = 0
    for d in sorted(by_day):
        pk = [v for v, _ in by_day[d]["peak"]]
        nx = [v for v, _ in by_day[d]["next"]]
        if len(pk) < 3 or len(nx) < 3:
            continue
        valid += 1
        better = _median(pk) > _median(nx)
        wins += 1 if better else 0
        out["peak_vs_next"][d] = {
            "peak_n": len(pk), "peak_median": _median(pk),
            "next_n": len(nx), "next_median": _median(nx),
            "better": bool(better),
            "peak_impact_median": _median([p["impact"] for _, p in by_day[d]["peak"]]),
            "next_impact_median": _median([p["impact"] for _, p in by_day[d]["next"]]),
        }
    out["sign_test"] = {"wins": wins, "valid": valid, "p": sign_test_p(wins, valid)}

    if ns.exposure_control:
        expo = defaultdict(list)
        ref = as_of or datetime.now(UTC)
        for p, v in joined:
            days = int((ref - p["ts"]).total_seconds() // 86400)
            expo[(p["ts"].astimezone(BJ).hour, days)].append(v)
        out["exposure_control"] = {}
        for k in sorted(expo):
            vs = expo[k]
            if len(vs) < 3:
                continue
            out["exposure_control"][f"{k[0]:02d}h/{k[1]}d"] = {
                "n": len(vs), "median": _median(vs),
                "mean": round(sum(vs) / len(vs), 2)}

    if ns.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    print("【R967 晨间目标窗浏览产出审计】只读")
    print(f"  联表样本 n={out['joined']} 篇")
    print()
    print("  BJ 时 |   n | 中位 |   均值 |  总量")
    for h, v in out["hours"].items():
        flag = " <<< 峰值时段" if h in PEAK_HOURS else (" <- 塌陷区" if h in NEXT_HOURS else "")
        print(f"   {h:02d}  | {v['n']:3d} | {v['median']:4d} | {v['mean']:6.1f} | {v['sum']:5d}{flag}")
    if out["peak_vs_next"]:
        print()
        print("  日期 | 08时 n/中位/影响分 | 09时 n/中位/影响分 | 08更优")
        for d, v in out["peak_vs_next"].items():
            print(f"  {d} | {v['peak_n']:3d}/{v['peak_median']:4d}/{v['peak_impact_median']:>4} "
                  f"| {v['next_n']:3d}/{v['next_median']:4d}/{v['next_impact_median']:>4} "
                  f"| {'是' if v['better'] else '否'}")
        st = out["sign_test"]
        print(f"\n  08时优于09时: {st['wins']}/{st['valid']} 天   单侧符号检验 p={st['p']:.4f}")
    if "exposure_control" in out:
        print()
        print("  曝光天数控制（累积量偏倚）:")
        for k, v in out["exposure_control"].items():
            print(f"    {k}: n={v['n']:3d} 中位={v['median']:4d} 均值={v['mean']:6.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
