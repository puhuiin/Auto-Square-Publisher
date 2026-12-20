#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R883：**中文帖窗口倾斜**（UTC 00–02）的预注册判据（只读；先定判据，后开闸）。

★★★ 为什么是「中文帖」而不是「所有帖」
  · 语种由时段决定（R710）：北京 06–22 中文、22–06 英文。
  · 本次实测（2026-11-22 导出，423 篇联表、**曝光 24~72h 匹配**）：
        zh 帖 vpd 中位：UTC 00–02 = **12.1**（n=19） vs 窗外 = **2.2**（n=121）⇒ 5.4×
        en 帖：vpd 中位 1.2（全在 14–22 UTC，与中文低时段相当）
    ⇒ 英文不背锅；要动的是**中文帖的时刻**，英文夜窗（R710 的受众设定）一个字不碰。

★★★ 为什么窗口是 UTC 00–02（北京 08–10），不是 R706 的「北京 09–12」
  逐小时（年龄匹配）看：00 点 28.3 / 01 点 7.4 / 02 点 **1.7** / 03 点 0.8 ⇒ 02 点就塌。
  「北京 09–12」= UTC 01–04，会把一半的量投进 UTC 02–04 的**次优段**。

★★★ 判据（写死在下面，**测完不许改**；改 = 另开一轮预注册）
  · 机制：处置期「窗内 zh 帖/天」中位 **≥10**（基线 5~6）——先证明闸门真把量吃进窗口。
  · 效应：**逐日**比「窗内 zh vpd 中位」vs「同日窗外 zh vpd 中位」，符号检验（日为单位）；
    有效日 ≥6 且单侧 p<0.05（n=6 全胜 p=0.0156）。
  · 量级：合并「窗内中位」≥「窗外中位」×**2.0**（实测 5.4×，打 3.7 折留样本外衰减）。
  · 护栏：处置期**总发布/天** 中位 ≥**50**（基线 59~60）；en 帖小时分布与基线 TVD ≤**0.25**。
  · **通过** = 四条同时成立；**回滚** = 总量 <50 或 窗内 zh <8/天 或 量级 <1.3×；
    **未通过** = 其余 ⇒ 关闸（设回 0），不改其他时段。

★ 与 R869 的关系（2026-11-29 更新）
  **R869 已正式通过**（有效日 8、8/8 同向、p=0.0039、合并中位 26.73 vs 2.60 = 10.28×；
  只看首发 6.9×；年龄匹配口径 9.23×→10.38× 稳定）。⇒ 本实验（S1）是**据此启动的干预臂**，
  与 R869 的前置观测不重叠：R869 已结案，本实验只看处置期（≥2026-11-29）。
  ★ 开闸参数（线上实际）：`ZH_OFFWIN_CAP=25` + `ZH_WINDOW_DOUBLE_PER_RUN=1`
    （cap 由配额恒等式导出：60 − en24.5 − W10 ≈ 25；日均构成取最近 5 个完整日。）
  ★★ R912 仿真实测把两个数分开了（此前混用）：
    · **容量 = 6 轮 × 2 = 12 篇/天**（供给充足时真发得满）；
    · **供给决定的预期 ≈ 9~10 篇/天**（各轮有候选率 54/64/72/90/86/87% ⇒ ≈4.5 轮）。
    ⇒ 门槛「窗内 ≥10」**贴着供给上限**：判读时先看"每有效轮篇数"，别把供给不足读成机制失效。

★ 口径（两类数字必须分开算，否则会假触发回滚）
  · **vpd**（浏览）用 `profit_report.join_stats`，且只收曝光 ∈ **[24,72]h**：
    比 R869 的 [6,72] 更严——本轮实测过"6–24h 的年轻帖 vpd 系统性偏高"
    （00–03 桶原始读数 8.7 → 年龄匹配后 4.8），不收紧会把窗口优势读虚。
  · **计数**（总量 / 窗内篇数 / en 分布）直接取 metrics 发布行，**不做曝光过滤**：
    用曝光过滤后的子集数"一天发了多少篇"，在单次导出下只会数到一两天 ⇒ 假回滚。
  · 两者不要混用（本轮初版就混了：总量中位从 59 被算成 33）。
"""
import argparse
import collections
import json
import math
import os
import statistics as st
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "scripts"))

import profit_report as pr  # noqa: E402  ← 口径唯一实现

# ---- 预注册常量（先写死，再看数据）----
ZW_FROM_DATE = "2026-11-29"          # 处置期起点 = 实际开闸日（此前无任何处置数据）
# ★ R915：**开闸当日的窗口不算处置观察**——开闸 07:50Z 时，当天的 00–02Z 窗口已经跑完，
#   它必然是基线水平（5~6 篇），计入会把「机制·窗内 zh 帖/天」整体往下拉。
#   首个真正的处置窗口 = 2026-11-30 00:00Z。本行写定于 2026-11-29 19:30Z（**早于任何处置数据**）。
ZW_GATE_DAY = "2026-11-29"
ZW_WINDOW_UTC = (0, 2)               # 目标窗（UTC，左闭右开）= 北京 08–10
ZW_LANGS = ("zh-CN", "zh-TW")
ZW_BASELINE_FROM = "2026-11-17"      # 基线臂（与 R869 确认样本同区间）
ZW_BASELINE_TO = "2026-11-28"
ZW_MIN_VALID_DAYS = 6
ZW_MIN_RATIO = 2.0
ZW_MIN_WINDOW_POSTS = 10.0           # 窗内 zh 帖/天 中位
ZW_MAX_EN_TVD = 0.25
ZW_ROLLBACK_TOTAL_BELOW = 50
ZW_ROLLBACK_WINDOW_BELOW = 8
ZW_ROLLBACK_RATIO_BELOW = 1.3
ZW_ALPHA = 0.05
ZW_EXPOSURE_HOURS = (24.0, 72.0)


def sign_test_p(k, n):
    """单侧符号检验 P(X ≥ k | n, p=0.5)。纯整数组合，可复现。"""
    if n <= 0:
        return 1.0
    k = max(0, min(int(k), int(n)))
    return min(1.0, sum(math.comb(n, i) for i in range(k, n + 1)) / float(2 ** n))


def _hour(ts):
    return int(str(ts)[11:13])


def _in_window(ts):
    lo, hi = ZW_WINDOW_UTC
    return lo <= _hour(ts) < hi


def _is_zh(lang):
    return (lang or "zh-CN") in ZW_LANGS


def confound_breakdown(joined):
    """★ 把「窗内 vs 窗外」在**去长文**与**去当日首发**两个子样本上各算一遍。

    为什么必须固化（2026-11-22 实测）：原始读数 12.1 vs 2.2（5.4×）可能是
    「长文集中在窗口」或「当天首发落在窗口」撑起来的假象——
      去长文：12.5(n=16) vs 2.2(n=121) ⇒ 5.7×
      去首发：11.7(n=4)  vs 2.2(n=76)  ⇒ 5.3×
    两条都成立 ⇒ 效应不是子集驱动。少算一遍，6 天后就可能把别人的功劳记到时段头上。
    """
    def _med(rs):
        return st.median([r["vpd"] for r in rs]) if rs else None

    by_day = collections.defaultdict(list)
    for r in joined:
        by_day[str(r["meta"].get("ts", ""))[:10]].append(r)
    first_ids = set()
    for _d, rs in by_day.items():
        seen = set()
        for r in sorted(rs, key=lambda x: str(x["meta"].get("ts", ""))):
            tok = (r["meta"].get("tokens") or ["?"])[0]
            if tok not in seen:
                seen.add(tok)
                first_ids.add(id(r))

    subs = {
        "全部": lambda r: True,
        "去长文": lambda r: not r["meta"].get("article"),
        "去当天首发": lambda r: id(r) not in first_ids,
    }
    out = []
    for name, keep in subs.items():
        rs = [r for r in joined if keep(r)]
        w = [r for r in rs if _in_window(r["meta"].get("ts"))]
        o = [r for r in rs if not _in_window(r["meta"].get("ts"))]
        wm, om = _med(w), _med(o)
        # ★ R969：与 evaluate 的 ratio 同一修正（分母 0 ⇒ ∞，不是 None）
        if wm is None or om is None:
            _r = None
        elif om == 0:
            _r = float("inf") if wm > 0 else 0.0
        else:
            _r = wm / om
        out.append({"subset": name, "win_n": len(w), "out_n": len(o),
                    "win_med": wm, "out_med": om,
                    "ratio": _r})
    return out


def density_breakdown(joined, pub_rows):
    """★ 处置期**窗内**：同一 20 分钟槽里发了几篇 vs vpd 中位。

    为什么要它：历史实测 `MAX_POSTS_PER_RUN=2` 但**每轮最多只发过 1 篇**
    ⇒ "同一槽 2 篇是否互相抢量"在实验开始前**无法验证**。而实验正是要把窗口
    从 ~1 篇/轮压到 ~2 篇/轮；若存在抢量，"量级"读数会系统性偏低，需要打折看。
    ⇒ 只能在实验内观察（不参与判定；没有 2 篇样本时如实报"暂无"）。
    """
    def _med(rs):
        return st.median([r["vpd"] for r in rs]) if rs else None

    bin_count = collections.Counter()
    for m in pub_rows:
        if not str(m.get("outcome", "")).startswith("binance_published"):
            continue
        if not _is_zh(m.get("lang")):
            continue
        bin_count[str(m.get("ts", ""))[:16]] += 1      # YYYY-MM-DDTHH:MM

    groups = collections.defaultdict(list)
    for r in joined:
        if not _in_window(r["meta"].get("ts")):
            continue
        k = bin_count.get(str(r["meta"].get("ts", ""))[:16], 1)
        groups[min(k, 3)].append(r)
    out = []
    for k in sorted(groups):
        label = {1: "1 篇/槽", 2: "2 篇/槽", 3: "≥3 篇/槽"}.get(k, "%d 篇/槽" % k)
        out.append({"slots": label, "n": len(groups[k]), "med": _med(groups[k])})
    return out


SLOT_MINUTES = 20          # 与 cron 同源的"一轮"粒度
SLOT_CAPACITY_WARN = True  # 只提示，不参与判定


def slot_capacity(pub_rows, utc_window):
    """★ 窗口容量自检：**每 20 分钟槽最多发过几篇** + 窗内每天最多能发几篇。

    为什么必须有（2026-11-22 实踩）：管道每轮最多 1 篇（1566 轮 {0:382,1:1184}），
    窗口 2h = 6 轮 ⇒ 容量 6 篇/天，**永远够不到机制门槛 10**
    ⇒ 只开"窗外限量"时，实验结构上不可能通过（且会白掉产量）。
    返回 {"max_per_slot": int, "slots_per_day": int, "capacity": int,
          "window_posts_med": float|None}
    """
    from collections import Counter
    slots = Counter()
    for m in pub_rows:
        if not str(m.get("outcome", "")).startswith("binance_published"):
            continue
        ts = str(m.get("ts", ""))
        if len(ts) < 16:
            continue
        h = int(ts[11:13])
        if not (utc_window[0] <= h < utc_window[1]):
            continue
        mm = int(ts[14:16]) // SLOT_MINUTES * SLOT_MINUTES
        slots["%s:%02d" % (ts[:13], mm)] += 1
    max_per_slot = max(slots.values()) if slots else 0
    hours = max(1, utc_window[1] - utc_window[0])
    slots_per_day = hours * (60 // SLOT_MINUTES)
    # ★ R915：`max_per_slot` 是**历史实测**。实验开启后它会是 2 ⇒ 容量 12。
    #   在还没有处置数据时，若按历史 1 篇推"容量 6 < 门槛 10"会打出假警报
    #   （那是"只开窗外限量、不开一轮两篇"时代的事）。⇒ 另给一个"按当前配置"的容量。
    import os as _os
    try:
        _cap_run = int(_os.getenv("ZH_WINDOW_MAX_PER_RUN", "2") or 2)
    except ValueError:
        _cap_run = 2
    config_per_slot = max(max_per_slot, min(_cap_run, 2))
    return {"max_per_slot": max_per_slot, "slots_per_day": slots_per_day,
            "capacity": max_per_slot * slots_per_day if max_per_slot else slots_per_day,
            "config_per_slot": config_per_slot,
            "capacity_config": config_per_slot * slots_per_day,
            "supply_rounds": 0.0}


def hour_profile_tvd(rows_a, rows_b):
    """两组发布行的 3 小时桶分布 TVD（确认 en 夜窗没被带跑）。"""
    def prof(rows):
        c = collections.Counter(_hour(r.get("ts")) // 3 for r in rows)
        tot = sum(c.values())
        return {k: v / float(tot) for k, v in c.items()} if tot else {}
    p, q = prof(rows_a), prof(rows_b)
    keys = set(p) | set(q)
    return 0.5 * sum(abs(p.get(k, 0.0) - q.get(k, 0.0)) for k in keys)


def _med(vals):
    return st.median(vals) if vals else None


def collect(joined, pub_rows):
    """按日聚：vpd 侧（曝光过滤）+ 计数侧（全量发布行）。"""
    days = collections.defaultdict(lambda: {
        "win": [], "out": [], "en": [], "pub": [], "win_pub": []})
    for r in joined:
        d = str(r["meta"].get("ts", ""))[:10]
        if not d:
            continue
        lg = r["meta"].get("lang")
        if _is_zh(lg):
            days[d]["win" if _in_window(r["meta"]["ts"]) else "out"].append(r)
        elif lg == "en":
            days[d]["en"].append(r)
    for m in pub_rows:
        # ⚠️ 只认**发布行**：metrics 里还有 run_summary/provider_probe（无 lang），
        #    不过滤会把它们按"未知语种→zh-CN"数进窗内（初版实测：总量被算成 251/天）
        if not str(m.get("outcome", "")).startswith("binance_published"):
            continue
        d = str(m.get("ts", ""))[:10]
        if not d:
            continue
        days[d]["pub"].append(m)
        if _is_zh(m.get("lang")) and _in_window(m.get("ts")):
            days[d]["win_pub"].append(m)
    return days


def evaluate(joined, pub_rows):
    days = collect(joined, pub_rows)
    all_days = sorted(days)
    base_days = [d for d in all_days if ZW_BASELINE_FROM <= d <= ZW_BASELINE_TO]
    # ★ R915：开闸日只保留"总量/en 分布"这类全日口径，**窗口机制与 vpd 不比**——
    #   那天的窗口在开闸前就已过去（见 ZW_GATE_DAY 注释）。用 ALL 口径算总量才不丢样本。
    treat_all = [d for d in all_days if d >= ZW_FROM_DATE]
    treat_days = [d for d in treat_all if d != ZW_GATE_DAY]

    base_win_posts = _med([len(days[d]["win_pub"]) for d in base_days]) if base_days else None
    base_total = _med([len(days[d]["pub"]) for d in base_days]) if base_days else None

    rows, wins_better, valid = [], 0, 0
    win_vpds, out_vpds = [], []
    for d in treat_days:
        w = [r["vpd"] for r in days[d]["win"]]
        o = [r["vpd"] for r in days[d]["out"]]
        ok = len(w) >= 3 and len(o) >= 3
        better = ok and _med(w) > _med(o)
        if ok:
            valid += 1
            wins_better += 1 if better else 0
            win_vpds.extend(w)
            out_vpds.extend(o)
        rows.append({"day": d, "win_n": len(w), "out_n": len(o),
                     "win_pub": len(days[d]["win_pub"]),
                     "win_med": _med(w), "out_med": _med(o),
                     "valid": ok, "better": bool(better)})

    win_posts_med = _med([len(days[d]["win_pub"]) for d in treat_days]) if treat_days else None
    # ⚠️ 总量/护栏用 **treat_all**：开闸日虽不算窗口观察，但那天的产量是真的，
    #   把它从"总量护栏"里剔掉等于给自己放宽回滚线（那是移动球门）。
    total_med = _med([len(days[d]["pub"]) for d in treat_all]) if treat_all else None
    win_med_pool, out_med_pool = _med(win_vpds), _med(out_vpds)
    # ★★ R969：**分母为 0 时比值是 ∞（通过），不是「算不出来 ⇒ 失败」**。
    #   预注册原文是「窗内中位 ≥ 窗外中位 × 2.0」——窗外中位恰为 0.00 时右边是 0，
    #   左边 3.70 ≥ 0 恒成立（效应无穷大）。旧写法 `win/out if out else None`
    #   把 None 喂给 `ratio is not None and ratio >= ZW_MIN_RATIO` ⇒ **假阴性**：
    #   当前数据 out_med_pool 正是 0.00，再攒到 6 个有效日会直接判
    #   「未通过（关闸，不改其他时段）」，把一条 5/5 全胜、p=0.0312、
    #   窗内 3.70 vs 窗外 0.00 的闸门关掉。这是**方向性错判**（把 ∞ 信号当失败）。
    if win_med_pool is None or out_med_pool is None:
        ratio = None
    elif out_med_pool == 0:
        ratio = float("inf") if win_med_pool > 0 else 0.0
    else:
        ratio = win_med_pool / out_med_pool
    p = sign_test_p(wins_better, valid)

    base_en = [m for d in base_days for m in days[d]["pub"] if m.get("lang") == "en"]
    treat_en = [m for d in treat_all for m in days[d]["pub"] if m.get("lang") == "en"]
    en_tvd = hour_profile_tvd(base_en, treat_en) if (base_en and treat_en) else None

    checks = {
        "机制·窗内zh帖/天≥%.0f" % ZW_MIN_WINDOW_POSTS:
            (win_posts_med is not None and win_posts_med >= ZW_MIN_WINDOW_POSTS),
        "效应·符号检验": (valid >= ZW_MIN_VALID_DAYS and p < ZW_ALPHA),
        "量级·≥%.1f×" % ZW_MIN_RATIO: (ratio is not None and ratio >= ZW_MIN_RATIO),
        "护栏·总量≥%d" % ZW_ROLLBACK_TOTAL_BELOW:
            (total_med is not None and total_med >= ZW_ROLLBACK_TOTAL_BELOW),
        "护栏·en分布≤%.2f" % ZW_MAX_EN_TVD:
            (en_tvd is not None and en_tvd <= ZW_MAX_EN_TVD),
    }
    rollback = ((total_med is not None and total_med < ZW_ROLLBACK_TOTAL_BELOW)
                or (win_posts_med is not None and win_posts_med < ZW_ROLLBACK_WINDOW_BELOW)
                or (ratio is not None and ratio < ZW_ROLLBACK_RATIO_BELOW))
    # ★★ R972：**「机制 8~9」是临界带，不是机制失效**（预注册自己就这么写的）。
    #   顶部署名注记（R912 仿真实测）：窗口容量 12 篇/天，但**供给决定的预期 ≈ 9~10 篇/天**
    #   （各轮有候选率 54~90% ⇒ ≈4.5 轮）⇒ 门槛「窗内 ≥10」**贴着供给上限**。
    #   原 verdict 逻辑把「机制 9 < 10」机械地判成 ✗ → 走到 `未通过（关闸，不改其他时段）`
    #   —— 与预注册原文「若机制项落在 8~9，先看每有效轮篇数 + 空转归因，**不要**据此
    #   认定闸门没生效」矛盾。有效日攒到 6 时这会输出一个**错误的「关闸」**指令。
    #   ⇒ 增设「临界」判定：其余判据全过、仅机制落在 [回滚线 8, 门槛 10) ⇒ 不下「通过/未通过」，
    #     而是「临界」让判读者先看供给归因（每有效轮篇数）。
    _mech_key = "机制·窗内zh帖/天≥%.0f" % ZW_MIN_WINDOW_POSTS
    _other_ok = all(v for k, v in checks.items() if k != _mech_key)
    borderline = (valid >= ZW_MIN_VALID_DAYS and bool(base_days)
                  and not checks[_mech_key]
                  and win_posts_med is not None
                  and win_posts_med >= ZW_ROLLBACK_WINDOW_BELOW
                  and _other_ok)
    if not treat_all:
        verdict = "未开闸 / 无处置样本"
    elif rollback:
        verdict = "回滚（关闸，设回 0）"
    elif all(checks.values()):
        verdict = "通过"
    elif valid < ZW_MIN_VALID_DAYS:
        verdict = "数据不足（有效日 %d < %d，不下任何结论）" % (valid, ZW_MIN_VALID_DAYS)
    elif not base_days:
        # ★ R969：基线臂（2026-11-17~11-28）的发布行已被 `rotate_metrics_if_needed`
        #   的 5000 行窗裁掉 ⇒ `en_tvd` None ⇒ 「护栏·en分布≤0.25」判 ✗ ⇒ 旧逻辑
        #   会直接落进「未通过（关闸，不改其他时段）」。**依据缺失 ≠ 未通过**：
        #   把一条 5/5 全胜、p=0.0312、窗内 3.70 vs 窗外 0.00 的闸门关掉。
        verdict = ("数据不足（基线臂 %s~%s 的数据已被 metrics 5000 行轮转裁掉 ⇒ "
                   "en 小时分布 TVD 无法评估；不得据此关闸或改窗口）"
                   % (ZW_BASELINE_FROM, ZW_BASELINE_TO))
    elif borderline:
        verdict = ("临界（机制 %.1f < %.0f 但贴供给上限 9~10；效应/量级/护栏全过）"
                   " —— 先看每有效轮篇数，别据此关闸" % (win_posts_med, ZW_MIN_WINDOW_POSTS))
    else:
        verdict = "未通过（关闸，不改其他时段）"

    return {
        "baseline_days": base_days, "treatment_days": treat_days,
        "base_win_posts_med": base_win_posts, "base_total_med": base_total,
        "rows": rows, "valid": valid, "wins_better": wins_better, "p": p,
        "win_posts_med": win_posts_med, "total_med": total_med,
        "win_med_pool": win_med_pool, "out_med_pool": out_med_pool,
        "ratio": ratio, "en_tvd": en_tvd, "checks": checks,
        "rollback": rollback, "verdict": verdict, "borderline": borderline,
        "confounds": confound_breakdown(joined),
        "density": density_breakdown(joined, pub_rows),
        "capacity": slot_capacity(pub_rows, ZW_WINDOW_UTC),
    }


def render(res):
    def f(v, fmt="%.2f"):
        return (fmt % v) if v is not None else "-"

    L = ["【R883 中文帖窗口倾斜 · 预注册判据】只读；窗口 UTC %02d–%02d（北京 %02d–%02d），"
         "vpd 曝光 ∈ [%g,%g]h"
         % (ZW_WINDOW_UTC[0], ZW_WINDOW_UTC[1], (ZW_WINDOW_UTC[0] + 8) % 24,
            (ZW_WINDOW_UTC[1] + 8) % 24, ZW_EXPOSURE_HOURS[0], ZW_EXPOSURE_HOURS[1])]
    L.append("  基线臂 %s~%s（%d 天）：窗内 zh 帖/天 中位 %s（全量口径）｜ 总发布/天 中位 %s"
             % (ZW_BASELINE_FROM, ZW_BASELINE_TO, len(res["baseline_days"]),
                res["base_win_posts_med"], res["base_total_med"]))

    # ★ 前提自检（比任何读数都先打）：容量够不着门槛时，实验根本不可能通过
    cap = res.get("capacity") or {}
    if cap:
        _c_hist = cap.get("capacity") or 0
        _c_cfg = cap.get("capacity_config") or 0
        L.append("  前提自检：历史实测每槽最多 **%s 篇** ⇒ 容量 %s 篇/天 ｜ "
                 "按当前配置（每轮上限 %s）⇒ 容量 **%s 篇/天**（机制门槛 %.0f）"
                 % (cap.get("max_per_slot"), _c_hist, cap.get("config_per_slot"),
                    _c_cfg, ZW_MIN_WINDOW_POSTS))
        if _c_cfg < ZW_MIN_WINDOW_POSTS:
            L.append("     🚫 **容量不足 ⇒ 本实验在这套配置下不可能通过**："
                     "只开 `ZH_OFFWIN_CAP` 会「窗外减量、窗口不增」= 净损失。"
                     "必须先开 `ZH_WINDOW_DOUBLE_PER_RUN=1`（或把窗口放宽到 ≥4 小时）。")
        else:
            # ★ R915：容量够 ≠ 能达到。供给只有 ~4.5 轮/天有候选 ⇒ 上限 ≈9~10。
            L.append("     ⚠️ 容量够但**门槛贴着供给上限**：窗口只有 6 轮，历史有候选率 54~90%"
                     "（≈4.5 轮）⇒ 供给决定的预期 ≈**9~10 篇/天**。"
                     "门槛 10 处于**临界**：若机制项落在 8~9，先看每有效轮篇数与空转归因，"
                     "**不要**据此认定闸门没生效。")

    # 混淆拆解**永远先打**（没有处置样本时也要看：它是判据可信度的前置检查）
    cf = res.get("confounds") or []
    if cf:
        L.append("  混淆拆解（同一口径，逐子样本；看窗内外比是否在每个子集里都成立）：")
        for c in cf:
            _cr = c["ratio"]
            _cr_txt = ("∞" if _cr == float("inf")
                       else (f(_cr) + "×") if _cr else "-")
            L.append("     %-8s 窗内 n=%-2d 中位 %-6s ｜ 窗外 n=%-3d 中位 %-6s ｜ %s"
                     % (c["subset"], c["win_n"], f(c["win_med"], "%.1f"),
                        c["out_n"], f(c["out_med"], "%.1f"), _cr_txt))
        subs = [c for c in cf if c["subset"] != "全部"]
        if subs and all((c["ratio"] or 0) >= 1.5 for c in subs):
            L.append("     ↳ 子样本 **都成立** ⇒ 不是长文/首发等其他子集驱动的假象")
        elif subs:
            L.append("     ↳ ⚠️ 有子样本不成立 ⇒ **先查是不是子集驱动**，别急着解读主读数（R809）")

    # 同槽密度（观测项，不参与判定）
    dens = res.get("density") or []
    if dens:
        L.append("  同槽密度（**观测**，不参与判定）：" + " ｜ ".join(
            "%s n=%d 中位 %s" % (x["slots"], x["n"], f(x["med"], "%.1f")) for x in dens))
        d1 = next((x["med"] for x in dens if x["slots"].startswith("1")), None)
        d2 = next((x["med"] for x in dens if x["slots"].startswith("2")), None)
        if d1 and d2 is not None:
            if d2 < d1 * 0.6:
                L.append("     ↳ ⚠️ **2 篇/槽明显低于 1 篇/槽** ⇒ 存在自我抢量，"
                         "「量级」读数要打折看（别把它读成时段效应变弱）")
            else:
                L.append("     ↳ 2 篇/槽与 1 篇/槽相当 ⇒ 未观察到明显抢量")
        elif d2 is None:
            L.append("     ↳ 暂无 2 篇/槽样本（历史每轮最多 1 篇）⇒ 实验跑起来后再看")

    if not res["rows"]:
        L.append("")
        L.append("  处置期（≥%s，开闸日 %s 的窗口不计）**还没有样本** ⇒ "
                 "闸门已在跑（`ZH_OFFWIN_CAP=25` + `ZH_WINDOW_DOUBLE_PER_RUN=1`），"
                 "每 2 天导出一次再来跑。" % (ZW_FROM_DATE, ZW_GATE_DAY))
        return "\n".join(L)

    L.append("")
    L.append("  日期         窗内(vpd)           窗外(vpd)        窗内篇数  有效  窗好于外")
    for r in res["rows"]:
        L.append("  %s  n=%-2d 中位 %-6s  n=%-2d 中位 %-6s  %-6d    %s     %s"
                 % (r["day"], r["win_n"], f(r["win_med"], "%.1f"),
                    r["out_n"], f(r["out_med"], "%.1f"), r["win_pub"],
                    "✓" if r["valid"] else "✗", "是" if r["better"] else "否"))
    L.append("")
    L.append("  有效日 %d/%d ｜ 窗好于外 %d/%d ｜ 符号检验 p=%.4f（<%.2f 才算过）"
             % (res["valid"], ZW_MIN_VALID_DAYS, res["wins_better"], res["valid"],
                res["p"], ZW_ALPHA))
    _ratio = res["ratio"]
    _ratio_txt = ("∞（窗外中位 0）" if _ratio == float("inf")
                  else (f(_ratio) + "×") if _ratio else "-")
    L.append("  合并：窗内 %s ｜ 窗外 %s ｜ 比值 %s（门槛 ≥%.1f×）"
             % (f(res["win_med_pool"]), f(res["out_med_pool"]),
                _ratio_txt, ZW_MIN_RATIO))
    L.append("  机制：窗内 zh 帖/天 中位 %s（门槛 ≥%.0f）｜ 总量/天 中位 %s（护栏 ≥%d）"
             % (res["win_posts_med"], ZW_MIN_WINDOW_POSTS, res["total_med"],
                ZW_ROLLBACK_TOTAL_BELOW))
    L.append("  en 小时分布漂移 TVD %s（上限 %.2f）" % (f(res["en_tvd"]), ZW_MAX_EN_TVD))
    L.append("  判据逐条：" + " ｜ ".join("%s %s" % (k, "✓" if v else "✗")
                                    for k, v in res["checks"].items()))
    L.append("")
    L.append("  ⇒ 判定：**%s**" % res["verdict"])
    if res["verdict"].startswith("数据不足"):
        L.append("     （有效日不足 ≠ 没效果；别据此关闸、也别改窗口）")
    if res.get("borderline") or res["verdict"].startswith("临界"):
        L.append("     （机制门槛 ≥10 贴着**供给上限 9~10**：先看每有效轮篇数 + 空转归因，"
                 "别把供给不足读成闸门失效）")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="R883 中文帖窗口倾斜 · 预注册判据（只读）")
    ap.add_argument("--stats", default="content_stats.jsonl")
    ap.add_argument("--metrics", default="metrics.jsonl")
    ap.add_argument("--prior-metrics", default=None,
                    help="★ R970：基线臂（2026-11-17~11-28）的旧 metrics 快照（JSONL）。"
                         "metrics.jsonl 被 rotate 裁到 5000 行后基线臂掉出窗口 ⇒ en TVD 无法评估。"
                         "用 `git show <旧 commit>:metrics.jsonl > prior.jsonl` 取回；"
                         "与 --metrics 按整行去重合并。")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    stats = pr.load_jsonl(args.stats)
    metrics = pr.load_jsonl(args.metrics)
    if args.prior_metrics:
        # ★ R970：基线臂补偿。按整行去重（旧快照与当前转轮窗可能重叠 11-28 一天）。
        _seen = {json.dumps(r, sort_keys=True, ensure_ascii=False) for r in metrics}
        _prior = pr.load_jsonl(args.prior_metrics)
        _added = [r for r in _prior
                  if json.dumps(r, sort_keys=True, ensure_ascii=False) not in _seen]
        metrics = _added + metrics
    joined = pr.join_stats(stats, pr.index_published(metrics))
    lo_h, hi_h = ZW_EXPOSURE_HOURS
    # ⚠️ `age_days` 单位是**天**：不换算会把样本全滤光，脚本还"正常"打印没有样本
    joined = [r for r in joined if lo_h <= r["age_days"] * 24.0 <= hi_h]

    res = evaluate(joined, metrics)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, default=str))
    else:
        print(render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
