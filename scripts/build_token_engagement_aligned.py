#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R934：币种浏览基线的「时段对齐」shadow 构建器（只读生产，不自动切换）。

为什么不能直接重建 token_engagement.json：
  · 每币样本的发布时段不同，原始中位浏览同时包含"币种效应"和"时段效应"；
  · 现有文件同时驱动排序加权与单币限流，直接换 median_views 会改变发币偏好；
  · R820 已证伪逐帖按曝光归一（约 50% 币种档位翻转）。

本脚本按预注册的 UTC 小时桶×语种计算参考中位数，把每帖 views 转成层内比值，
再以先验强度向 1 收缩得到币种对齐分数。输出独立 shadow JSON，main.py 不读取。
正式确认只用 confirmation_from_date 之后的新导出；历史数据仅用于算法 sanity check。
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import math
import os
import statistics as st
import sys
from typing import Any, Dict, Iterable, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import profit_report as pr  # noqa: E402  ← 联表/时间解析单一实现

DEFAULT_PREREG = os.path.join(HERE, "token_engagement_aligned_prereg.json")
DEFAULT_STATS = os.path.join(os.path.dirname(HERE), "content_stats.jsonl")
DEFAULT_METRICS = os.path.join(os.path.dirname(HERE), "metrics.jsonl")
DEFAULT_OUT = os.path.join(os.path.dirname(HERE), "token_engagement_aligned.json")


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _median(values: Iterable[float]) -> Optional[float]:
    vals = list(values)
    return float(st.median(vals)) if vals else None


def _bucket_of(hour: int, buckets) -> str:
    h = int(hour) % 24
    for name, lo, hi in buckets:
        if lo <= h < hi:
            return name
    raise ValueError("小时桶未覆盖 hour=%s" % h)


def _load_stats_dedup(path: str):
    """content_id 去重：views 取历史最大、ts 取最新（与生产导入器同语义）。"""
    by_cid: Dict[str, Dict[str, Any]] = {}
    excluded = collections.Counter()
    duplicates = 0
    total = 0
    for row in pr.load_jsonl(path):
        total += 1
        cid = str(row.get("content_id") or "")
        views = row.get("views")
        if not cid:
            excluded["no_content_id"] += 1
            continue
        if not isinstance(views, int) or views < 0:
            excluded["invalid_views"] += 1
            continue
        ts = str(row.get("ts") or "")
        old = by_cid.get(cid)
        if old is None:
            by_cid[cid] = {"content_id": cid, "views": views, "ts": ts}
            continue
        duplicates += 1
        old["views"] = max(int(old.get("views") or 0), views)
        if ts > str(old.get("ts") or ""):
            old["ts"] = ts
    return by_cid, {"rows": total, "unique_content_id": len(by_cid),
                    "duplicates": duplicates, "excluded": dict(excluded)}


def load_records(stats_path: str, metrics_path: str, prereg: Dict[str, Any]):
    stats, stats_diag = _load_stats_dedup(stats_path)
    metrics = pr.load_jsonl(metrics_path)
    published = pr.index_published(metrics)
    lo, hi = map(float, prereg["age_hours"])
    langs = set(prereg["languages"])
    buckets = prereg["buckets"]
    records = []
    excluded = collections.Counter()
    for cid, s in stats.items():
        meta = published.get(cid)
        if not meta:
            excluded["unmatched_published"] += 1
            continue
        obs = pr._parse_iso_utc(s.get("ts"))
        pub = pr._parse_iso_utc(meta.get("ts"))
        if obs is None or pub is None:
            excluded["bad_timestamp"] += 1
            continue
        age_h = (obs - pub).total_seconds() / 3600.0
        if age_h < lo or age_h > hi:
            excluded["age_outside"] += 1
            continue
        lang = meta.get("lang")
        if lang not in langs:
            excluded["unknown_language"] += 1
            continue
        toks = meta.get("tokens") or []
        if not toks:
            excluded["no_token"] += 1
            continue
        token = str(toks[0]).upper().replace("$", "").strip()
        if not token:
            excluded["no_token"] += 1
            continue
        records.append({
            "content_id": cid,
            "token": token,
            "lang": lang,
            "bucket": _bucket_of(pub.hour, buckets),
            "views": int(s.get("views") or 0),
            "published_at": pub.isoformat(),
            "observed_at": obs.isoformat(),
            "age_hours": age_h,
        })
    diag = {
        "stats": stats_diag,
        "metrics_rows": len(metrics),
        "published_index": len(published),
        "eligible_records": len(records),
        "excluded": dict(excluded),
        "input_sha256": {"stats": _sha256(stats_path), "metrics": _sha256(metrics_path)},
    }
    return records, diag


def _group_stats(records: List[Dict[str, Any]], min_n: int, max_share: float):
    n = len(records)
    med = _median(r["views"] for r in records)
    counts = collections.Counter(r["token"] for r in records)
    share = max(counts.values()) / float(n) if n else 1.0
    stable = bool(n >= min_n and med is not None and med > 0 and share <= max_share)
    reason = ""
    if not stable:
        if n < min_n:
            reason = "sparse"
        elif med is None or med <= 0:
            reason = "zero_median"
        else:
            reason = "token_dominated"
    return {"n": n, "median": med, "max_token_share": share,
            "stable": stable, "reason": reason}


def _pick_reference(record, layer_stats, bucket_stats, global_stats, prereg):
    layer = layer_stats.get((record["bucket"], record["lang"]))
    if layer and layer["stable"]:
        return float(layer["median"]), "layer", ""
    bucket = bucket_stats.get(record["bucket"])
    if bucket and bucket["stable"]:
        return float(bucket["median"]), "bucket", (layer or {}).get("reason", "")
    glob = global_stats.get("__all__")
    if glob and glob["stable"]:
        return float(glob["median"]), "global", (layer or {}).get("reason", "")
    return 0.0, "unavailable", (layer or {}).get("reason", "")


def _average_ranks(values: Dict[str, float]) -> Dict[str, float]:
    # 高分=第 1；并列取平均名次。
    ordered = sorted(values.items(), key=lambda kv: -kv[1])
    ranks: Dict[str, float] = {}
    i = 0
    while i < len(ordered):
        j = i + 1
        while j < len(ordered) and ordered[j][1] == ordered[i][1]:
            j += 1
        rank = (i + 1 + j) / 2.0
        for k in range(i, j):
            ranks[ordered[k][0]] = rank
        i = j
    return ranks


def _pearson(xs: List[float], ys: List[float]) -> Optional[float]:
    if len(xs) < 2:
        return None
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sx = sum((x - mx) ** 2 for x in xs)
    sy = sum((y - my) ** 2 for y in ys)
    if sx <= 0 or sy <= 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(sx * sy)


def _spearman(old: Dict[str, float], new: Dict[str, float]) -> Optional[float]:
    keys = sorted(set(old) & set(new))
    if len(keys) < 2:
        return None
    ro, rn = _average_ranks({k: old[k] for k in keys}), _average_ranks({k: new[k] for k in keys})
    return _pearson([ro[k] for k in keys], [rn[k] for k in keys])


def _tier(score: float, fleet_median: float, prereg) -> str:
    if score >= fleet_median * float(prereg["high_mult"]):
        return "high"
    if score <= fleet_median * float(prereg["low_mult"]):
        return "low"
    return "mid"


def build_shadow(records: List[Dict[str, Any]], prereg: Dict[str, Any],
                 generated_at: Optional[str] = None, input_meta: Optional[Dict[str, Any]] = None,
                 prereg_sha256: Optional[str] = None):
    layer_groups = collections.defaultdict(list)
    bucket_groups = collections.defaultdict(list)
    for r in records:
        layer_groups[(r["bucket"], r["lang"])].append(r)
        bucket_groups[r["bucket"]].append(r)
    layer_stats = {k: _group_stats(v, int(prereg["min_layer_n"]),
                                   float(prereg["max_token_share"]))
                   for k, v in layer_groups.items()}
    bucket_stats = {k: _group_stats(v, int(prereg["min_bucket_n"]),
                                    float(prereg["max_token_share"]))
                    for k, v in bucket_groups.items()}
    global_stats = {"__all__": _group_stats(records, int(prereg["min_bucket_n"]),
                                            float(prereg["max_token_share"]))}

    by_token = collections.defaultdict(list)
    fallback_counts = collections.Counter()
    for r in records:
        ref, level, reason = _pick_reference(r, layer_stats, bucket_stats, global_stats, prereg)
        ratio = (float(r["views"]) / ref) if ref > 0 else 1.0
        rr = dict(r)
        rr.update({"reference_median": ref, "reference_level": level,
                   "fallback_reason": reason, "ratio": ratio})
        by_token[r["token"]].append(rr)
        fallback_counts[level] += 1

    prior = float(prereg["prior_strength"])
    tokens = {}
    for token, rs in by_token.items():
        n = len(rs)
        med_ratio = _median(r["ratio"] for r in rs) or 1.0
        aligned = (n * med_ratio + prior) / (n + prior)
        reliable = sum(r["reference_level"] != "unavailable" for r in rs)
        tokens[token] = {
            "n": n,
            "old_median_views": _median(r["views"] for r in rs),
            "median_ratio": med_ratio,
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
    old_fleet = _median(old_scores.values())
    new_fleet = _median(new_scores.values())
    if old_fleet is not None:
        for t in strong:
            tokens[t]["old_tier"] = _tier(old_scores[t], old_fleet, prereg)
    if new_fleet is not None:
        for t in strong:
            tokens[t]["aligned_tier"] = _tier(new_scores[t], new_fleet, prereg)

    old_ranks = _average_ranks(old_scores)
    new_ranks = _average_ranks(new_scores)
    for t in strong:
        tokens[t]["old_rank"] = old_ranks[t]
        tokens[t]["aligned_rank"] = new_ranks[t]

    common = sorted(set(old_scores) & set(new_scores))
    spearman = _spearman(old_scores, new_scores)
    tier_agree = (sum(tokens[t]["old_tier"] == tokens[t]["aligned_tier"] for t in common)
                  / float(len(common))) if common else None
    changed = (sum(tokens[t]["old_tier"] != tokens[t]["aligned_tier"] for t in common)
               / float(len(common))) if common else None
    top_k = min(10, len(common))
    old_top = set(sorted(common, key=lambda t: (-old_scores[t], t))[:top_k])
    new_top = set(sorted(common, key=lambda t: (-new_scores[t], t))[:top_k])
    top_overlap = len(old_top & new_top) / float(top_k) if top_k else None
    guards_cfg = prereg["guards"]
    guards = {
        "min_strong_tokens": len(common) >= int(prereg["min_strong_tokens"]),
        "spearman": spearman is not None and spearman >= float(guards_cfg["spearman_min"]),
        "tier_agreement": tier_agree is not None and tier_agree >= float(guards_cfg["tier_agreement_min"]),
        "top10_overlap": top_overlap is not None and top_overlap >= float(guards_cfg["top10_overlap_min"]),
        "changed_tier": changed is not None and changed <= float(guards_cfg["changed_tier_max"]),
    }
    dates = sorted(str(r["published_at"])[:10] for r in records)
    confirmation_from = str(prereg["confirmation_from_date"])
    formal_eligible = bool(dates) and dates[0] >= confirmation_from
    out = {
        "algorithm": prereg["algorithm"],
        "generated_at": generated_at or dt.datetime.now(dt.timezone.utc).isoformat(),
        "mode": "shadow_only",
        "production_consumed": False,
        "prereg_sha256": prereg_sha256,
        "prereg": prereg,
        "inputs": input_meta or {},
        "sample": {
            "records": len(records),
            "tokens": len(tokens),
            "strong_tokens": len(strong),
            "published_date_min": dates[0] if dates else None,
            "published_date_max": dates[-1] if dates else None,
            "formal_confirmation_eligible": formal_eligible,
            "reference_levels": dict(fallback_counts),
            "layer_counts": {"%s|%s" % (k[0], k[1]): v["n"]
                             for k, v in sorted(layer_stats.items())},
        },
        "fleet": {"old_median_views": old_fleet, "aligned_median_score": new_fleet,
                  "high_mult": prereg["high_mult"], "low_mult": prereg["low_mult"]},
        "guards": {"values": {"spearman": spearman, "tier_agreement": tier_agree,
                              "top_k": top_k, "top10_overlap": top_overlap,
                              "changed_tier_ratio": changed},
                   "checks": guards, "pass": all(guards.values())},
        "tokens": dict(sorted(tokens.items(), key=lambda kv: (-kv[1]["aligned_score"], kv[0]))),
    }
    return out


def render_summary(out: Dict[str, Any]) -> str:
    s, g = out["sample"], out["guards"]
    v = g["values"]
    lines = [
        "R934 时段对齐 shadow（production_consumed=false）",
        "样本 %d 篇 / %d 币 / 强样本 %d 币；发布日 %s ~ %s"
        % (s["records"], s["tokens"], s["strong_tokens"],
           s["published_date_min"], s["published_date_max"]),
        "正式确认资格: %s（确认起点 %s）"
        % ("是" if s["formal_confirmation_eligible"] else "否", out["prereg"]["confirmation_from_date"]),
        "护栏: Spearman=%s 档位一致=%s Top%d=%s 变档=%s"
        % (_fmt(v["spearman"]), _fmt(v["tier_agreement"]), v["top_k"],
           _fmt(v["top10_overlap"]), _fmt(v["changed_tier_ratio"])),
        "Guard 判定: %s" % ("PASS（仍只 shadow，不自动切换）" if g["pass"] else "FAIL（保持旧基线）"),
    ]
    return "\n".join(lines)


def _fmt(v):
    return "-" if v is None else ("%.3f" % v)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="R934 时段对齐币种浏览基线 shadow 构建器")
    ap.add_argument("--stats", default=DEFAULT_STATS)
    ap.add_argument("--metrics", default=DEFAULT_METRICS)
    ap.add_argument("--prereg", default=DEFAULT_PREREG)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--json", action="store_true", help="只打印 JSON，不写文件")
    args = ap.parse_args(argv)
    with open(args.prereg, encoding="utf-8") as f:
        prereg = json.load(f)
    records, diag = load_records(args.stats, args.metrics, prereg)
    out = build_shadow(records, prereg, input_meta=diag, prereg_sha256=_sha256(args.prereg))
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
