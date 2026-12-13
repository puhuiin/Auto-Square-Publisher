#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R935：R934-v1 的两段式 shadow v2（零膨胀/正 views 分开估计，不接生产）。

R934-v1 用 layer median(views) 做参考，零浏览层的中位数为 0 ⇒ 317/406 篇无稳定参考。
v2 分别估计 layer 的 positive_rate 与 positive_median，再把币种的"是否有浏览"和
"有浏览时的量级"合成 aligned_score。仍只写独立 shadow，main.py 不读取。
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import math
import os
import statistics as st
import sys
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import build_token_engagement_aligned as base  # noqa: E402  ← 联表/排名/护栏单一实现

DEFAULT_PREREG = os.path.join(HERE, "token_engagement_aligned_v2_prereg.json")
DEFAULT_STATS = os.path.join(os.path.dirname(HERE), "content_stats.jsonl")
DEFAULT_METRICS = os.path.join(os.path.dirname(HERE), "metrics.jsonl")
DEFAULT_OUT = os.path.join(os.path.dirname(HERE), "token_engagement_aligned_v2.json")


def _group_stats(records: List[Dict[str, Any]], min_n: int, min_positive_n: int,
                 max_share: float):
    n = len(records)
    pos = [float(r["views"]) for r in records if r["views"] > 0]
    positive_n = len(pos)
    rate = positive_n / float(n) if n else 0.0
    pos_median = float(st.median(pos)) if pos else None
    counts = collections.Counter(r["token"] for r in records)
    share = max(counts.values()) / float(n) if n else 1.0
    stable = bool(n >= min_n and positive_n >= min_positive_n and rate > 0
                  and pos_median and share <= max_share)
    reason = ""
    if not stable:
        if n < min_n:
            reason = "sparse"
        elif positive_n < min_positive_n:
            reason = "too_few_positive"
        elif not pos_median:
            reason = "zero_positive_median"
        else:
            reason = "token_dominated"
    return {"n": n, "positive_n": positive_n, "positive_rate": rate,
            "positive_median": pos_median, "max_token_share": share,
            "stable": stable, "reason": reason}


def _pick_reference(record, layer_stats, bucket_stats, global_stats, prereg):
    layer = layer_stats.get((record["bucket"], record["lang"]))
    if layer and layer["stable"]:
        return layer, "layer", ""
    bucket = bucket_stats.get(record["bucket"])
    if bucket and bucket["stable"]:
        return bucket, "bucket", (layer or {}).get("reason", "")
    glob = global_stats.get("__all__")
    if glob and glob["stable"]:
        return glob, "global", (layer or {}).get("reason", "")
    return None, "unavailable", (layer or {}).get("reason", "")


def build_shadow_v2(records: List[Dict[str, Any]], prereg: Dict[str, Any],
                    generated_at: Optional[str] = None,
                    input_meta: Optional[Dict[str, Any]] = None,
                    prereg_sha256: Optional[str] = None):
    layer_groups = collections.defaultdict(list)
    bucket_groups = collections.defaultdict(list)
    for r in records:
        layer_groups[(r["bucket"], r["lang"])].append(r)
        bucket_groups[r["bucket"]].append(r)
    layer_stats = {k: _group_stats(v, int(prereg["min_layer_n"]),
                                   int(prereg["min_positive_n"]),
                                   float(prereg["max_token_share"]))
                   for k, v in layer_groups.items()}
    bucket_stats = {k: _group_stats(v, int(prereg["min_bucket_n"]),
                                    int(prereg["min_positive_n"]),
                                    float(prereg["max_token_share"]))
                    for k, v in bucket_groups.items()}
    global_stats = {"__all__": _group_stats(records, int(prereg["min_bucket_n"]),
                                            int(prereg["min_positive_n"]),
                                            float(prereg["max_token_share"]))}

    by_token = collections.defaultdict(list)
    level_counts = collections.Counter()
    for r in records:
        ref, level, reason = _pick_reference(r, layer_stats, bucket_stats, global_stats, prereg)
        if ref:
            rate_ratio = (1.0 if r["views"] > 0 else 0.0) / ref["positive_rate"]
            median_ratio = (float(r["views"]) / ref["positive_median"]) if r["views"] > 0 else None
        else:
            rate_ratio, median_ratio = 1.0, None
        rr = dict(r)
        rr.update({"reference_level": level, "fallback_reason": reason,
                   "rate_ratio": rate_ratio, "median_ratio": median_ratio})
        by_token[r["token"]].append(rr)
        level_counts[level] += 1

    prior = float(prereg["prior_strength"])
    tokens = {}
    for token, rs in by_token.items():
        n = len(rs)
        positive_n = sum(r["views"] > 0 for r in rs)
        rate_ratio = sum(r["rate_ratio"] for r in rs) / float(n)
        median_ratio = base._median(r["median_ratio"] for r in rs if r["median_ratio"] is not None)
        if median_ratio is None:
            median_ratio = 0.0
        combined = math.sqrt(max(0.0, rate_ratio) * max(0.0, median_ratio))
        aligned = (n * combined + prior) / (n + prior)
        reliable = sum(r["reference_level"] != "unavailable" for r in rs)
        tokens[token] = {
            "n": n,
            "positive_n": positive_n,
            "positive_rate": positive_n / float(n),
            "old_median_views": base._median(r["views"] for r in rs),
            "rate_ratio": rate_ratio,
            "median_ratio": median_ratio,
            "aligned_score": aligned,
            "effective_n": reliable,
            "coverage": reliable / float(n) if n else 0.0,
            "reference_levels": dict(collections.Counter(r["reference_level"] for r in rs)),
            "fallback_reasons": dict(collections.Counter(r["fallback_reason"] for r in rs
                                                          if r["fallback_reason"])),
        }

    strong = [t for t, v in tokens.items() if v["n"] >= int(prereg["min_token_n"])]
    old_scores = {t: float(tokens[t]["old_median_views"] or 0) for t in strong}
    new_scores = {t: float(tokens[t]["aligned_score"]) for t in strong}
    old_fleet = base._median(old_scores.values())
    new_fleet = base._median(new_scores.values())
    if old_fleet is not None:
        for t in strong:
            tokens[t]["old_tier"] = base._tier(old_scores[t], old_fleet, prereg)
    if new_fleet is not None:
        for t in strong:
            tokens[t]["aligned_tier"] = base._tier(new_scores[t], new_fleet, prereg)
    old_ranks, new_ranks = base._average_ranks(old_scores), base._average_ranks(new_scores)
    for t in strong:
        tokens[t]["old_rank"], tokens[t]["aligned_rank"] = old_ranks[t], new_ranks[t]

    common = sorted(set(old_scores) & set(new_scores))
    spearman = base._spearman(old_scores, new_scores)
    tier_agree = (sum(tokens[t]["old_tier"] == tokens[t]["aligned_tier"] for t in common)
                  / float(len(common))) if common else None
    changed = (sum(tokens[t]["old_tier"] != tokens[t]["aligned_tier"] for t in common)
               / float(len(common))) if common else None
    top_k = min(10, len(common))
    old_top = set(sorted(common, key=lambda t: (-old_scores[t], t))[:top_k])
    new_top = set(sorted(common, key=lambda t: (-new_scores[t], t))[:top_k])
    top_overlap = len(old_top & new_top) / float(top_k) if top_k else None
    coverage = (sum(tokens[t]["coverage"] for t in common) / float(len(common))) if common else None
    g = prereg["guards"]
    guards = {
        "min_strong_tokens": len(common) >= int(prereg["min_strong_tokens"]),
        "spearman": spearman is not None and spearman >= float(g["spearman_min"]),
        "tier_agreement": tier_agree is not None and tier_agree >= float(g["tier_agreement_min"]),
        "top10_overlap": top_overlap is not None and top_overlap >= float(g["top10_overlap_min"]),
        "changed_tier": changed is not None and changed <= float(g["changed_tier_max"]),
        "coverage": coverage is not None and coverage >= float(g["coverage_min"]),
    }
    dates = sorted(str(r["published_at"])[:10] for r in records)
    out = {
        "algorithm": prereg["algorithm"],
        "generated_at": generated_at or dt.datetime.now(dt.timezone.utc).isoformat(),
        "mode": "shadow_only",
        "production_consumed": False,
        "prereg_sha256": prereg_sha256,
        "prereg": prereg,
        "inputs": input_meta or {},
        "sample": {
            "records": len(records), "tokens": len(tokens), "strong_tokens": len(strong),
            "published_date_min": dates[0] if dates else None,
            "published_date_max": dates[-1] if dates else None,
            "formal_confirmation_eligible": bool(dates) and dates[0] >= prereg["confirmation_from_date"],
            "reference_levels": dict(level_counts),
            "layer_counts": {"%s|%s" % (k[0], k[1]): v["n"]
                             for k, v in sorted(layer_stats.items())},
        },
        "fleet": {"old_median_views": old_fleet, "aligned_median_score": new_fleet,
                  "high_mult": prereg["high_mult"], "low_mult": prereg["low_mult"]},
        "guards": {"values": {"spearman": spearman, "tier_agreement": tier_agree,
                              "top_k": top_k, "top10_overlap": top_overlap,
                              "changed_tier_ratio": changed, "coverage": coverage},
                   "checks": guards, "pass": all(guards.values())},
        "tokens": dict(sorted(tokens.items(), key=lambda kv: (-kv[1]["aligned_score"], kv[0]))),
    }
    return out


def _fmt(v):
    return "-" if v is None else ("%.3f" % v)


def render_summary(out: Dict[str, Any]) -> str:
    s, g = out["sample"], out["guards"]
    v = g["values"]
    return "\n".join([
        "R935 两段式时段对齐 shadow v2（production_consumed=false）",
        "样本 %d 篇 / %d 币 / 强样本 %d 币；发布日 %s ~ %s"
        % (s["records"], s["tokens"], s["strong_tokens"],
           s["published_date_min"], s["published_date_max"]),
        "正式确认资格: %s（确认起点 %s）"
        % ("是" if s["formal_confirmation_eligible"] else "否", out["prereg"]["confirmation_from_date"]),
        "护栏: Spearman=%s 档位一致=%s Top%d=%s 变档=%s 覆盖=%s"
        % (_fmt(v["spearman"]), _fmt(v["tier_agreement"]), v["top_k"],
           _fmt(v["top10_overlap"]), _fmt(v["changed_tier_ratio"]), _fmt(v["coverage"])),
        "Guard 判定: %s" % ("PASS（仍只 shadow，不自动切换）" if g["pass"] else "FAIL（保持旧基线）"),
    ])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="R935 两段式时段对齐 shadow v2")
    ap.add_argument("--stats", default=DEFAULT_STATS)
    ap.add_argument("--metrics", default=DEFAULT_METRICS)
    ap.add_argument("--prereg", default=DEFAULT_PREREG)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    with open(args.prereg, encoding="utf-8") as f:
        prereg = json.load(f)
    records, diag = base.load_records(args.stats, args.metrics, prereg)
    out = build_shadow_v2(records, prereg, input_meta=diag,
                          prereg_sha256=base._sha256(args.prereg))
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(render_summary(out))
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print("已写 %s（main.py 不读取）" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
