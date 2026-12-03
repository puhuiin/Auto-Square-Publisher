#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R917：窗口**注意力总量**读数（观测；不参与任何预注册判定）。

★★ 为什么需要（2026-12-03 实测，11-30~12-03 导出 + 11-29 快照对照）
S1（中文窗倾斜）把窗内篇数从 **4/天** 提到 **~9.5/天**，但预注册只比
「**篇均** vpd 窗内 vs 窗外」⇒ **看不见稀释**：
    11-27~28（旧快照）：窗内 8 篇 / 326 浏览 / 篇均 **40.8**
    12-01~02（新快照）：窗内 19 篇 / 415 浏览 / 篇均 **21.8**
  ⇒ 窗口**总量 +27%**，但**篇均 −47%**。
  · 只报「篇均比值」⇒ 会以为窗口效应没变（其实多发的帖几乎没人看）；
  · 只报「总量」⇒ 会以为翻倍就带来翻倍（其实每篇摊薄一半）。
  两个读数缺一不可，而此前工具里**一个都没有**（预注册只报篇均）。

★ 口径（写死）
  · views 取自 `content_stats.jsonl`（按 content_id 并集、取 max）；
  · **同一份导出内**的 views 共享同一快照时刻 ⇒ `as_of` 必须显式给出
    （缺省取 stats 文件 mtime）。**跨导出混比无效**——每次导入只刷新
    落在本次导出里的帖，其余行仍是旧快照读数 ⇒ 所以 `as_of` 要显式传，
    别拿"现在"去减（否则篇均系统性偏低）。
  · 年龄 = `as_of` − 发布；只收 **[24,72]h**（与 R883 预注册同口径）。
  · 「篇均」= 总浏览 / 篇数；同时报中位与最大（浏览量重尾，均值会被单个爆款拉走）。
  · 只收**本流水线**帖：必须能在 metrics 的 `binance_published` 行里按
    content_id 找到。创作者中心导出里约 9% 是人工/别的工具发的，混进来会伪造爆款。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import statistics as st
import sys

WINDOW = (0, 2)          # UTC 00–02（北京 08–10），与 R883 预注册同一窗口
EXPOSURE = (24.0, 72.0)  # 小时；与 R883 同口径
SLOT_MIN = 20            # 与 cron 同源的一轮


def load_stats(path: str) -> dict:
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            cid = str(d.get("content_id") or "")
            v = d.get("views")
            if cid and isinstance(v, int):
                out[cid] = v
    return out


def load_pub(path: str) -> dict:
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            if str(d.get("outcome", "")).startswith("binance_published") and d.get("content_id"):
                out[str(d["content_id"])] = d
    return out


def _ts(s) -> dt.datetime:
    return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def collect(stats: dict, pub: dict, as_of: dt.datetime) -> list:
    """返回 [{ts, views, age_h, vpd}]，只含本流水线 + 曝光窗内。"""
    out = []
    for cid, views in stats.items():
        p = pub.get(cid)
        if not p:
            continue                      # 非本流水线（导出里约 9%）
        try:
            ts = _ts(p.get("ts"))
        except Exception:
            continue
        if ts.tzinfo is None:
            continue
        age_h = (as_of - ts).total_seconds() / 3600.0
        if not (EXPOSURE[0] <= age_h <= EXPOSURE[1]):
            continue
        out.append({"ts": ts, "views": views, "age_h": age_h,
                    "vpd": views / (age_h / 24.0), "lang": p.get("lang")})
    return out


def _agg(items: list) -> str:
    if not items:
        return "n=0"
    v = [x["views"] for x in items]
    return "n=%-3d 总 %5d 篇均 %6.1f 中位 %5.0f max %4d" % (
        len(v), sum(v), st.fmean(v), st.median(v), max(v))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="窗口注意力总量读数（R917，只读）")
    ap.add_argument("--stats", default="content_stats.jsonl")
    ap.add_argument("--metrics", required=True)
    ap.add_argument("--as-of", default="",
                    help="导出快照时刻（ISO）；缺省取 stats 文件 mtime")
    args = ap.parse_args(argv)

    if not os.path.exists(args.stats):
        raise SystemExit("找不到 stats: %s" % args.stats)
    if args.as_of:
        as_of = _ts(args.as_of)
        src = "--as-of"
    else:
        mtime = os.path.getmtime(args.stats)
        as_of = dt.datetime.fromtimestamp(mtime, tz=dt.timezone.utc)
        src = "stats 文件 mtime（**假设**：导出后立刻导入）"
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=dt.timezone.utc)

    stats = load_stats(args.stats)
    pub = load_pub(args.metrics)
    rows = collect(stats, pub, as_of)

    print("【窗口注意力总量】只读；窗 = UTC %02d–%02d ｜ 曝光 %g~%gh"
          % (WINDOW[0], WINDOW[1], EXPOSURE[0], EXPOSURE[1]))
    print("  快照 as_of = %s（来自 %s）" % (as_of.strftime("%Y-%m-%d %H:%MZ"), src))
    if src.startswith("stats 文件 mtime"):
        print("  ⚠️ as_of 是**推断**的：若导入时间与导出时间相差较久，篇均会偏（分母是年龄）")
    print("  样本 %d 篇（已剔除非本流水线 / 曝光不足或过老）" % len(rows))

    by_day = {}
    for r in rows:
        by_day.setdefault(r["ts"].strftime("%m-%d"), []).append(r)

    print()
    print("  日期    窗内(00–02Z)                              窗外")
    tw = to = 0
    for day in sorted(by_day):
        win = [x for x in by_day[day] if WINDOW[0] <= x["ts"].hour < WINDOW[1]]
        out = [x for x in by_day[day] if not (WINDOW[0] <= x["ts"].hour < WINDOW[1])]
        tw += sum(x["views"] for x in win)
        to += sum(x["views"] for x in out)
        print("  %s  %-40s %s" % (day, _agg(win), _agg(out)))

    print()
    win_all = [x for x in rows if WINDOW[0] <= x["ts"].hour < WINDOW[1]]
    out_all = [x for x in rows if not (WINDOW[0] <= x["ts"].hour < WINDOW[1])]
    print("  合计：窗内 %s" % _agg(win_all))
    print("        窗外 %s" % _agg(out_all))
    if win_all and out_all:
        print("        篇均倍数 = %.1f×（窗内 %.1f / 窗外 %.1f）；窗内占全部浏览 %.0f%%"
              % (st.fmean(x["views"] for x in win_all) / max(st.fmean(x["views"] for x in out_all), 1e-9),
                 st.fmean(x["views"] for x in win_all),
                 st.fmean(x["views"] for x in out_all),
                 100.0 * tw / max(tw + to, 1)))

    # 同槽第 1 篇 vs 第 2+ 篇——"一轮两篇"是否自我抢量的直接读数
    slots = {}
    for x in win_all:
        key = (x["ts"].strftime("%m-%d"),
               x["ts"].hour * 60 + x["ts"].minute // SLOT_MIN * SLOT_MIN)
        slots.setdefault(key, []).append(x)
    first, rest = [], []
    for grp in slots.values():
        grp.sort(key=lambda z: z["ts"])
        first.append(grp[0])
        rest.extend(grp[1:])
    print()
    print("  同槽：第 1 篇 %s" % _agg(first))
    print("        第 2+ 篇 %s" % _agg(rest))
    if first and rest:
        r1 = st.fmean(x["views"] for x in first)
        r2 = st.fmean(x["views"] for x in rest)
        print("        ⇒ 第 2 篇/第 1 篇 = %.2f×%s"
              % (r2 / max(r1, 1e-9),
                 "（**明显更低 ⇒ 同槽可能自我抢量**，判读 S1 量级时要打折）" if r2 < r1 * 0.6 else
                 "（未见明显自我抢量）"))
    if len(slots) <= 3:
        print("  ⚠️ 同槽样本仅 %d 槽：只作方向性观察，别据此改判据" % len(slots))
    return 0


if __name__ == "__main__":
    sys.exit(main())
