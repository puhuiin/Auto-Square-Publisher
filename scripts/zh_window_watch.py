#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""开闸后即时体检（只读）：不依赖浏览导出，只看**遥测**就能判断处置臂有没有跑歪。

为什么需要（2026-11-27）：
  S1（`ZH_OFFWIN_CAP=27` + `ZH_WINDOW_DOUBLE_PER_RUN=1`）预期 +62%，
  但它有两条**当场**就能看出来的失效形态：
    ① **填不满**：窗内 zh 帖没涨到 ~12/天（容量或候选不足）；
    ② **砍过头**：总量掉破护栏（<50/天，预注册回滚线）。
  这两条等 6 天判定再发现，等于白跑一轮、还白掉产量。
  ⇒ 开闸后每几小时跑一次本脚本；红了就立刻回滚（两个变量设 0）。

★ 口径
  · 全部指标取自 `metrics.jsonl` 的 **published 行**（不依赖人工导出）；
  · 「窗内」= UTC 00–02（北京 08–10），「中文」= zh-CN / zh-TW（缺 lang 按 zh-CN，同 R708）；
  · 基线取「开闸日之前」的最近 N 天（默认 7），处置期取「开闸日之后」的全部日子；
  · **不做显著性判断**——那是预注册工具的活；这里只报"有没有跑歪"。
"""
import argparse
import collections
import datetime as dt
import io
import json
import statistics as st
import sys

WINDOW = (0, 2)
ZH = {"zh-CN", "zh-TW"}
EN_HOURS = range(14, 22)          # R710：北京 22–06
SLOT_MIN = 20                     # 与 cron 同源的"一轮"
TOTAL_FLOOR = 50                  # 预注册回滚线：总量中位 < 50/天


def load(path):
    rows = []
    with io.open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    return rows


def published(rows):
    return [r for r in rows if str(r.get("outcome", "")).startswith("binance_published")]


def _lang(r):
    lg = r.get("lang") or "zh-CN"
    return lg if lg in ("zh-CN", "zh-TW", "en") else "zh-CN"


def _hour(r):
    return int(str(r.get("ts", ""))[11:13] or 0)


def summarize(pubs, since=None):
    """按日聚：窗内 zh 篇数、总篇数、每槽篇数分布、en 小时分布。"""
    days = collections.defaultdict(lambda: {"win_zh": 0, "total": 0, "slots": collections.Counter()})
    en_prof = collections.Counter()
    for r in pubs:
        d = str(r.get("ts", ""))[:10]
        if not d or (since and d < since):
            continue
        days[d]["total"] += 1
        lg, h = _lang(r), _hour(r)
        if lg in ZH and WINDOW[0] <= h < WINDOW[1]:
            days[d]["win_zh"] += 1
        if lg in ZH:
            mm = int(str(r.get("ts", ""))[14:16] or 0) // SLOT_MIN * SLOT_MIN
            # ⚠️ 槽键 = **小时 + 20 分钟分桶**：
            #   · 初版漏了小时 ⇒ 所有 :00/:20/:40 跨小时并成一个键，把"每槽篇数"算成 8~13；
            #   · 第二版又直接把 HH:MM 当键 ⇒ 同槽（00:05 与 00:12）被拆成两个槽，
            #     "一轮两篇有没有发生"永远读不到。两个坑都实测踩过。
            _mm = int(str(r.get("ts", ""))[14:16] or 0) // SLOT_MIN * SLOT_MIN
            days[d]["slots"]["%s:%02d" % (str(r.get("ts", ""))[11:13], _mm)] += 1
        if lg == "en" and h in EN_HOURS:
            en_prof[h // 3] += 1
    return days, en_prof


def _med(v):
    return st.median(v) if v else None


def idle_breakdown(rows, since):
    """★ 处置期空转归因：**闸门** vs **供给/限流**。

    返回 {"gate": n, "supply": n}：
      · gate   = 该轮被中文窗闸门静默（`zh_window_blocked`）
      · supply = 配额未满却 0 产出，且候选为空或全被单币限流挡掉
    为什么要分：周末/低供给时段的低产不是干预造成的，混在一起会误判"该回滚"。
    """
    gate = supply = 0
    for r in rows:
        if r.get("outcome") != "run_summary":
            continue
        if str(r.get("ts", ""))[:10] < since:
            continue
        if r.get("zh_window_blocked") is True:
            gate += 1
            continue
        if (r.get("published") or 0) > 0:
            continue
        s24 = r.get("sent_24h") or 0
        if s24 >= (r.get("max_daily_posts") or 60):
            continue                      # 配额满 ⇒ 正常静默
        if (r.get("candidates") or 0) == 0 or (r.get("skipped_token_limit") or 0) > 0:
            supply += 1
    return {"gate": gate, "supply": supply}


def window_rounds(rows, days):
    """★ 窗口轮次利用：{轮次, 有候选, 发布, 每有效轮篇数}。

    分子（发布）/ 分母（有候选的轮）必须分开报——否则"供给少"会被读成"机制没生效"。
    """
    n = cand = pub = 0
    for r in rows:
        if r.get("outcome") != "run_summary":
            continue
        if str(r.get("ts", ""))[:10] not in days:
            continue
        if not (WINDOW[0] <= _hour(r) < WINDOW[1]):
            continue
        n += 1
        if (r.get("candidates") or 0) > 0:
            cand += 1
        pub += r.get("published") or 0
    return {"rounds": n, "with_cand": cand, "published": pub,
            "per_round": (pub / float(cand)) if cand else None}


QUOTA = 60          # 与生产 MAX_DAILY_POSTS 一致（滚动 24h）


def window_capacity(days, quota=QUOTA):
    """★ 逐日推算窗口容量：**前一天**的 `窗内篇数 + (quota − 总发布)`。

    返回 [(day, capacity, y_win, y_total, actual_win)]，按日升序。
    没有"前一天"数据的日 capacity=None。
    """
    def _prev(day):
        try:
            return str(dt.date.fromisoformat(day) - dt.timedelta(days=1))
        except ValueError:
            return None

    out = []
    for d in sorted(days):
        p = _prev(d)
        prev = days.get(p) if p else None
        if prev is None:
            out.append((d, None, None, None, days[d]["win_zh"]))
            continue
        cap = prev["win_zh"] + max(0, quota - prev["total"])
        out.append((d, cap, prev["win_zh"], prev["total"], days[d]["win_zh"]))
    return out


def setting_sent24(day):
    """占位：真实序列在 window_readout 里填（避免多一次遍历时漏掉 day 绑定）。"""
    return []


def quota_room(v):
    """该日窗内配额余量（= 60 − sent_24h 中位）。无数据返回 None。"""
    if not v or not v.get("sent24"):
        return None
    s24 = sorted(v["sent24"])
    return QUOTA - s24[len(s24) // 2]


def is_quota_bound(v):
    """篇数是否被滚动 24h 配额封顶（余量 < 容量）。"""
    room = quota_room(v)
    return room is not None and v.get("rounds") and room < v["rounds"] * 2


def window_readout(rows, days, now_hour=None):
    """★ R910：**窗口专项读数**——窗内数据在 `WINDOW[1]:00Z` 即闭合。

    与整日判读分开：整日要等 23 时后（R903 防半天日误判），但**窗口**只需要跨过 02:00Z。
    返回 {day: {...}}，只含"窗口已闭合"的日子（`now_hour` 是当前已到的小时）。
    """
    out = {}
    for d in sorted(days):
        # 该日已到的小时：今天用 now_hour，往日视为走完
        reached = now_hour if d == max(days) else WINDOW[1]
        if reached is None or reached < WINDOW[1]:
            continue                      # 窗口还没闭合 ⇒ 不读
        agg = {"win_zh": days[d]["win_zh"], "rounds": 0, "with_cand": 0,
               "published": 0, "gate": 0, "supply": 0, "quota": 0,
               "sent24": setting_sent24(d),
               "slots": collections.Counter()}
        for k, v in days[d]["slots"].items():
            if 0 <= int(k.split(":")[0]) < WINDOW[1]:
                agg["slots"][k] = v
        for r in rows:
            if str(r.get("ts", ""))[:10] != d or r.get("outcome") != "run_summary":
                continue
            if not (WINDOW[0] <= _hour(r) < WINDOW[1]):
                continue
            agg["rounds"] += 1
            if r.get("sent_24h") is not None:
                agg["sent24"].append(int(r.get("sent_24h")))
            if (r.get("candidates") or 0) > 0:
                agg["with_cand"] += 1
            agg["published"] += r.get("published") or 0
            if r.get("zh_window_blocked") is True:
                agg["gate"] += 1
            elif r.get("quota_blocked") is True:
                # ★ R916：**配额饱和**单独计数——它与"闸门挡"在遥测里都带 quota_blocked，
                #   只能靠 zh_window_blocked 区分（R905 的教训：不区分就归因错）。
                agg["quota"] += 1
            elif (r.get("published") or 0) == 0:
                s24 = r.get("sent_24h") or 0
                if s24 < (r.get("max_daily_posts") or 60) and (
                        (r.get("candidates") or 0) == 0
                        or (r.get("skipped_token_limit") or 0) > 0):
                    agg["supply"] += 1
        agg["per_round"] = (agg["published"] / float(agg["with_cand"])
                            if agg["with_cand"] else None)
        out[d] = agg
    return out


def report(rows, since=None, base_days=7):
    pubs = published(rows)
    if not pubs:
        return ["没有 published 行，无法体检"]
    cut = since or str(pubs[-1].get("ts", ""))[:10]
    cut_d = dt.date.fromisoformat(cut[:10])
    b_from = str(cut_d - dt.timedelta(days=base_days))
    # ★ R910：当前已到的小时（取全量行，不只 published；run_summary 更密）
    _now_hour = max((_hour(r) for r in rows
                     if str(r.get("ts", ""))[:10] == str(pubs[-1].get("ts", ""))[:10]),
                    default=None)
    base_all, _ = summarize(pubs, b_from)
    base = {d: v for d, v in base_all.items() if d < cut[:10]}
    treat_all, _ = summarize(pubs, cut[:10])

    # ★ R903：**尚未走完的最后一天不计入**（否则半天数据会被读成"崩盘"）
    last_day = max((str(r.get("ts", ""))[:10] for r in pubs), default=None)
    last_hour = max((_hour(r) for r in pubs
                     if str(r.get("ts", ""))[:10] == last_day), default=0)
    partial = last_day if (last_day and last_hour < 23) else None
    treat = {d: v for d, v in treat_all.items() if d != partial}

    L = ["【开闸后即时体检】只读；窗 = UTC %02d–%02d ｜ 开闸日 %s ｜ 基线 %s~（%d 天）"
         % (WINDOW[0], WINDOW[1], cut[:10], b_from, len(base))]

    # ★ R910：窗口专项读数（窗 02:00Z 闭合即可读，不必等整日）
    _wr_days = window_readout(rows, treat_all, _now_hour)
    # ⚠️ **开闸当日的窗口在开闸之前就已过去**（本例 07:50Z 开闸，当日 00–02Z 属基线）
    #    ⇒ 该日窗口读数是 0，读它会误判"闸门没生效"。首个处置窗口在次日。
    _wr_days = {d: v for d, v in _wr_days.items() if d > cut[:10]}
    if not _wr_days:
        L.append("  ── 窗口专项：开闸日 %s 的窗口在开闸前已过 ⇒ 首个处置窗口在次日 00–02Z ──"
                 % cut[:10])
    if _wr_days:
        L.append("  ── 窗口专项（窗内 02:00Z 即闭合，不等整日）──")
        for d, v in sorted(_wr_days.items()):
            _pr = ("%.2f" % v["per_round"]) if v["per_round"] is not None else "-"
            L.append("  %s：窗内 zh **%d 篇** ｜ 轮次 %d（有候选 %d）｜ 窗内发布 %d 篇"
                     " ｜ 每有效轮 %s 篇" % (d, v["win_zh"], v["rounds"],
                                          v["with_cand"], v["published"], _pr))
            if v["slots"]:
                L.append("      槽分布 %s ｜ 空转：闸门 %d / 配额 %d / 供给 %d"
                         % (dict(sorted(v["slots"].items())),
                            v["gate"], v.get("quota", 0), v["supply"]))
            _quota_bound = is_quota_bound(v)
            _room = quota_room(v)
            if _room is not None:
                _s24_med = QUOTA - _room
                L.append("      配额余量：窗内 sent_24h 中位 **%d**（上限 %d）⇒ 余量 **%d 篇**"
                         % (_s24_med, QUOTA, _room))
            # ★ R913：**容量**与**供给预期**是两个数，必须分开说
            #   · 容量 = 窗内有候选的轮数 × 每轮上限 2（R912 仿真实测：6 轮全有候选 ⇒ 12 篇）
            #   · 供给预期 = 6 轮 × 有候选率(54~90%) × 2 ≈ **9~10 篇**
            _cap = v["rounds"] * 2
            if v["rounds"] == 0:
                # ★ R911：窗内**一轮都没跑** ≠ 候选不足。先查触发，别去查文案/候选。
                L.append("      ↳ 窗内**一轮都没跑**（rounds=0）⇒ 先查 workflow 是否触发/被禁用、"
                         "cron 是否还在，**不是候选或文案问题**")
            elif _quota_bound:
                # ★ R916：配额是**上位约束**——此时篇数少与服务机制无关，
                #   不能再喊"明显偏低，先查 gap_early_exit / candidates"（会查错方向一整天）。
                L.append("      ↳ ⚠️ **篇数被「滚动 24h 配额」封顶**（余量 %d < 容量 %d）："
                         "不是供给、更不是闸门。首日属**启动动力学**（R899），"
                         "看次日是否随配额腾挪上升。" % (_room, _cap))
                L.append("      ↳ 机制判读就改看「每有效轮篇数」：≈2 说明一轮两篇已生效。")
            else:
                L.append("      ↳ 容量 %d 篇（%d 轮×2）｜ 供给预期 ~9~10 篇（有候选率 54~90%%）"
                         % (_cap, v["rounds"]))
                if v["win_zh"] >= _cap:
                    L.append("      ↳ **满容量**（%d/%d = 每轮都发满 2 篇）"
                             "⇒ 机制完全生效，别再动间隔门/上限" % (v["win_zh"], _cap))
                    if _cap < 10:
                        L.append("         ⚠️ 但窗内只有 **%d 轮**（有候选 %d）⇒ 篇数少是"
                                 "**供给/排程**造成的，**不是机制问题**"
                                 % (v["rounds"], v["with_cand"]))
                elif v["win_zh"] >= _cap - 2 and _cap >= 8:
                    L.append("      ↳ 逼近容量（%d/%d）⇒ **达标**，差额先看供给（有候选轮 %d/%d）"
                             % (v["win_zh"], _cap, v["with_cand"], v["rounds"]))
                elif v["win_zh"] >= 8:
                    L.append("      ↳ **达标**（≥8）；距容量 %d 还差 %d 篇，先看供给、不急着动参数"
                             % (_cap, _cap - v["win_zh"]))
                elif v["win_zh"] >= 5:
                    L.append("      ↳ **偏低**（%d/%d）：先看每有效轮篇数——≈2 说明供给/轮次少，"
                             "<1.5 才疑机制" % (v["win_zh"], _cap))
                else:
                    L.append("      ↳ **明显偏低**（%d/%d）：先查 gap_early_exit / candidates / 夹具"
                             % (v["win_zh"], _cap))
    if partial:
        L.append("  ⏳ %s 尚未走完（数据到 %02d 时）⇒ **不计入处置统计**" % (partial, last_hour))
    if not treat:
        L.append("  处置期还没有**完整日** ⇒ 等次日再看（别用半天数据判失效）")
        return L

    b_win = _med([v["win_zh"] for v in base.values()]) if base else None
    b_tot = _med([v["total"] for v in base.values()]) if base else None
    t_win = _med([v["win_zh"] for v in treat.values()])
    t_tot = _med([v["total"] for v in treat.values()])

    L.append("  窗内 zh 帖/天：基线 %s → 处置 %s" % (b_win, t_win))
    L.append("  总发布/天：   基线 %s → 处置 %s（护栏 ≥%d）" % (b_tot, t_tot, TOTAL_FLOOR))

    # ★ R906：窗口轮次利用率（"一轮两篇"是否生效的**直接**读数）
    _wr = window_rounds(rows, set(treat))
    if _wr["rounds"]:
        L.append("  窗内轮次 %d（有候选 %d）｜ 发布 %d 篇 ｜ 每有效轮 %s 篇（上限 2）"
                 % (_wr["rounds"], _wr["with_cand"], _wr["published"],
                    ("%.2f" % _wr["per_round"]) if _wr["per_round"] is not None else "-"))

    slot_cnt = collections.Counter()
    for v in treat.values():
        slot_cnt.update(v["slots"].values())
    L.append("  每 20 分钟槽的篇数分布（处置期）：%s" % dict(sorted(slot_cnt.items())))

    # en 小时分布漂移（只算完整处置日）
    def _en_prof(days):
        c = collections.Counter()
        for r in pubs:
            d = str(r.get("ts", ""))[:10]
            if d in days and _lang(r) == "en" and _hour(r) in EN_HOURS:
                c[_hour(r) // 3] += 1
        t = sum(c.values())
        return {k: v / float(t) for k, v in c.items()} if t else {}
    pb = _en_prof(set(base))
    pt = _en_prof(set(treat))
    tvd = 0.5 * sum(abs(pb.get(k, 0.0) - pt.get(k, 0.0)) for k in set(pb) | set(pt))
    L.append("  en 小时分布漂移 TVD = %.2f（≤0.25 为正常）" % tvd)

    blocked = sum(1 for r in rows if r.get("zh_window_blocked") is True)
    caps = [r.get("zh_window_cap") for r in rows if r.get("zh_window_cap") is not None]
    L.append("  闸门：zh_window_blocked 行 %d ｜ 最近 cap = %s"
             % (blocked, caps[-1] if caps else "未设"))

    # ★ R907：窗内容量推算（由**昨日**决定，别把"昨天配额打满"读成"今天坏了"）
    _caps = window_capacity({**base, **treat})
    _last = [c for c in _caps if c[0] in treat and c[1] is not None]
    if _last:
        _d, _cap, _yw, _yt, _aw = _last[-1]
        L.append("  窗内容量推算（%s）：昨日窗内 %d + 昨日松量 %d = **%d 篇** ｜ 实际 %d 篇"
                 % (_d, _yw, max(0, QUOTA - _yt), _cap, _aw))

    # ★ R903：空转归因（闸门 vs 供给/限流）
    _idle = idle_breakdown([r for r in rows
                            if str(r.get("ts", ""))[:10] != partial], cut[:10])
    if _idle["gate"] or _idle["supply"]:
        L.append("  空转归因：闸门 %d 轮 ｜ 供给/限流 %d 轮" % (_idle["gate"], _idle["supply"]))

    L.append("")
    # ★ R899：收敛提示——首日不涨是机制决定的，不是失效
    if len(treat) <= 3:
        L.append("  ↳ 收敛提示：闸门生效**首日**窗内篇数≈基线（滚动 24h 无余量，窗口轮被配额挡住）；"
                 "cap 压缩窗外后**次日起**应升到 ~9~10（供给定的，容量 12）。**别用首日读数判失效**。")
    verdicts = []
    if t_tot is not None and t_tot < TOTAL_FLOOR:
        # ★ R905：按**主导方**判——闸门稳态下"有阻断"是正常的（每老化一篇放一篇），
        #   不能因此把任何低产日判成故障。
        if _idle["supply"] > _idle["gate"]:
            verdicts.append("🟡 总量低（%s < %d）但**供给/限流空转 %d 轮 > 闸门 %d 轮**"
                            "⇒ 供给主导，**先别回滚**；查 candidates 与 token_limit_blocked_by"
                            % (t_tot, TOTAL_FLOOR, _idle["supply"], _idle["gate"]))
        else:
            verdicts.append("🔴 总量跌破护栏（%s < %d，闸门 %d 轮）⇒ **建议回滚**（两个变量设 0）"
                            % (t_tot, TOTAL_FLOOR, _idle["gate"]))
    if b_win is not None and t_win is not None and t_win <= b_win:
        _qb = [d for d, v in (_wr_days or {}).items() if is_quota_bound(v)]
        if _qb:
            # ★ R916：配额饱和是**上位约束**，这时"窗内没增加"不能归因为闸门没生效。
            verdicts.append(
                "🟡 窗内 zh 没有增加（%s → %s），但 **%d/%d 天窗内配额余量为 0**"
                "⇒ 先看配额腾挪（启动动力学，R899），**别急着查间隔门/cap**"
                % (b_win, t_win, len(_qb), len(_wr_days)))
        else:
            verdicts.append("🟡 窗内 zh 没有增加（%s → %s）⇒ 闸门/双篇可能没生效，先查 cap 与间隔门"
                            % (b_win, t_win))
    if tvd > 0.25:
        verdicts.append("🟡 en 分布漂移过大（TVD %.2f）⇒ 英文夜窗被影响，检查时段判定" % tvd)
    if not verdicts:
        verdicts.append("🟢 未见跑歪：窗内在涨、总量与 en 分布正常（显著性与否看预注册工具）")
    L.extend("  " + v for v in verdicts)
    return L


def main(argv=None):
    ap = argparse.ArgumentParser(description="开闸后即时体检（只读）")
    ap.add_argument("--metrics", default="metrics.jsonl")
    ap.add_argument("--since", default="", help="开闸日 YYYY-MM-DD（默认取最后一条的日期）")
    ap.add_argument("--base-days", type=int, default=7)
    args = ap.parse_args(argv)
    for line in report(load(args.metrics), args.since or None, args.base_days):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
