#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
遥测分析器：把 metrics.jsonl 聚合成可读的数据驱动调优简报。

设计约束（血泪版）：
- schema 是开放演进的（先后出现过 platforms/stage/reason/model/tokens_used/
  llm_latency_sec/error 等字段），本脚本只认"有则用、无则跳"，未知 outcome
  按规则归类，绝不因缺字段崩溃；
- 坏行只计数不中断（JSONL 追加写 + git 合并都可能留下半行）；
- 纯标准库、无任何副作用（只读），方便任何时间点重跑。

用法：
  python scripts/metrics_report.py [metrics.jsonl] [--json]
"""
import collections
import json
import math
import os
import random
import re
import statistics
import sys
from datetime import datetime, timedelta, timezone

DEFAULT_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "metrics.jsonl")
TOP_N = 8

# ★★ R814：repo 根进 sys.path ⇒ import 活动词表模块（与 main.py 同一份口径）。
#   脚本被 `python scripts/metrics_report.py` 或测试 importlib 动态加载时都可用。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    from campaign_vocab import mention_in_text  # noqa: E402
except Exception:  # pragma: no cover - 词表模块缺失时退回发布时标记
    mention_in_text = None

# R105：内容合规巡检模式（与 main.py 同步——脚本独立运行不 import 主模块）。
# prompt 级禁令是软约束，模型可能不遵守——合规度此前零度量，全靠人工读帖。
# 注意：final_preview 截断长度经历过 120→200（R106），巡检覆盖的是回执实际
# 存储的钩子区文本（算法首屏所在），非全文。
# R10：第三分支此前是 `(?:贪婪|恐惧|情绪)[^。！？\n]{0,8}\d{2}`——间隙允许逗号与拉丁字母，
# 于是"市场情绪偏谨慎，BTC 24 小时涨了 3%"这类**正常行情句**也会命中（实测确认），
# 后果是：误武装情绪锚点禁令 → 盘面情绪行被剥离、prompt 注入"严禁提及"，
# 报表还把合规内容记成违规。收紧为"间隙只允许中文/空格，且数字紧跟"，实测真阳性全保留。
_FNG_ANCHOR_RE = re.compile(
    r"(贪婪|恐惧|情绪)指数|贪婪区|恐惧区|(?:贪婪|恐惧|情绪)[^\s。！？，、；：\nA-Za-z0-9]{0,4}\s?\d{2}"
    # R937：单位数极端情绪；强上下文防「情绪 5 天后」误报（与 main 字节同步）。
    r"|(?:贪婪|恐惧|情绪)[^\s。！？，、；：\nA-Za-z0-9]{0,4}\s?[0-9](?=[/／]100|\s*分|[，。！？；：,!?;:\n]|$|\s*的冰点)"
    # R766：英文分支（与 main 侧字节同步，守卫见 TestQualityPatternSync）——
    # 实测英文帖 37% 引用情绪指数且爬升，中文正则对英文侧失明 ⇒ 本面板
    # 「FNG 锚点压力」只报中文、R101/R176 禁令武装也数不到英文帖。分支高精度：
    # 只认明确指数引用（Fear & Greed 专名 / sentiment|greed|fear+index|reading
    # / 情绪词与 \d\d/100 互相邻近 30 字符内），实测 165 篇英文帖 60 命中零误报；
    # "fear of missing out"、"52/100 nodes upgraded" 等惯语不命中。
    r"|fear\s*&\s*greed|(?:sentiment|greed|fear)\s+(?:index|reading)"
    r"|(?:(?:sentiment|greed|fear)[^.\n]{0,30}\d{2}/100"
    r"|\d{2}/100[^.\n]{0,30}(?:sentiment|greed|fear))",
    re.IGNORECASE)
_OVERUSED_DEVICES = ("先泼盆冷水",)  # main._OVERUSED_OPENING_DEVICES
# R286：长文标题禁用领词表——与 main._GENERIC_LEADINS 同步（防漂移测试见
# TestQualityPatternSync）。标题是信息流里决定点不点开的第一触点：生产实录
# 11 篇长文标题里 "刚出炉：Fed升息落地…"命中 R282 刚晋升进静态表的"刚出"族。
# R296（2026-09-21）已把该表写进长文 TITLE 指令做预防；R329 修本注释与告警
# 文案——旧文案"守卫只覆盖正文开场"在 R296 后为假，会把历史残留读成开放缺口。
_TITLE_LEADINS = ("刚刚", "突发", "重磅", "快讯", "注意", "刚出", "几分", "最新", "刚爆")
# R343：weekday_bj（0=周一）自 append_metrics base 起写在每行，与 hour_bj 同源，
# 渲染按自然周序（非频次序）读，缺勤日一眼可见
_WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
# R296 落地日（UTC）：命中日全早于该日 = 历史残留；含当日及之后 = 预防侧需复查
_TITLE_BAN_DEPLOYED = "2026-09-21"
# ★★★ R851：AI 腔硬清单改为**引用唯一实现**（`ai_flavor.AI_FLAVOR_HARD`）。
#   此前这里是第二份拷贝（main 与 metrics_report 各持一份 ⇒ 改一处漏一处 ⇒ 口径漂移）。
#   现在：流水线的拒稿门、日报的合规扫描、验收脚本的旗标率**共用同一来源** ✓。
from ai_flavor import AI_FLAVOR_HARD as _AI_FLAVOR_HARD  # noqa: E402
QUALITY_SCAN_WINDOW = 20  # 最近 N 篇发布帖做合规扫描
# ★ R957：零产出源告警的候选量下限。取 300（≈ 一天 12 轮 × 25 条）——新源第一天
# 必然 0 篇，阈值低了全是噪声；高了会漏掉"一天灌上千条旧闻"的源（99Bitcoins 1080/天）。
# 发布率门槛 0.5‰（1 篇/2000 条）：实测 1‰ 会把 Protos(0.78‰)、Bitcoin Magazine(0.90‰)
# 这类还活着的源也报进来，天天上榜就成了背景噪声；0.5‰ 只留真死源（DailyHodl 0.09‰）。
ZERO_YIELD_MIN_ENTRIES = 300
# R603：操纵归因（万能阴谋论）扫描词——R596 用轮换 hedge 词+可观察驱动指导压
# 「我猜这波是主力出货」的腔调，但实发验证（R596 后首 3 帖）显示：逐字「我猜」确实
# 消失、hedge 已多样化，可**语义上的「利好不涨=有人出货/烟雾弹/送流动性」操纵叙事
# 仍在 2/3 帖出现**——它靠 R596 多样化后的词汇绕过了前缀指纹雷达（我猜/现在那套
# 按前缀聚簇的探测看不见语义框架）。这里按操纵归因标记词计数，让这个「叙事指纹」
# 像 FNG/AI 腔一样可跨帖追踪：若 R596 真起效，占比会随新帖下行；若长期高位，才是
# 加固 R596 的信号（避免在 n=3 上过拟合重复打补丁）。信息性，非门禁。
#
# R611：**故意不做否定语境识别**，已知会少量高估（全史 300+ 篇里约 4 例：「根本不是
# 恐慌出货」「这动静连洗盘都算不上」这类否定用法其实是反向论证，会被计成命中）。
# 不修的原因：否定前缀判别在这个语料上会造出更坏的问题——实证 2026-10-03T02:24 的
# 「老外机构正愁**没**流动性出货」是真违规，但含「没」，任何基于「没/不/别」的否定
# 规则都会把它静默判成非命中。本指标的唯一价值是「真失守时能响」（同 R123 生命线
# 告警的口径：宁可多报不可漏报），为消掉 4 例高估而引入漏报真违规的规则是净亏。
# 要精确判否定得靠句法分析，超出本脚本纯标准库、只读的定位。读数时心里有这个
# 上浮即可：报 50% 时真违规约 20~30%。
_MANIPULATION_FRAME = ("出货", "洗盘", "烟雾弹", "送流动性", "派筹", "诱多", "压盘")

# R610：FORCE_STRIP 清单的第二份事实源（与 main.SquarePublisher.
# FORCE_STRIP_CASHTAGS 同步，防漂移测试见 TestQualityPatternSync）。
# 用途：把「稳定币-only 的零挂件帖」从R123 生命线告警里摘出来——那是 R316
# 「稳定币不做挂件」契约下的合规行为，不是保底机制被绕过。
_FORCE_STRIP_CASHTAGS = frozenset({
    "ETF", "SEC", "FED", "CEO", "NFT", "AI", "USD", "USDT", "USDC",
    "CEX", "DEX", "API", "CAGR", "APR", "APY", "ATH", "BAPI", "NEWS", "MEME",
})


_MAIN_AST_CACHE = {"key": None, "tree": None}


def _parse_main_ast(main_path=None):
    """R657：**AST 解析结果按 (路径, mtime, size) 缓存**。

    R617 立判据：报表必须用 AST 而非 import/正则/硬编码来读 `main.py` 的
    通道池与置顶清单。但那两个探针**每次调用都重新 `ast.parse` 整个
    main.py（9884 行）**——实测 `render_text` 里被调 6 次、累计 **3.6 秒**，
    占整体 4.2s 的 **86%**（`ast.parse` 单次 0.51s）。

    ⇒ 缓存键必须含 **mtime + size**：只按路径缓存会让"改了 main.py 之后
    报表仍报旧结论"——那是比慢更坏的结果（R612「沉默不是通过」的变体：
    探针在跑，但报的是过期答案）。
    解析失败**缓存 None**（失败也要缓存，否则每次都重试失败路径）。
    """
    path = main_path or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
    try:
        stt = os.stat(path)
        key = (os.path.abspath(path), int(stt.st_mtime), int(stt.st_size))
    except OSError:
        return None
    if _MAIN_AST_CACHE["key"] == key:
        return _MAIN_AST_CACHE["tree"]
    tree = None
    try:
        import ast
        with open(path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read())
    except Exception:
        tree = None          # 响亮失败语义由调用方的"空集"承担
    _MAIN_AST_CACHE["key"] = key
    _MAIN_AST_CACHE["tree"] = tree
    return tree


def _widget_cap_from_main(main_path=None):
    """R764：AST 解析 main.py 的 `MAX_TOKENS_PER_POST`（正文挂件上限）。

    ★ 为什么不写死 3：**R731/R763 家族——报告不得自算生产口径**。该上限是
      env 可配的（`_env_int("MAX_TOKENS_PER_POST", 3)`），写死会让"改了 env
      之后报告静默失真"：挂件额度行的「未用满」阈值错、降格分层把 4~9 挂件的
      合规帖误判成"超限"（假告警）——而 R670 的注释其实早就写着"上限可配"，
      却把值写死了（R747 家族：注释知道、代码不知道）。
    ★ 为什么不 import main：模块级副作用（读环境、写状态文件），报表必须纯
      只读（R623 同款判据）⇒ 走 AST（R657 缓存）。
    ★ 返回 None = 解析失败 ⇒ 调用方**不得静默用 3**（R617：沉默不是通过）。
    """
    import ast
    tree = _parse_main_ast(main_path)
    if tree is None:
        return None
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        for tgt in node.targets:
            if (isinstance(tgt, ast.Name)
                    and tgt.id == "MAX_TOKENS_PER_POST"):
                v = node.value
                if isinstance(v, ast.Constant) and isinstance(v.value, int):
                    return v.value
                if (isinstance(v, ast.Call) and len(v.args) >= 2
                        and isinstance(v.args[1], ast.Constant)
                        and isinstance(v.args[1].value, int)):
                    return v.args[1].value
    return None


# R670/R764：正文挂件上限——**AST 取生产常量，不写死**（R731/R763 家族；
# 旧注释"口径写死并在此处指向真源"正是该修的形态：注释知道上限可配、代码却
# 写死 3，env 一改挂件额度行与降格分层一起失真）。
# ⚠️ 为什么是懒加载不是导入时解析：ast.parse(main.py) ~0.6s，而本模块的
#   消费者（daily_report、几十个测试模块）**大多数永远不碰挂件行**——
#   实测导入时解析让测试套件从 4.6s 涨到 18.5s（每个 importlib 加载的模块
#   实例各付一次，R657 缓存只在本实例内有效）。懒加载后：首次使用才解析，
#   之后走缓存（每进程一次）。
# ⚠️ 解析失败时**响亮告警**并回落 3（已知次优：此处无法像 R763 那样显示 ?，
#   因为推导链需要个整数；但绝不静默——告警文本点名失真的两面）。
_WIDGET_CAP_CACHE = {"v": None, "done": False}


def _widget_cap():
    """R764：正文挂件上限（懒加载 + 进程内缓存）。失败回落 3 但**先打印告警**。"""
    if not _WIDGET_CAP_CACHE["done"]:
        v = _widget_cap_from_main()
        if v is None:
            import sys as _sys
            print("⚠️⚠️ 无法从 main.py 解析 MAX_TOKENS_PER_POST（AST）⇒ 挂件上限"
                  "回落为 3。若生产改过该 env：挂件额度行「未用满」阈值与降格分层"
                  "都会失真（4~9 挂件的合规帖会被误判超限）——修好 main.py 路径即恢复。",
                  file=_sys.stderr)
            v = 3
        _WIDGET_CAP_CACHE["v"] = v
        _WIDGET_CAP_CACHE["done"] = True
    return _WIDGET_CAP_CACHE["v"]

# R670：挂件降格（R367）上线时刻。
# ★ **从数据推导**而不是写死日期（纪律7/ R659）：
#   取"最后一个 widget_count > 上限"的 ts —— 那就是降格失效的最后一刻。
#   ⚠️ 写死日期会在**上限可配**（MAX_TOKENS_PER_POST 是 env）时立刻失真。
_WIDGET_CAP_SINCE = "9999"   # 哨兵；summarize 里会按数据重算


def _derive_widget_cap_since(rows):
    """R670：从遥测里**推导**挂件降格（R367）的上线时刻。

    ★ 为什么不用写死日期：`MAX_TOKENS_PER_POST` 是**可配的**
      （`_env_int(..., 3)`）⇒ 改配置后写死日期会立刻失真，
      而护栏会继续报"降格未生效"的**假告警**。

    ⚠️ ★ **首版设计缺陷（守卫抓到）**：原实现取"最后一个超限帖的 ts"
      当分层线。但**若降格一直失效**，那个 ts 就是**最新那篇**
      ⇒ 分层把所有超限都排除 ⇒ **永远不报失效**（盲区）。

    ⚠️ ★ **第二版也错（我拍了个阈值）**：改成"超限占比 > 5% 就不分层"，
      而**生产实测占比 6.4%**（18/283）⇒ 护栏把**已生效**的降格
      报成 ❌ 失效。⇒ **占比不是判据**（它只反映"历史遗留占比"，
      遗留多久都会占那个比例）。

    ⚠️ ★ **第三版（正确）**：判据是「末次超限之后**还有没有超限**」。
      降格已生效 ⇒ 末次超限 ts 之后**一条超限都没有**（只剩合规帖）。
      降格未生效 ⇒ 末次超限 ts 就是最新那篇，**之后仍有超限**。
    ⚠️ ⚠️ **两版判据都踩了同一个坑：分母口径不一致**
      （R611纪律 11「并列信号不能共用分母」）：
      `tot` 数的是**全部**行，而比较项只数**之后**的行 ⇒ 比值天然偏大。
      ⇒ 现在**只比"超限 vs 超限"**（同口径），不再拿总数做分母。
    """
    last_over_ts = ""
    over_after = 0
    for r in rows or []:
        wc = _num(r.get("widget_count"))
        if wc is None or _is_stablecoin_only(r.get("tokens")):
            continue
        if wc > _widget_cap():
            ts = str(r.get("ts") or "")
            if not last_over_ts or ts > last_over_ts:
                last_over_ts = ts
    if not last_over_ts:
        return ""
    # ★ 同口径：末次超限之后**还有几条超限**
    for r in rows or []:
        wc = _num(r.get("widget_count"))
        if wc is None or _is_stablecoin_only(r.get("tokens")):
            continue
        if wc > _widget_cap() and str(r.get("ts") or "") > last_over_ts:
            over_after += 1
    # ★ 还有超限 ⇒ 降格从未生效（不可分层，否则会掩盖真故障）
    return "" if over_after else last_over_ts


def _is_stablecoin_only(tokens):
    """该帖识别到的标的是否**全部**属于 FORCE_STRIP（稳定币/非交易词）。

    True = 零挂件是 R316 契约的必然结果（合规），不该算 Write2Earn 生命线失守。
    口径从严：tokens 缺失/为空/含任一非 FORCE_STRIP 词 → 一律判False（进告警
    分母）。宁可多报不可漏报——这条告警的唯一价值就是「真失守时能响」，
    漏判会让它重新变成哑炮。混合新闻（USDC + 真实山寨币）返回 False，正确报警。
    """
    if not isinstance(tokens, (list, tuple)) or not tokens:
        return False
    return all(isinstance(t, str) and t.strip().upper() in _FORCE_STRIP_CASHTAGS
               for t in tokens)

# R607：「利好不涨」描述复读——读近期全文发现，加密新闻最常见的场景（消息出来、
# 24h 价格没怎么动）被模型收敛到一小撮固定描述句：「连个像样的反弹都没有」「盘面
# 不买账」「连个水花都没溅起来」。全史 8% 但近 30 篇升到 33%（倒数60~30=20%→近30=33%）。
# 它藏在句中、不是段首，R600 的前缀指纹雷达抓不到（续 R603「语义/短语框架要单建指标」
# 的教训）。只追踪不急改 prompt：33% 的上升可能是「近期新闻恰好多为利好不涨、描述本就
# 该多」的话题假象，而非文风退化——贸然在已很密的 prompt 里禁这些生动短语会误伤恰当
# 描述。指标跨更多帖确认是「风格收敛」而非「话题驱动」后，再决定是否在 prompt 里
# 给「换着说法描述『消息出来价格没动』」的技法指导。信息性，非门禁。
_FLAT_DESC_RE = re.compile(
    r"连个像样的.{0,4}(?:反弹|脉冲|涨幅|阳线).{0,3}都没"
    # R776：旧式要求「连个水花」前缀——实测该族已迁移出五种变体（近40篇×5）：
    # 「MEME板块连点水花都没有」「消息连水花都没砸」「连个水花都没溅」
    # 「连水花都没砸出来」「连个水花都没有」⇒ 旧式只覆盖后两种（2/5）。
    # 改抓「水花都没」这个词干（R596/R603 同族：修的是词形不是框架，
    # 雷达必须跟着词形走，否则把迁移读成"修复生效"）。
    r"|水花都没"
    # R776：同族第二支——R607 注释里点名的迁移词「量能接不住」（近40篇×3：
    # 「量能接不住拋壓」「量能接不住」「量能接不住是實打實的盤面現狀」）。
    r"|量能接不住"
    r"|盘面.{0,3}(?:不买账|没动|不跟涨|不领情|没反应)"
    r"|淡得(?:抠脚|离谱)")

# R614：实操段套话复读——R592 明令「不要每帖都写回踩、拿稳、插针或降杠杆」、
# R613 修掉「别急着」67%，但**这两处修复此前都没有度量面**：拿稳全史 22%/回踩32%/
# 插针27%（R592 修后近30降到0~3%）、别急着近30 67%，全靠人工 grep 才发现与验证。
# 同 R607 的判据：句中短语（不在段首）前缀雷达看不见，须单建按帖占比指标。
# 与 flat_desc 一样只追踪不设门——这些短语本身可用，问题是收敛成唯一说法。
# 近/远半窗对照（同 R610）：区分「风格回归」与「这批新闻恰好多是该场景」。
_STOCK_ADVICE_RE = re.compile(
    r"别急着"
    r"|现货拿稳|拿稳别|别被插针|插针洗"
    r"|等回踩|回踩确认"
    r"|杠杆.{0,4}降到最低|把杠杆压到最低")

# R732：「放量」作确认信号的收敛——与 flat_desc/stock_advice 同类（句中短语、
# 前缀雷达抓不到），单建按帖占比指标。实测近 40 篇 43% 用「放量突破/放量站稳」
# 当唯一确认信号（早期 12.5% → 全史 25% → 近 43%，是真实风格坍塌，不是话题驱动）。
# 根因是 SYSTEM_PROMPT 把「放量突破近期前高」当领头示范词喂给模型（R611/R597 同型），
# R732 已把它改成「确认维度菜单 + 反收敛指令」。此雷达是验证该修复是否生效的
# 唯一度量面（R600：把手工 grep 产品化进 dashboard，否则下轮还得人工 grep）。
# ⚠️ **只追踪不设门**：「放量」本身是合法的确认维度，问题是收敛成唯一说法；
#    设门会误伤真正该说放量的帖（R616：按角色约束，不做 blanket 词禁）。
# ⚠️ 不匹配 opencc 转换表那种孤立词：要求「放量」后面跟确认动作
#    （突破/站稳/站上/上行/确认/再…），避免把「放量下跌」这类纯描述也算进来。
_VOL_CONFIRM_RE = re.compile(
    r"放量(?:突破|站稳|站回|站上|上行|拉升|确认)"
    r"|放量.{0,3}(?:再|才|就)(?:评估|考虑|进场|加仓|跟进|看)")

# R734：实操段「先看/盯 X 能不能」watch-lead 收敛——第3段模板的第三格。
# 第3段（实操角度）实测塌成固定三件套「别急着X，先看Y能不能放量Z，量能接不接得住」：
# 放量（R732 已修）、别急着（R733 已修），而 watch-lead「先看/盯」是第三格、尚无雷达。
# 实测近 40 篇：先看 1%→28%（28×）、盯 8%→22%，急升。
# ⚠️ **只追踪不设门、也暂不改 prompt**（R603/R734 判断）：① R732/R733 对同一段的
#   改动还没被新帖验证，叠加第三条=未验证上叠加（R610/R616 陷阱）② 28% 低于 R603 的
#   40% 行动线 ③「先看X能不能守住」比放量/别急着更接近正常操盘手口语，贸然打散伤人设。
# ⇒ 本雷达先把这一格产品化进 dashboard（R600：手工发现的盲区要回头产品化），
#   下窗口若跨 40% 且 R732/R733 已证生效，再按同套路给 prompt 菜单。
# ⚠️ 判别 watch-lead（真收敛）vs「先看了一眼」（普通动词）：要求「先看…能不能/
#   能否/有没有/顶/守/站」这类观察-条件结构，不匹配孤立「先看」。
_WATCH_LEAD_RE = re.compile(
    r"先看.{0,12}(?:能不能|能否|有没有|顶得?住|顶不顶|守得?住|守不守|站得?稳|站不站|破不破)"
    r"|盯[住紧].{0,8}(?:能不能|有没有|后续|信号|动向|变化|量)")

# R738：「热搜缺席」第2段模板——「全网热搜前X/榜 连[币]影子都没有 ⇒ 没新资金/热度退」。
# 这是 R732/R733 验证生效**之后**冒出来的新收敛（fresh look 抓到）：早80篇 0% →
# 近40篇 **22%**，9 篇横跨 ARB/ZK/XRP/FIL/ZEC 等不同币同一结构 ⇒ 真风格收敛非话题。
# ⚠️ **只追踪不设门、不改 prompt**（R603/R734 同款判断）：22% < 40% 行动线；且「某币
#   没上热搜」本是正常市场观察（和 watch-lead/放量 一样是半合法说法），贸然打散伤人设。
#   先产品化进 dashboard（R600），下窗口跨 40% 再给 prompt 菜单。
# ⚠️ 只匹配「缺席」语义（热搜 + 没/连影子/看不到/挤不进），不碰「热搜是 X / 热搜挂着 X」
#   这类陈述当前热点的正常用法（实测 5 条正常样本零误报）。
_HOTLIST_ABSENT_RE = re.compile(
    r"(?:热搜|熱搜)(?:榜)?(?:前[\d一二三四五六七八九十]+)?.{0,10}(?:没|沒|连|連|看不到|找不到|根本[没沒]|没它|沒它)"
    r"|(?:挤不进|擠不進|进不了|進不了).{0,4}(?:热搜|熱搜)"
    r"|(?:热搜|熱搜).{0,10}(?:影子|位置|名字)")

# R741：活动 CTA 套话复读——campaign_intel 的 guidance 被模型渲染成**逐字相同**的引入句。
# 实测（第三批导出 fresh look）：「顺便提一嘴/顺便提醒」0%→22%、KGST/零手续费 1%→17%、
# 锦标赛 0%→15% ⇒ 同一战役（KGST 10/14 截止）活跃期间，每帖都挂同一句
# 「顺便提一嘴，币安 KGST/USDT 零手续费 10/14 截止…」。
# ⚠️ **只追踪不改 prompt**（R603/R741 判断，且有一个硬理由）：该战役 10-14 截止，
#   现在改 prompt **在战役结束前无法验证**（R616：prompt 改动必须新帖回测）⇒ 改了也
#   不能闭环。正确动作：先建雷达；若下个战役仍 >40% 或同样复读，在战役**开始**时给
#   「活动提法每帖换种说法」的菜单（ campaign 信息本身必须保留——返佣红线，R619/R620）。
# ⚠️⚠️ R755：**移除了正则里的活动内容词（KGST/零手续费）**——
#   原版把"提到活动"也算成"套话复读"，而战役期提活动是**返佣红线要求的行为**、
#   每帖都提恰恰说明 campaign 织入正常（回执侧另有 `campaign_tag_count` 跟踪织入率）。
#   实测误报：R746 菜单上线后的新战役里，引入句实际只有 1/118 篇复用"顺便提一嘴"
#   （10 种不同引入方式各出现一次 ⇒ 轮换生效），但雷达因内容词命中报 **50%** 假警报。
#   ⇒ 本雷达只量它自称的东西：**引入句逐字复读**。 campaign 织入率看回执字段。
_CAMPAIGN_CTA_RE = re.compile(
    # ★★ R793 补「顺便去提/顺便去报」族——生产实录（10-19 05:44 全文帖）：
    #   「順便去報名幣安現貨交易錦標賽 S6 練手」用的是「顺便+去+动词」形态，
    #   旧表只有 顺便提一嘴/顺便提醒 ⇒ 漏报（R733/R786 同族：禁了一种写法，
    #   模型换写法；雷达只认字面就会跟着瞎）。
    # ⚠️ 不收泛化「顺便+任意动词」——那会误报「顺便看看盘面」这类正常行文
    #   （R601：误报率决定雷达会不会被信任）；只收明确「引述/告知」义动词。
    r"[顺順]便[去來来]?[提報报][^。！？\n]{0,3}"
    r"|[顺順]便提醒|顺带提醒|再提一[下嘴]|顺便提一嘴|順便提一嘴")

# R605：句长 burstiness（节奏方差）——整合自全网最新研究（textpulse 2026 对 6 万+
# 文本的实证）：AI 文本最稳的「机器味」信号之一是**句长过于均匀**（标准差小），人类
# 写作句长起伏大。该研究量化：人类句长变异系数 CV≈0.449、AI≈0.376，79% 的 AI 改写
# 比人类原文更「平」。我们 prompt 早有「长短句交错/别每句一个节奏」的指令，但从无
# 度量——此指标把它变成可观测：按帖算句长 CV，跨帖看中位 + 偏平尾。研究同时警告
# burstiness 是「群体信号、个体判决不可靠」（阈值抓 62% AI 也误伤 39% 人类），故**只
# 追踪不设门禁**（承 R603 纪律），偏平阈值 0.35（低于 AI 均值）仅作尾部计数。
def _sentence_cv(text):
    """正文句长变异系数 CV=σ/μ（句=以。！？及换行切分，长度按去空白字符数）。
    句数 <2 返 None（短帖不足以判节奏）。标签行先剥除。"""
    import re as _re
    import statistics as _st
    t = _re.sub(r"#\S+", "", text or "")
    segs = [_re.sub(r"\s", "", s) for s in _re.split(r"[。！？!?\n]+", t)]
    lens = [len(s) for s in segs if s]
    if len(lens) < 2:
        return None
    mean = _st.mean(lens)
    if mean <= 0:
        return None
    return _st.pstdev(lens) / mean


def _is_cv_eligible(text):
    """★ R747：CV 只对「句子数 ≥3」的文本计算。

    2 个句长算 CV 要么 0 要么极大（纯噪声）；R605 的人类/AI 基线是全文统计量，
    对 2~3 句片段无意义。⚠️ 这只解决"片段内句数"，截断判定在收集处用
    content_chars 做（正文不在遥测里，只能靠长度字段判断 preview 是否被砍）。"""
    import re as _re
    segs = [_re.sub(r"\s", "", s) for s in _re.split(r"[。！？!?\n]+", text or "")]
    return sum(1 for s in segs if s) >= 3


def quality_scan(rows, window=QUALITY_SCAN_WINDOW):
    """对最近 N 篇发布帖的 final_preview 做禁令合规扫描（信息性，非门禁）。
    返回 {"scanned", "fng_anchor", "banned_device", "ai_flavor", "offenders": {...},
          "fng_ban_armed", "fng_violation", "fng_avoided"}。
    R101 前的历史帖命中 FNG 属预期（防线尚未上线），解读时对照时间线。
    R162：fng_ban_active 直录后，"禁令武装 → 新帖避开"的咬合从推断变事实
    （violation>0 即模型无视禁令，是执法升级的实证依据）。"""
    previews = []
    cv_rows = []         # ★ R747/R784：(扫描文本, ts, 是否有全文遥测) ——与 previews 同窗口切片
    mentions = []        # ★ R759：campaign_mention 遥测标记（与 previews 同窗口对齐）
    langs = []           # ★ R803：与 previews/mentions 同窗口对齐的语种（按语种拆提及率）
    for r in rows:
        if not isinstance(r, dict) or r.get("dry_run") is True:
            continue
        if not _is_delivery_outcome(r.get("outcome")):
            continue
        pv = (r.get("final_preview") or "").strip()
        # ★★ R784：**雷达扫描文本优先用发布全文**（final_text，main.py 在发布
        #   前对 final_content 原样落盘）。实测 711 篇发布帖 **100%
        #   content_chars>200**（中位 304）⇒ preview 对每一篇都是截断样本，
        #   短语雷达扫 preview = 只看开头 66%，段2~3 与结尾（campaign CTA
        #   落点、R613 定位的段首 tic）结构性不可见。历史行无该字段 ⇒ 回退
        #   preview（未知不是空串；覆盖率由 full_cov 如实报出，混合窗口的
        #   占比不可跨部署边界直接比较——见渲染层告警）。
        _ft = r.get("final_text")
        _scan = _ft.strip() if isinstance(_ft, str) and _ft.strip() else pv
        _is_full = bool(isinstance(_ft, str) and _ft.strip())
        if pv or _scan:
            # R759：campaign_mention（正文是否提及当期活动，去标签后全文判）——
            # **必须与 previews 同窗口同步追加**（放 if 外会与 previews 错位，
            # 预览为空的行走不到这里——R712 家族：索引对齐错了症状离病因极远）。
            _cm = r.get("campaign_mention")
            # ⚠️ R814 待办：这里**仍读发布时标记**，词表每次升级都会让雷达被旧行
            #   压低 ~24h（R805 实证：真实 90% 被报成 70%）。尝试改成"有 final_text
            #   就按当前词表重算"，但 R759/R803 等 11 处既有测试编码的正是
            #   "面板 = 遥测标记" 的契约（含"标记 True/False 双向都按标记计"），
            #   改面板语义必须连带改这 11 处 ⇒ 留作下一个窗口的**显式决策**，
            #   不在此轮硬改。词表本身已下沉到 campaign_vocab.py（唯一实现）。
            mentions.append(_cm if isinstance(_cm, bool) else None)
            langs.append(r.get("lang"))
            # R758：第 4 元素 = `campaign_cta_tpl` 遥测标记（**全文**判的收敛
            # 模板，main.py 在发布前对 final_content 计算）。preview 只有前
            # 200 字而 campaign CTA 在文尾（用户第七批实测 93% 收敛且在预览
            # 外）⇒ 不带这个标记，雷达对尾部模板结构性失明（R647 盲区）。
            # 历史行无该字段 ⇒ None（未知不是 False，与 fng_ban_active 同纪律）。
            _tpl = r.get("campaign_cta_tpl")
            previews.append((_scan, r.get("fng_ban_active"), r.get("ts"),
                             _tpl if isinstance(_tpl, bool) else None))
            # ★★ R747/R784：CV 可度量条件 = **有全文遥测**（R784 起）。
            #   旧条件是"preview 未截断"（content_chars ≤ len(preview)），而实测
            #   100% 的帖 content_chars>200 ⇒ 旧条件下窗口内可度量样本恒 0
            #   （R747 已如实报"不可度量"）。R605 的人/AI 基线（0.449/0.376）是
            #   **全文**统计量，只有全文样本才与它可比；片段 CV 要么 0 要么极大，
            #   是噪声（R747 亲自证伪过驱动 R743 的那个 0.312）。
            cv_rows.append((_scan, r.get("ts"), _is_full))
    previews = previews[-window:]
    cv_rows = cv_rows[-window:]          # ★ R747：CV 样本与 scanned **同窗口**（首版漏了
                                          # 这条，覆盖率算出 680% 的荒唐数）
    mentions = mentions[-window:]        # ★ R759：mention 样本与 scanned 同窗口切片
    langs = langs[-window:]              # ★ R803：语种与 mention 同窗口切片（错位即口径错）
    cv_full = [p for p, _t, ok in cv_rows if ok and _is_cv_eligible(p)]
    cv_truncated = sum(1 for _p, _t, ok in cv_rows if not ok)
    # ★ R784：全文遥测覆盖率（窗口内）。雷达扫描文本已优先取全文 ⇒ 覆盖率
    #   <100% 时，占比是"全文+preview 混合口径"，跨 R784 部署边界不可直接
    #   比较（近半新帖全文、远半旧帖 preview ⇒ 近半命中天然更高）。
    full_cov = sum(1 for _p, _t, ok in cv_rows if ok)
    out = {"scanned": len(previews), "fng_anchor": 0, "banned_device": 0,
           "ai_flavor": 0, "offenders": collections.Counter(),
           "fng_ban_armed": 0, "fng_violation": 0, "fng_avoided": 0,
           "manip_frame": 0, "burstiness_cvs": [], "flat_desc": 0,
           # R614：实操段套话（别急着/拿稳/插针/回踩/降杠杆）——R592 与 R613 两处
           # 修复的度量面。此前都靠人工 grep 验证，无按帖占比指标。
           "stock_advice": 0,
           # R610：追踪指标的「修复生效」判据。固定窗口有个致命的观测时滞：
           # 一次 prompt 加固（R604）刚上线时，窗口里 15/20 篇仍是加固前的旧稿，
           # 于是面板继续报 50% 命中——看起来像修复无效，实则新帖 0 命中
           # （生产实录：R604 commit 后 5 篇操纵词全 0，仅部署延迟那篇例外）。
           # 这种假阴性会诱导下一轮「再去加固一遍已经修好的东西」，正是本项目
           # 最忌的无数据支撑边际改动。故把同一窗口切成近/远两半分别计数：
           # 近半是修复后的新帖（真实当期水位），远半是修复前（对照基线）。
           # 近半显著低于远半 = 修复生效，两者都高 = 修复无效，判据无歧义。
           "manip_frame_recent": 0, "manip_frame_older": 0,
           "flat_desc_recent": 0, "flat_desc_older": 0,
           # R614：实操段套话的近/远对照（同 manip_frame/flat_desc 口径）。
           "stock_advice_recent": 0, "stock_advice_older": 0,
           # R732：「放量」确认信号收敛（同 flat_desc/stock_advice 口径）。
           "vol_confirm": 0, "vol_confirm_recent": 0, "vol_confirm_older": 0,
           # R734：watch-lead「先看/盯 X 能不能」收敛（第3段模板第三格，track-only）。
           "watch_lead": 0, "watch_lead_recent": 0, "watch_lead_older": 0,
           # R738：「热搜缺席」第2段模板（track-only，0%→22% 新收敛）。
           "hotlist_absent": 0, "hotlist_absent_recent": 0, "hotlist_absent_older": 0,
           # R741：活动 CTA 套话复读（track-only；campaign 信息保留=返佣红线，只追引入句复读）。
           "campaign_cta": 0, "campaign_cta_recent": 0, "campaign_cta_older": 0,
           # R758：campaign CTA **结尾整句模板**收敛（用户第七批粘贴实测 93%）。
           # 与 campaign_cta（引入句，扫 preview）是两个盲区互补的信号：引入句
           # 在前 200 字内可见，结尾整句模板只在文尾 ⇒ 必须靠 main.py 全文遥测
           # 标记（campaign_cta_tpl）才看得见。_cov = 有该字段的行数（历史帖
           # 没有 ⇒ 覆盖率 <100% 时占比只对有遥测的帖子有意义，R747 纪律）。
           "campaign_cta_tpl": 0, "campaign_cta_tpl_recent": 0,
           "campaign_cta_tpl_older": 0, "campaign_cta_tpl_cov": 0,
           # 近/远半窗各自的**有遥测帖数**——占比分母必须用覆盖数而非半窗总数，
           # 否则新旧帖混合窗口里百分比被无遥测的旧帖稀释（R610：同一判据要在
           # 所有消费面一起落地，改一处漏一处等于没改）。
           "campaign_cta_tpl_cov_recent": 0, "campaign_cta_tpl_cov_older": 0,
           # R759：正文活动提及率（campaign_mention 遥测，去标签后全文判）。
           # 与 campaign_cta_tpl 同一套覆盖纪律：历史行无字段 ⇒ None 不计分子分母。
           "campaign_mention": 0, "campaign_mention_recent": 0,
           "campaign_mention_older": 0, "campaign_mention_cov": 0,
           "campaign_mention_cov_recent": 0, "campaign_mention_cov_older": 0,
           # ★ R803：按语种拆分（lang -> {"hit","cov"}）。动机：英文窗口一开，
           #   近 20 篇的语种构成从"全中文"变成"15 en / 5 zh"，聚合提及率从
           #   95% 掉到 60%——读者无法判断是中文崩了还是英文天生低
           #   （实测 zh-CN 2/2=100%、en 9/15=60%）。混合口径 = R731 家族。
           "campaign_mention_by_lang": {},
           # R610：近半的时间跨度（最早/最晚 ts）——判读近半的前提。R629 更正：
           # 原注释写"发布速率约 4~6 篇/天，一次加固上线 1 天后近半仍可能含 4 篇
           # 加固前旧稿"，**该数字是错的**。生产实测自 09-10 起稳定 **12 篇/天**
           # （= MAX_DAILY_POSTS 配额、滚动 24h 最多 13 篇），20 篇窗口 **1.7 天**
           # 滚干净；遥测最早段（09-07~09-11）也是 10 篇/天。**不存在 4~6 篇/天
           # 的生产阶段**，所以"近半含旧稿"的窗口比原以为的**窄得多**（约 1 天
           # 而非 4~5 天）。把这个跨度显性化，读者才能自己判断近半是否已完全
           # 落在修复之后，而不是被一个无信息的百分比误导。
           "recent_span": (None, None),
           # R747：CV 样本的诚实性计数——无全文遥测、不可度量的帖数。
           # 若 burstiness_cvs 远小于 scanned，说明"全文节奏"这一指标当前基本不可度量
           # （正文不在遥测里），此时🎵行必须明说，不得拿片段 CV 冒充全文 CV。
           # ★ R784：口径从"preview 被 200 字截断"改为"无 final_text 全文遥测"
           #   （实测 100% 发布帖 content_chars>200 ⇒ 旧口径下恒 0 可度量）。
           "cv_truncated": cv_truncated,
           "cv_eligible": len(cv_full),
           # ★ R784：窗口内全文遥测覆盖率（雷达扫描文本的口径诚实化）。
           "full_cov": full_cov}
    # 近/远切分点：窗口后一半为「近」（时间上更近=修复后），前一半为「远」（对照）。
    # 奇数窗时近半多 1 篇；窗口 <2 时不切分（两半都留 0，由渲染层不显示对照）。
    _split = (len(previews) + 1) // 2
    for _idx, (pv, ban_active, _ts, _ctpl) in enumerate(previews):
        _is_recent = _idx >= _split
        # R747：该帖是否可度量 CV（preview 未截断）；与 previews 同窗口对齐
        _cv_ok = cv_rows[_idx][2] if _idx < len(cv_rows) else False
        if _is_recent and _ts:
            # _lo 取首次出现、_hi 每次覆盖为最新（previews 已按时间升序）。
            # 两者都写成「None 才赋值」会让 _hi 永远停在第一篇，跨度退化成单点。
            _lo, _hi = out["recent_span"]
            _s = str(_ts)[:16].replace("T", " ")
            out["recent_span"] = (_s if _lo is None else _lo, _s)
        m_fng = _FNG_ANCHOR_RE.search(pv)
        if m_fng:
            out["fng_anchor"] += 1
            # R122：命中明细必须进 offenders——此前 FNG 只计数不落明细，
            # 报表 breakdown 里"装置/AI腔"可见而 FNG 隐身（生产实录：巡检报
            # 16 处命中但明细只有冷水×3，6 个 FNG 锚点命中无处可查）
            out["offenders"][f"FNG锚:{m_fng.group(0)[:12]}"] += 1
        # R162：禁令咬合度量——只统计显式记录了状态的帖子（None=历史帖无字段，不进分母）
        if ban_active is True:
            out["fng_ban_armed"] += 1
            if m_fng:
                out["fng_violation"] += 1
            else:
                out["fng_avoided"] += 1
        for dev in _OVERUSED_DEVICES:
            if dev in pv:
                out["banned_device"] += 1
                out["offenders"][f"装置:{dev}"] += 1
        for w in _AI_FLAVOR_HARD:
            if w in pv:
                out["ai_flavor"] += 1
                out["offenders"][f"AI腔:{w}"] += 1
        # R603：操纵归因叙事——每帖最多计一次（按帖占比，不按词频）。不进 offenders
        # （那是「N 处命中」的硬合规口径），只走独立的 🎭 趋势行，避免两个口径互相污染。
        if any(w in pv for w in _MANIPULATION_FRAME):
            out["manip_frame"] += 1
            out["manip_frame_recent" if _is_recent else "manip_frame_older"] += 1
        # R605：句长 burstiness（节奏方差）——句数≥2 才计入，短帖跳过
        # ★ R747：只在「preview 覆盖全文」（content_chars ≤ 200 未截断）且**句数 ≥3**
        #   的帖上计算——2 句的 CV 是噪声（要么 0 要么极大），且片段 CV 与 R605 的
        #   全文基线（人 0.449/AI 0.376）不可比。被截断的帖一律不计入（见收集处注释）。
        _cv = _sentence_cv(pv) if (_cv_ok and _is_cv_eligible(pv)) else None
        if _cv is not None:
            out["burstiness_cvs"].append(_cv)
        # R607：「利好不涨」描述复读——句中短语，前缀雷达抓不到，单独按帖计一次
        if _FLAT_DESC_RE.search(pv):
            out["flat_desc"] += 1
            out["flat_desc_recent" if _is_recent else "flat_desc_older"] += 1
        # R614：实操段套话复读（别急着/拿稳/插针/回踩/降杠杆）——同 flat_desc 口径，
        # 每帖最多计一次。这是 R592 与 R613 两处 prompt 修复唯一的度量面。
        if _STOCK_ADVICE_RE.search(pv):
            out["stock_advice"] += 1
            out["stock_advice_recent" if _is_recent else "stock_advice_older"] += 1
        # R732：「放量」作确认信号的收敛——同 flat_desc 口径，每帖最多计一次。
        # 这是 R732 prompt 修复（去领头示范词 + 给确认维度菜单）唯一的度量面。
        if _VOL_CONFIRM_RE.search(pv):
            out["vol_confirm"] += 1
            out["vol_confirm_recent" if _is_recent else "vol_confirm_older"] += 1
        # R734：watch-lead「先看/盯 X 能不能」收敛——第3段模板第三格，同口径按帖计一次。
        if _WATCH_LEAD_RE.search(pv):
            out["watch_lead"] += 1
            out["watch_lead_recent" if _is_recent else "watch_lead_older"] += 1
        # R738：「热搜缺席」第2段模板——同口径按帖计一次（track-only）。
        if _HOTLIST_ABSENT_RE.search(pv):
            out["hotlist_absent"] += 1
            out["hotlist_absent_recent" if _is_recent else "hotlist_absent_older"] += 1
        # R741：活动 CTA 套话复读——同口径按帖计一次（track-only）。
        if _CAMPAIGN_CTA_RE.search(pv):
            out["campaign_cta"] += 1
            out["campaign_cta_recent" if _is_recent else "campaign_cta_older"] += 1
        # R758：活动 CTA **结尾整句模板**收敛——读全文遥测标记（不是扫 preview）。
        # None（历史帖无字段）不计分子也不计分母：宁可口径收窄，不可把"未观测"
        # 当"未命中"（R747：观测指标的量测口径要先自证）。
        if _ctpl is not None:
            out["campaign_cta_tpl_cov"] += 1
            out["campaign_cta_tpl_cov_recent" if _is_recent
                else "campaign_cta_tpl_cov_older"] += 1
            if _ctpl:
                out["campaign_cta_tpl"] += 1
                out["campaign_cta_tpl_recent" if _is_recent
                    else "campaign_cta_tpl_older"] += 1
        # R759：正文活动提及率——同 _ctpl 覆盖纪律（None 不计分子分母）。
        # 与 cta_tpl 的读法差异：这是**率**不是收敛——cta_tpl 是"坏模板命中"，
        # 这是"活动还提不提"（R758 条件句菜单可能把正文提及压没，而标签注入
        # 只保归因不保互动——两个口径必须分列，R619 无消费面=没修）。
        _cm = mentions[_idx] if _idx < len(mentions) else None
        if _cm is not None:
            out["campaign_mention_cov"] += 1
            out["campaign_mention_cov_recent" if _is_recent
                else "campaign_mention_cov_older"] += 1
            if _cm:
                out["campaign_mention"] += 1
                out["campaign_mention_recent" if _is_recent
                    else "campaign_mention_older"] += 1
            # ★ R803：同一窗口、同一 None 覆盖纪律下按语种分桶。
            _lg = (langs[_idx] if _idx < len(langs) else None) or "?"
            _b = out["campaign_mention_by_lang"].setdefault(_lg, {"hit": 0, "cov": 0})
            _b["cov"] += 1
            if _cm:
                _b["hit"] += 1
    out["offenders"] = dict(out["offenders"])
    return out


# R124：开场指纹雷达——把 R104（"先泼盆冷水"三犯）与 R121（"刚刚"10 帖 3 次）
# 的人工发现过程产品化：自动扫描近期开场句的共享前缀，新指纹成形前预警。
# 只产预警不做禁令（自动禁令有误杀风险，禁令仍走 main.py 的窗口/永久机制）。
_FINGERPRINT_WINDOW = 10
_FINGERPRINT_MIN_HITS = 3
_ARTICLE_HEADER_RE = re.compile(r"^[一二三四五六七八九十]、")

# R302：永久失败拒因标记 → 人类可读原因。标记文本是 main.py failover 循环里
# _breaker_record_permanent 两个调用点写死的 fail_reason 前缀（[credit 24h] =
# 账户余额/额度耗尽、[permanent 24h] = 模型下架/404），test_core 的 R300/R301
# 用例以字面量锁了 main 侧；这里是报表侧的独立副本，故意只认这两类**真·24h 永久
# 冷却**——[router 404] 走指数退避（会自愈、非永久）、[rate-limit] 是节奏问题，
# 都不算永久失败，不进本面。main 若改标记文本，其自身 R300/R301 用例先红。
_PERMANENT_FAIL_TAGS = (
    ("[credit 24h]", "余额/额度耗尽"),
    ("[permanent 24h]", "模型下架/404"),
)


def _extract_opener(preview):
    """R293：从回执预览取开场句——长文分节头（"一、发生了什么"）不是开场句，
    跳过取首个正文段（与 main.py _recent_openers 的 R121 修复同语义）。
    opener_fingerprint 与首段钩子普查（R293）共用，保口径不漂移。"""
    pv = (preview or "").strip()
    if not pv:
        return ""
    for seg in (s.strip() for s in re.split(r"[。\n]", pv)):
        if not seg:
            continue
        if _ARTICLE_HEADER_RE.match(seg):
            continue
        return seg
    return ""


def _extract_body_opener(preview):
    """R600：取开场句之后第二个正文段的首句——「我猜这波是主力…」这类分析段
    开场是开场雷达（_extract_opener 只看第一段）的盲区：R596 实录「我猜」从 0%
    猛升到最近 30 篇 47%、几乎全在第 2 段开头，dashboard 全程没报、靠人工读
    final_preview 才发现。把分析段开场也纳入指纹扫描，补上这块盲区。
    长文分节头（"一、发生了什么"）不是正文段，跳过。"""
    pv = (preview or "").strip()
    if not pv:
        return ""
    segs = []
    for seg in (s.strip() for s in re.split(r"[。\n]", pv)):
        if not seg or _ARTICLE_HEADER_RE.match(seg):
            continue
        segs.append(seg)
        if len(segs) >= 2:
            break
    return segs[1] if len(segs) >= 2 else ""


def _cluster_openers(openers, min_hits):
    """共享前缀聚簇（opener_fingerprint 与 body_fingerprint 共用，保口径不漂移）。
    4 字簇优先，2 字簇仅在其不是任何 4 字簇前缀时才报（去重：同簇只报最长）。
    R131：2 字簇要求词边界——"Bitwise/BitGo"共享的"Bi"只是词的前半，不是指纹；
    "刚刚,$SHIB"/"刚刚 Solana"的"刚刚"后接标点/空格才是完整领词。边界=第 3 字符
    非 ASCII 字母数字（CJK 跟随算边界："刚刚看涨"就是"刚刚"领句）。
    R601：$挂件/币代码前缀不是文风指纹——「$XRP 现在报…」「$XRP Ledger 销毁…」
    「$XRP现价…」三条开场各不相同，只是热门币 $XRP 连续领头（内容集中度，不是
    套路复读）；而账号本就「追踪热门币种」会让 BTC/XRP/SHIB 反复打头，不排除就会
    让币名噪音淹没真·文风指纹（我猜/多数人/全网）。前缀去掉可选 $ 后若纯 ASCII 字母
    （币代码/实体名 XRP/BTC/Bitwise）即视为实体名、不报，与 R131 实体名不算指纹同理。"""
    def _lead_word_boundary(opener: str) -> bool:
        nxt = opener[2:3]
        return nxt == "" or not (nxt.isascii() and nxt.isalnum())

    def _is_entity_prefix(prefix: str) -> bool:
        core = prefix[1:] if prefix.startswith("$") else prefix
        return len(core) >= 2 and core.isascii() and core.isalpha()

    from collections import Counter
    alerts = {}
    clusters4 = {p: c for p, c in
                 Counter(o[:4] for o in openers if len(o) >= 4).items()
                 if c >= min_hits and not _is_entity_prefix(p)}
    alerts.update(clusters4)
    for p, c in Counter(o[:2] for o in openers
                        if len(o) >= 2 and _lead_word_boundary(o)).items():
        if c >= min_hits and not _is_entity_prefix(p) and not any(p4.startswith(p) for p4 in clusters4):
            alerts[p] = c
    return dict(sorted(alerts.items(), key=lambda kv: -kv[1]))


def _collect_segments(rows, extractor, window):
    """按投递口径从近及远收集 extractor 产出的非空段（dry_run/非投递跳过）。"""
    out = []
    for r in reversed(rows if isinstance(rows, list) else []):
        if not isinstance(r, dict) or r.get("dry_run") is True:
            continue
        if not _is_delivery_outcome(r.get("outcome")):
            continue
        seg = extractor(r.get("final_preview"))
        if seg:
            out.append(seg)
        if len(out) >= window:
            break
    return out


def opener_fingerprint(rows, window=_FINGERPRINT_WINDOW, min_hits=_FINGERPRINT_MIN_HITS):
    """抽最近 N 帖开场句的首 2/4 字前缀，同一前缀 ≥min_hits 次即报预警。
    长文分节头（"一、发生了什么"）不是开场句，跳过取正文段（与 main.py
    _recent_openers 的 R121 修复同语义）。返回 {"scanned", "alerts": {前缀: 次数}}。"""
    openers = _collect_segments(rows, _extract_opener, window)
    return {"scanned": len(openers), "alerts": _cluster_openers(openers, min_hits)}


def body_fingerprint(rows, window=_FINGERPRINT_WINDOW, min_hits=_FINGERPRINT_MIN_HITS):
    """R600：第二正文段（分析/观点段）开场的共享前缀预警——与 opener_fingerprint
    同口径同阈值，只是扫 _extract_body_opener。补开场雷达只看第一段的盲区
    （R596「我猜这波是主力」47% 复读就藏在这里）。"""
    bodies = _collect_segments(rows, _extract_body_opener, window)
    return {"scanned": len(bodies), "alerts": _cluster_openers(bodies, min_hits)}


def _extract_ending(preview):
    """R613：取最后一个正文段的首句（跳过 #标签行 与长文分节头）。

    结尾段此前**完全不在指纹雷达覆盖范围内**（开场雷达扫第一段、body_fingerprint
    扫第二段），而这里是 R598 点出的「ENDING 是最后一个发整句的池」——模型在结尾
    最放松、也最容易把模板整句抄出来。实证：全史「庄家这步」×17 做结尾段开头
    （09-13~09-23，全是 R598 之前的旧帖，已修复），这个指纹从诞生到消失全程没有
    任何雷达报过，靠人工翻 ending_style 才看见。第三块盲区，同 R600 补齐。
    """
    pv = (preview or "").strip()
    if not pv:
        return ""
    paras = [p.strip() for p in pv.split("\n") if p.strip()]
    # 从后往前找第一个非标签段（#Write2Earn #BinanceSquare #XXX 这类整行标签）
    for para in reversed(paras):
        if para.lstrip().startswith("#"):
            continue
        if _ARTICLE_HEADER_RE.match(para):
            continue
        for seg in (s.strip() for s in re.split(r"[。\n]", para)):
            if seg and not _ARTICLE_HEADER_RE.match(seg):
                return seg
        return ""
    return ""


def ending_fingerprint(rows, window=_FINGERPRINT_WINDOW, min_hits=_FINGERPRINT_MIN_HITS):
    """R613：结尾段开场的共享前缀预警——与 opener/body_fingerprint 同口径同阈值，
    只是扫 _extract_ending。补上「结尾段无雷达」这块盲区。"""
    endings = _collect_segments(rows, _extract_ending, window)
    return {"scanned": len(endings), "alerts": _cluster_openers(endings, min_hits)}


def _all_segment_openers(preview):
    """R614：取全部正文段的首句（跳过 #标签行 与长文分节头），按出现顺序返回。
    与 _extract_opener/_extract_body_opener/_extract_ending 各取一个固定位置不同，
    这里要全段——用来按「段落位置」分别聚簇，把固定位置之间的盲区一次补全。"""
    pv = (preview or "").strip()
    if not pv:
        return []
    out = []
    for para in (p.strip() for p in pv.split("\n")):
        if not para or para.lstrip().startswith("#"):
            continue
        if _ARTICLE_HEADER_RE.match(para):
            continue
        for seg in (s.strip() for s in re.split(r"[。\n]", para)):
            if seg and not _ARTICLE_HEADER_RE.match(seg):
                out.append(seg)
                break
    return out


def mid_segment_fingerprint(rows, window=_FINGERPRINT_WINDOW, min_hits=_FINGERPRINT_MIN_HITS):
    """R614：**中间段落位置**的指纹预警——按 (段落位置, 首句前缀) 聚簇。

    为什么需要它：opener_fingerprint 扫第 1 段、body_fingerprint 扫第 2 段、
    ending_fingerprint 扫最后一段，三个都是**硬编码固定位置**。生产帖正文 2~7 段
    （实测 4 段占 168/291 为绝对主体），于是第 3 段（实操段）及更靠后的中间段
    一直在覆盖范围外。而这里恰是内容收敛的重灾区：
      - R592 点名的「现货拿稳/插针/回踩」全史 22%/27%/32%，全在第 3 段
        （靠人工读样本才发现，雷达全程沉默；该批已被 R592 修掉，近 30 篇降到 0~3%）
      - R613 的「别急着」67% 也在第 3 段（同样是人工搜出来的，不是雷达报的）
    即：三个固定位置雷达各自补过一次盲区，但「固定位置之间」这个结构性缺口没人补。
    本函数按位置聚簇，任何中间位置成形即报，不依赖运营者想到「还有第 3 段没扫」。

    只报中间位置（索引 ≥2 且非该帖末段）——首两段与末段各有专属雷达与专属标签，
    重复报会让同一指纹在 dashboard 出现两行。返回 {位置: {前缀: 次数}}。
    """
    from collections import Counter
    # 先按窗口取足 delivery 行（与 _collect_segments 同口径：窗口数的是帖，不是段），
    # 再聚簇——否则「段数不足就 continue」会把窗口检查一起跳过，扫描数虚高。
    recent = []
    for r in reversed(rows if isinstance(rows, list) else []):
        if not isinstance(r, dict) or r.get("dry_run") is True:
            continue
        if not _is_delivery_outcome(r.get("outcome")):
            continue
        recent.append(r)
        if len(recent) >= window:
            break
    by_pos = {}
    for r in recent:
        segs = _all_segment_openers(r.get("final_preview"))
        if len(segs) < 4:
            continue  # 2~3 段的帖：第 3 段就是末段，已被 ending_fingerprint 覆盖
        for pos in range(2, len(segs) - 1):
            by_pos.setdefault(pos, []).append(segs[pos])
    out = {}
    for pos, openers in sorted(by_pos.items()):
        alerts = _cluster_openers(openers, min_hits)
        if alerts:
            out[pos] = alerts
    return {"scanned": len(recent), "alerts": out}



def _num(v):
    """宽容数字：int/float/数字字符串 -> float，否则 None。
    NaN/inf 一律拒收（JSON 的 NaN 非标准但能解析，放进来会毒化整组平均数）。"""
    if isinstance(v, bool):
        return None
    f = None
    if isinstance(v, (int, float)):
        f = float(v)
    elif isinstance(v, str):
        try:
            f = float(v.strip())
        except (ValueError, AttributeError):
            return None
    if f is None or not math.isfinite(f):
        return None
    return f


# ⚠️ ★★★ **注解必须用内置泛型，不要用 `typing.Dict`**（2026-10-06 实测）：
#   这行原本写 `Dict[str, tuple]` 而本模块**没有 import typing**
#   ⇒ Python 3.14 静默通过、**3.11（CI 版本）直接炸 import**
#     NameError: name 'Dict' is not defined
#   ⇒ 由 `test_scripts_import_clean` 的**子进程导入**抓出
#     （该守卫正是为此存在，我之前只在 3.14 上跑，从未在 3.11 验证）
# ⇒ 正确写法：`dict[str, tuple]`（3.9+ 内置，无需导入）
_PURE_TICKER_CACHE: dict[str, tuple] = {}


def _pure_ticker_pool():
    """R648：标题"纯名"检测用的币种集合（进程内缓存）。

    ⚠️ **覆盖面小于织入覆盖面，缺口的数字必须如实呈现**：
    - 织入侧 `_weave_cashtags` 用的是**币安全交易对池**（生产 505 个）；
    - 检测侧只认**已落过盘**的币——`token_engagement.json`（R608 浏览加权表）
      的键 ∪ 一组高频兜底。
    ⇒ 标题里出现冷门币（不在表内）的纯名**检测不到**，
    `title_pure_ticker` 因此是**下界估计**。

    为什么不用交易对池：报表层是离线工具，`SymbolValidator` 在main.py
    里会发起网络请求（/exchangeInfo），报表不该为此依赖网络
    （R285 已记录"本机无法访问 binance.com 域名"——那会让整份报表直接失效）。
    宁可覆盖面小而诚实，也不覆盖面大而脆。

    实测影响：硬编码 6 币时 13 篇纯名只检出 6 篇（漏 7）；改用本池后
    覆盖面扩到 13 币（生产实测 token_engagement 有 13 个键）。
    """
    if "pool" in _PURE_TICKER_CACHE:
        return _PURE_TICKER_CACHE["pool"]
    # ★ R960：种子不能只有六个币。`metrics.jsonl` 被 rotate_metrics_if_needed
    #   裁到最近 5000 行 ⇒ 基线表的联表面只覆盖约三周，帖一滑出窗口，该币就
    #   整条从表里消失（换版实测：COMP 从 n=1/中位 160 直接不见了）。检测池若
    #   只跟文件走，覆盖面会随窗口滑动**静默变窄**——而 R648 的契约是"生产标题
    #   里出现过的纯名必须被检出" ⇒ 把 R648 记录在案的那几个生产币钉进种子。
    pool = {"BTC", "ETH", "XRP", "SOL", "DOGE", "BNB", "SHIB", "ZEC", "COMP"}
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "..", "token_engagement.json"),
                  encoding="utf-8-sig") as f:
            data = json.load(f)
        toks = data.get("tokens") if isinstance(data, dict) else None
        if isinstance(toks, dict):
            pool |= {str(t).upper().replace("$", "") for t in toks if t}
    except (OSError, ValueError):
        pass
    # 去掉误入的非代币键（USDC 是稳定币，R316 契约不做挂件）
    pool -= {"USDC", "USDT", "BUSD", "FDUSD", "TUSD"}
    res = tuple(sorted(pool))
    _PURE_TICKER_CACHE["pool"] = res
    return res


def load_content_stats(path=None):
    """R285：读 content_stats.jsonl（import_content_stats.py 的产物）→
    {content_id: {"views":int,"likes":int,"comments":int}}。文件缺失/损坏返回
    空 dict——没有互动数据时报表整块不渲染（零噪音，同"停放的源"惯例）。"""
    if path is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "..", "content_stats.jsonl")
    out = {}
    try:
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                cid = r.get("content_id")
                if not cid:
                    continue
                rec = {}
                for k in ("views", "likes", "comments"):
                    v = r.get(k)
                    if isinstance(v, int) and v >= 0:
                        rec[k] = v
                # R641：快照时刻。**归因必需字段，不是元数据**——
                # content_stats 是每日一次性快照累积覆盖，同一文件里 09-27 的帖
                # 已累积 5 天而 10-01 的帖只有 1 天。缺了它就无法把"曝光时长"
                # 与"帖子的吸引力"分开，而绝对浏览量里两者是叠加的（详见
                # _exposure_days 与 R641 报告）。缺失时 rec 无 snap_ts，
                # 下游按"曝光时长未知"处理（不静默当成 0，那会让所有样本
                # 落进分母最脏的桶）。
                snap = _parse_iso(r.get("ts"))
                if snap is not None:
                    rec["snap_ts"] = snap
                if rec:
                    out[str(cid)] = rec
    except OSError:
        return {}
    return out


_STATS_CACHE = {"loaded": False, "data": {}}


def _parse_iso(raw):
    """ISO8601 → aware datetime；不可解析返回 None。

    R641：naive 时间**按 UTC 补tzinfo**，不静默丢弃。content_stats 的 ts
    生产实测全带 Z，而 metrics.jsonl 侧也带 +00:00；真正的风险是将来 CSV
    里出现无时区时间。若直接丢样本，那会让归因分母无声变小（R617
    「未核实不是通过」的同源问题）——宁可算错一个可加 tz 的时刻，
    也不要丢掉整条观测。
    """
    if not raw:
        return None
    try:
        t = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t


def _exposure_days(row_ts, snap_ts):
    """帖已曝光的天数（快照时刻 - 发布时刻），最小 0。

    R641 核心口径。**浏览量是累积量，不是速率**——同一份快照里，
    5 天前的帖和 1 天前的帖放在一起比绝对值，比的是"活了多久"而不是
    "写得好不好"。实测（n=59，唯一快照 2026-10-02T04:00Z）：
    09-27 的帖累积 5.7 天、10-01 的只有 1.0 天，按绝对值排会把老帖
    系统性排到前面。

    返回 None 表示**曝光时长未知**（ts 或 snap_ts 缺失/不可解析/快照早于
    发布）。刻意不返回 0——0 会被当作"刚发布、浏览量低"参与排序，把
    缺数据伪装成一个观测（R612：沉默不是通过）。
    """
    if not isinstance(row_ts, str) or snap_ts is None:
        return None
    pub = _parse_iso(row_ts)
    if pub is None:
        return None
    return max(0.0, (snap_ts - pub).total_seconds() / 86400.0)


def _stats_lookup(cid):
    """R285：content_stats 进程内懒加载缓存（一次读盘，后续 join 零 IO）。"""
    if not _STATS_CACHE["loaded"]:
        _STATS_CACHE["data"] = load_content_stats()
        _STATS_CACHE["loaded"] = True
    if not cid:
        return None
    return _STATS_CACHE["data"].get(str(cid))


# R659：**修复上线时刻**（UTC ISO）。该时刻之前发布的稿是**旧稿**——
# 它们的违规数不代表修复效果，只是历史残留。此前护栏写"R643 修复后应为 0"
# 却在旧稿上算出 69% ⇒ 读起来像"修复无效"，**这是误读**：
# 修复只对**上线后新发的稿**生效，上线后若恰逢配额满（不发帖），
# 分母为 0，护栏**必须说"暂无新样本"而不是"违规率仍高"**。
#
# ⚠️ 时刻来源是 git 提交时间（本地可取，不引网络依赖——R285/R646 同款理由）。
# 取不到时**返回 None**，下游必须显式渲染"无法分层"，
# **不得静默沿用旧稿口径**（那正是本条要修的问题）。
_FIX_LIVE_ISO = "2026-10-05T00:07:00+00:00"
_FIX_LIVE_TS = None


def _fix_live_ts():
    """R659：解析修复上线时刻。失败返回 None（调用方须显式处理）。"""
    global _FIX_LIVE_TS
    if _FIX_LIVE_TS is None:
        _FIX_LIVE_TS = _parse_iso(_FIX_LIVE_ISO) or False
    return _FIX_LIVE_TS or None


def _is_post_fix(row, fix_ts):
    """该行是否发布于修复上线之后。

    `fix_ts` 为 None（无法分层）时**返回 None** 表示"不可判定"——
    调用方须把它与"旧稿""新稿"**三者分开**渲染（R612：沉默不是通过）。
    """
    if fix_ts is None:
        return None
    t = _parse_iso(row.get("ts"))
    if t is None:
        return None
    return t >= fix_ts


def load_token_engagement(path=None):
    """R612：读 token_engagement.json（R608 浏览加权表）→ {"min_n":int, "tokens":
    {TOK: {"n":int,"median_views":int}}}。缺失/损坏返回空 dict——报表整块不渲染。

    这张表此前**零消费面**：main.py 用它加权，但没有任何报表告诉运营者
    「哪些币在表内（会被 ±5）、哪些被 min_n挡在表外」。于是R608 最关键的一个
    后果完全不可见——见R612 反馈回路分析。
    """
    if path is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "..", "token_engagement.json")
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    toks = data.get("tokens")
    if not isinstance(toks, dict):
        return {}
    out = {}
    for t, rec in toks.items():
        if not isinstance(rec, dict):
            continue
        n = rec.get("n")
        mv = rec.get("median_views")
        if isinstance(n, int) and isinstance(mv, (int, float)) and mv >= 0:
            out[str(t).upper().replace("$", "")] = {"n": n, "median_views": int(mv)}
    mn = data.get("min_n")
    return {"min_n": mn if isinstance(mn, int) else 4, "tokens": out}


def _bucket_line(buckets, top=None):
    """R285：{桶名: [浏览样本]} → "名 中位×n" 串（按中位数降序，样本 <3 标注小样本）。

    R610：排序键与展示值一起改用中位数。此前按均值排、也按均值显示——
    四个归因桶的实测排名因此全被单篇爆款改写（开场钩子「内幕爆料腔」样本
    [10,86,93,111,453] 均值 151 排第一、中位仅 93 排第三；「上午6-12」时段
    均值 163 第一、中位 116 第三，而它恰好含全场两个最大离群值 414/453）。
    这些桶的用途是「下一轮 prompt 该往哪调」，按均值调等于追噪声。
    与 R609 同一判据，只把落点从加权层补到报表层——R609 当时靠人工重算
    才发现，产品化后无需再人工。
    展示值同步换成中位：只改排序不改显示会让「151 排在 99 后面」这种自相
    矛盾的面板继续骗人（读者会以为排序坏了，或反向去信那个均值）。

    R641：桶里装的是**日均浏览速率**（views/曝光天数），标签里的"浏览中位"
    相应改为"速率中位"——口径变了标签必须跟着变，否则读者会拿它和别处的
    绝对浏览量比（同R610「展示值与排序键必须同口径」）。
    """
    if not buckets:
        return ""
    items = sorted(buckets.items(), key=lambda kv: -statistics.median(kv[1]))
    if top:
        items = items[:top]
    parts = []
    for name, vals in items:
        med = statistics.median(vals)
        mark = "（小样本）" if len(vals) < 3 else ""
        parts.append(f"{name} {med:.0f}×{len(vals)}{mark}")
    return " · ".join(parts)


# R642：归因桶的显著性判据。
#
# 动机（生产实测 n=59、唯一快照 2026-10-02T04:00Z）：把每个归因桶的样本
# 与全体样本做置换检验后，**时段/体裁/来源/开场/人设/结尾/实操角度七个维度
# 全部不可与随机区分**（单侧 p 最小 0.040，七个维度一起看远超 Bonferroni
# 阈值 0.05/7≈0.007）。而面板把它们并排展示、逐行标着浏览中位——读起来
# 就是"内幕爆料腔 115 比痛点直击 71 高 62%"，仿佛是调prompt 的依据。
#
# 这正是 R622 撞过的墙：拿一个当前样本里**不成立**的差异去改排序/预算。
# 面板的职责不是给出排名，而是** telling 该不该据此行动**。所以：
#   - 差异显著 → 才允许排序展示，并标 ✅；
#   - 不显著 → 仍展示各桶（覆盖面对运营有用），但整行标 ⚪不可区分，
#     并显式写明「不可据此调 prompt」，把"沉默"换成一句可执行的判读。
#
# 用置换检验而非 t 检验：桶样本 4~26 且右偏（浏览是长尾计数分布），
# 均值±标准差假设不成立。置换检验对分布形状无假设。
_MIN_POOL = 8      # 全体样本少于这个数，任何比较都无意义
_MIN_BUCKET = 4    # 单桶样本下限，低于此不参与判读
_PERM_ITERS = 2000


def _bucket_significance(buckets):
    """桶间差异能否与随机区分 → (显著桶名集合, 检验说明)。

    对每个桶做单侧置换：H0 = "该桶的样本是从全体里随机抽的"，统计量 =
    桶中位数 - 全体中位数。返回 p<0.05 的桶名集合。

    **不修正多重比较**，而是把"检验了多少个桶"如实报给渲染层。理由：
    Bonferroni 会让 n=59 的样本几乎必然全部不显著，而运营需要的不是
    "严格意义上的显著"，而是"**这个差异是不是噪声**"。给出原始 p 与
    维度数，由读者/下一轮决定是否当作真信号——这比替他们做决定更安全，
    也避免把"7 个维度都在测"这件事藏起来（R614的告警预算纪律）。
    """
    if not buckets:
        return set(), ""
    pool = [v for vals in buckets.values() for v in vals]
    if len(pool) < _MIN_POOL:
        return set(), f"（样本仅 {len(pool)}，不做显著性检验）"
    pool_med = statistics.median(pool)
    rng = random.Random(20261004)  # 固定种子：同一份数据每次跑结论一致
    sig = set()
    tested = 0
    for name, vals in buckets.items():
        if len(vals) < _MIN_BUCKET:
            continue
        tested += 1
        obs = statistics.median(vals) - pool_med
        if obs <= 0:
            continue  # 只判"高于全体"，低于全体不构成"该往这调"的理由
        n = len(vals)
        hits = 0
        for _ in range(_PERM_ITERS):
            samp = [pool[rng.randrange(len(pool))] for _ in range(n)]
            if statistics.median(samp) - pool_med >= obs:
                hits += 1
        if (hits + 1) / (_PERM_ITERS + 1) < 0.05:
            sig.add(name)
    note = f"（{tested} 个桶做单侧置换检验）" if tested else "（无桶达最小样本）"
    return sig, note


# ★★★ R974：**高浏览窗单点定义**（北京小时，左闭右开）。
#   与 main.py `_in_low_hour_pref_window`（`8 <= _bj_hour_now(now) < 10`）同口径——但
#   本脚本**不 import main**（独立运行、读 metrics 的纯只读报表）⇒ 只能在这里再写一份。
#   此前报表里有 **4 处** 仍在用「北京 06–12」（R706 之前的老口径：bar `by_hour_sel`、
#   `quota_window_occupancy` 的 pref/other、last_slot_pref、slot_release_pref_share）
#   ⇒ 报表文字写着新的 09-12/08-10、算出来的却是旧的 6–12 点窗：**文字与计算打架**（R731 家族）。
#   ⇒ 收成 `_PREF_HOUR_LO / _PREF_HOUR_HI` 两个常量 + `_in_pref_hour()`，测试锁定与 main 一致。
_PREF_HOUR_LO, _PREF_HOUR_HI = 8, 10


def _in_pref_hour(h) -> bool:
    """该北京小时是否落在高浏览窗（北京 08–10；R973 实测窗口）。"""
    return (isinstance(h, int) and not isinstance(h, bool)
            and _PREF_HOUR_LO <= h < _PREF_HOUR_HI)


def _hour_bucket(h):
    """北京小时 → 时段桶（内容受众以中文用户为主，按本地作息分四档）。"""
    if not isinstance(h, int) or not (0 <= h <= 23):
        return None
    if h < 6:
        return "凌晨0-6"
    if h < 12:
        return "上午6-12"
    if h < 18:
        return "下午12-18"
    return "晚间18-24"


def load_rows(path):
    """返回 (rows, bad_lines)：坏行跳过计数。
    utf-8-sig：Windows 下编辑器手碰过的文件常带 BOM，不吃掉它首行必被判坏。"""
    rows, bad = [], 0
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if isinstance(obj, dict):
                rows.append(obj)
            else:
                bad += 1
    return rows, bad


def _is_delivered(row):
    plats = row.get("platforms")
    return isinstance(plats, list) and len(plats) > 0


def _is_delivery_outcome(outcome) -> bool:
    """与 cost_analysis.is_delivery_outcome / main._is_delivery_outcome 同语义（R211/R572）：
    binance_published*、video_published 与副平台 *_delivered* 都算投递成功；
    already_delivered 是幂等跳过标记，排除。"""
    o = str(outcome or "")
    if o.startswith("binance_published") or o == "video_published":
        return True
    if o == "already_delivered":
        return False
    return o.endswith("_delivered") or o.endswith("_delivered_cache_failed")


# "真正进入 LLM 尝试"的 outcome 集合。R6 补入 publish_failed：该行是
# "LLM 生成成功、但投递失败"的留痕，platforms 为空时既不算投递也不算拒稿，
# 旧口径会把整条故事从分母里漏掉 → 发布全挂也显示 100% 成功率。
ATTEMPT_OUTCOMES = ("llm_rejected", "llm_failed", "llm_success", "publish_failed")


def summarize(rows):
    """聚合成嵌套计数，调用方只读不写"""
    # R659：修复上线时刻（解析失败为 None ⇒ 护栏显式报"无法分层"）
    _ftz = _fix_live_ts()
    # R670：挂件降格上线时刻**从数据推导**（上限可配，写死会失真）
    # ⚠️ 存进 `s` 而不是全局变量——全局会被下一次调用污染（R621 变体）
    _cap_since = _derive_widget_cap_since(rows)
    s = {
        "widget_cap_since": _cap_since,
        "total": len(rows),
        "by_outcome": collections.Counter(),
        "by_hour": collections.Counter(),
        # R343：投递篇分周（0=周一）——weekday_bj 与 by_hour 同源同粒度，此前
        # 只有 hour_bj 有出口（分时 + 时段均浏览），周维静默；周末/工作日节奏与
        # 缺勤日不可查。写侧 base 每行都写（1542/1542），零消费=写侧无出口。
        "by_weekday": collections.Counter(),
        "by_source": collections.Counter(),
        "by_provider": collections.Counter(),
        "by_token": collections.Counter(),
        "images": 0,
        "image_tiers": collections.Counter(),
        # R673：**源文有无原图**（区分"没图"与"有图但拉取失败"）
        # ★ 两者处置完全相反：前者只能自绘（**不是缺陷**），
        #   后者是**缺陷要修** ⇒ 混在一个 `tier` 里就是**无法处置**。
        "hri_n": 0, "hri_yes": 0,
        "zero_widget_posts": 0,
        # R670：**挂件额度使用率**分布（正文侧）。
        # ★ 为什么要有这一面：零挂件告警（R123）只答"有没有失守"，
        #   **不答"额度用满了吗"**——生产实测**92% 的帖只用 1~2 个**
        #   （上限 3），单看零挂件=0 一切正常，读者无法判断这是
        #   "源文只提一个币"（正常）还是"漏织了"（缺陷）。
        # ⇒ 本行给分布 + 三条已核实结论，避免下轮重复排查（R670）。
        # R672：**最长段落汉字数**分布（`para_max_cjk`）。
        # ★ 为什么必须有这一面（R671 实测得出的结论）：
        #   段数**已达标**（中位 3~4 段、89% 有换行）⇒ "分段"这个维度没病；
        #   真正的差距在**每段太长**：段均 36、**p90 61** 汉字，
        #   >60 占 10%、>80 占 3%；而人工范文段均**26 汉字**。
        #   手机端一屏读不完 60 字 ⇒ 这是**真实的划走原因**（R644 同源）。
        # ⚠️ **不能只靠 `final_preview`**（R647盲区）：它只存前 200 字，
        #   尾部段落不可见 ⇒ 永远只能看见"前几段够长" ⇒ 假达标。
        "para_max_n": 0, "para_max_sum": 0, "para_max_over60": 0,
        # R672b：**复读指纹**（prompt 已预防，此处验证是否奏效）
        "fp_n": 0, "fp_p3_yes": 0, "fp_n4": 0, "fp_p4_yes": 0,
        "para_max_over80": 0,
        # R670：widget_hist 只统计 R367 降格上线之后的分布。降格前的老稿
        # `widget_count` 可达 12（当时逻辑还不存在）⇒ 混进分布会让
        # 护栏显示"4/8/12 个"⇒ **读者误以为降格没生效**（R659 陷阱）。
        # ⚠️ 上线时刻（widget_cap_since）**在 dict 字面量开头已赋真实推导值**
        #   （见本函数上方的 `_cap_since`）——**此处绝不能再写一次键**：dict
        #   字面量里后一个同名键覆盖前一个，曾因重复写 `""` 把该字段变成
        #   恒为空的死字段、配套测试沦为恒真断言（R764 抓到）。
        # ⚠️ 存在 s 里而非全局变量：全局会被**下一次 summarize 调用污染**
        #   （R621纪律 18 的变体）⇒ 测试间与多次调用会互相串味。
        "widget_hist": collections.Counter(),
        "widget_hist_new": collections.Counter(),
        # R610：稳定币-only 零挂件（合规，不告警）——与上面失守桶分开计数，
        # 报表显性列出，避免"告警消失"被误读成观测被关掉。
        "zero_widget_stablecoin_only": 0,
        "zero_tag_posts": 0,
        # R284：活动标签返佣归因覆盖（保底双标签之外的创作激励活动标签）
        "campaign_tag_evaluated": 0,
        "campaign_tag_covered": 0,
        "campaign_tag_zero_fresh": 0,
        # R291：显式活动标签直方图（注入原文，回答"实际在参加哪个活动"）
        "campaign_tags": collections.Counter(),
        # R612：浏览加权表覆盖审计——表内/表外币的首标的发布量与浏览基线。
        # 动机见 render_text：该表按 min_n 过滤，而样本量 n 本身由"我们发了多少篇"
        # 决定，于是高浏览币（发得少→n 小）被挡在表外、低浏览币（发得多→n 大）
        # 留在表内被罚——一个自我强化的回路，此前零可见性。
        "eng_boost": None,
        # R285：浏览/互动 join（content_id × content_stats.jsonl）与三维归因样本
        "stats_posts": 0,
        # R628：分母= 带 content_id 的投递行（与 stats_posts 分子同源，见累加处）
        "delivered_joinable_posts": 0,
        "stats_views_total": 0,
        # R286：长文标题眼钩分析——article_title 自 R125 起逐帖落盘（注释原话
        # "事后做标题质量/眼钩分析"），129 条回执零消费面。标题是信息流第一触点。
        "article_titles": [],
        "title_hooks": collections.Counter(),
        # R652：平台维度。此前 `platforms` 只喂 `_is_delivered`，
        # **报表从不显示它** ⇒ 无法回答"副平台开着还是关着"，
        # 而这直接决定流量来源（R612「程序在用」≠「人在看」的又一例）。
        # ⚠️ 放在主s 而非 runs_tmp：这是**按帖**维度，不是按轮次维度。
        "by_platform": collections.Counter(),  # {平台: 真实送达篇数}
        "multi_platform_posts": 0,   # 一帖多平台（镜像生效）的篇数
        "title_leadin_hits": [],
        # R643/R644：可读性度量。**必须有出口**（R617：print 到日志 = 无出口，
        # 而 R614 已确认通知渠道 0 个 ⇒ 探针在跑、答案被丢弃，比没探针更危险）。
        # cashtag_tight = 紧贴中文的 $ 挂件数（修复前 27% 命中，修复后应归零）；
        # layout_paragraphs = 每帖正文空行数的分布（长文排版质量的下界信号）。
        # 分母 cashtag_total = 全部 $ 挂件数，与分子同源。
        "cashtag_tight": 0,
        "cashtag_total": 0,
        # R780：全文遥测口径的紧贴挂件（main.py 发布前对 final_content 计算）。
        # _full = 有紧贴的**帖数**、_full_n = 有该字段的行数（历史行无 ⇒ 不计）、
        # _widgets = 紧贴**处数**合计（展示用绝对值；占比分子分母都用帖，R622）。
        "cashtag_tight_full": 0, "cashtag_tight_full_n": 0,
        "cashtag_tight_widgets": 0,
        # R646：标题侧独立计数 + 两个不同失败原因各自的出口（R611）。
        # 实测修复前标题紧贴率 75%（9/12）远高于正文 31%；纯名 6/25（24%）。
        "title_cashtag_tight": 0,
        "title_cashtag_total": 0,
        # R659：按修复上线时刻分层（旧稿违规不代表修复效果）
        "title_cashtag_total_postfix": 0, "title_cashtag_tight_postfix": 0,
        "title_cashtag_tight_prefix": 0, "title_cashtag_prefix_marked": 0,
        # R659：纯名侧同样分层
        "article_titles_postfix": 0, "title_pure_ticker_postfix": 0,
        "title_with_cashtag": 0,   # 标题带 $ 挂件
        # R647：结尾站队提问的分子/分母。prompt 明令"结尾放一句和本文事件直接
        # 相关的问题"，而 final_preview 只存前 200 字 ⇒ 这条红线此前**零观测**。
        # 分子=有提问，分母=字段存在的回执（None=Mock/异常态不进分母）。
        "ending_q_yes": 0,
        "ending_q_marked": 0,
        # R668：序号式AI 腔（`ordinal_heading`）。**字段存在即计入分母**
        # （False 也是有效观测——纪律 12/17）。
        "ordinal_n": 0, "ordinal_yes": 0, "ordinal_first_lines": [],
        # R663：`ending_question` 的**异常样本**（main.py 仅在判据与末 120 字
        # 不一致时落`tail_conflict`，避免 metrics.jsonl 膨胀 +60%）
        "tail_conflict_n": 0,
        # R664：已发布回执的加权标记构成（⚠️ 构成比，**不是命中率**）
        "boosted_by_tags": collections.Counter(), "boosted_by_total": 0,
        # R665：加权「量级」是否够改变排序——R661 的**结构**判据之外的第二道。
        # ★ 判据：加权幅度必须**大于**同批候选的**相邻分差**，
        #   否则即便"只给部分候选加分"（结构判据通过），
        #   也**跨不过一个名次** ⇒ 结构有效 ≠ 有效果（R660 同型）。
        # ⚠️ 分母必须**按上线时刻分层**（R659/R641）：
        #   `base_impact_score` 是 R617 才加的字段，上线前的旧稿全部没有它，
        #   若混入分母会算出"97% 覆盖失败"的**假缺口**（我差点这么判）。
        "boost_mag_n": 0, "boost_mag_nonzero": 0,
        "boost_mag_values": [], "boost_mag_neg": 0,
        # R649：prompt 三条内容红线的合规分子/分母（同 bool口径，见 ending_q）
        "dash_ok_n": 0, "dash_ok_d": 0,
        "hype_ok_n": 0, "hype_ok_d": 0,
        "consp_ok_n": 0, "consp_ok_d": 0,
        "title_pure_ticker": 0,    # 标题含币种纯名却没 $（R645 的靶子）
        "layout_paragraphs": [],
        "stats_views": [],
        "stats_likes": [],
        "stats_comments": [],
        # R641：日均浏览速率样本（views / 曝光天数）与被排除的样本数。
        # 所有 stats_by_* 归因桶装的是**速率**不是绝对值——见累加处注释。
        "stats_rates": [],
        "stats_rate_skipped": 0,
        "stats_by_hourbucket": {},   # 时段桶 -> [日均浏览速率]
        "stats_by_genre": {},        # 长文/短讯 -> [浏览样本]
        "stats_by_source": {},       # 来源 -> [浏览样本]
        # R602：文风维度 × 浏览归因——R521/R288/R130/R592 分别轮换开场钩子/人设/
        # 结尾套路/实操角度来破单调，但「哪种钩子/人设/结尾/角度真能带来浏览」此前
        # 无出口：浏览只按时段/体裁/来源分桶，恰好漏掉我在优化的那几个旋钮。等互动
        # CSV 一到，这四个桶就把 R592-R601 的文风投入变成可度量的 engagement 结论。
        "stats_by_hook": {},         # 开场钩子 -> [浏览样本]
        "stats_by_persona": {},      # 人设 -> [浏览样本]
        "stats_by_ending": {},       # 结尾套路 -> [浏览样本]
        "stats_by_cta": {},          # 实操角度 -> [浏览样本]
        "by_ending": collections.Counter(),
        "by_trade_cta_style": collections.Counter(),
        # R288：人设分布与近期集中度（R287 修的是生成端，报表端监测其效果）
        "by_persona": collections.Counter(),
        "persona_seq": [],
        # R288：热度分分布——TOKEN_LIMIT_BYPASS_IMPACT(30)/ARTICLE_MIN_IMPACT(20)
        # 等门槛的校准基线，此前只能即席探针
        "impact_scores": [],
        # R292：篇幅遥测（短讯/长文分桶）——prompt"140~200 字"条款的度量面（R294 对齐后）
        "chars_by_genre": {},
        "cjk_by_genre": {},
        # R293：首段钩子普查——prompt 最强调的条款"【首两行定生死】第一段必须放
        # 钩子（反差结论/具体数字/悬念）"此前零门零度量；与 R286 标题眼钩同口径
        "opener_hooks": collections.Counter(),
        "opener_evaluated": 0,
        # R222：发布内容新鲜度样本（age_hours 发布行全量携带，此前只能手工统计）
        "pub_ages": [],
        # R173：过期情报注入计数——R171 写侧已直录，报表端同轮补齐（R92 纪律）
        "intel_degraded_posts": 0,
        "intel_fresh_posts": 0,
        # R289：FNG 三件套的最后两个字段（R162 起落盘、R284 对账清单最后一项）
        # hook_count=近窗锚点引入次数（滞回驱动量）；market_stripped=R101 互补
        # 剥离是否真生效。armed_not_stripped 是跨字段一致性不变量。
        "fng_hook_hist": collections.Counter(),
        "fng_evaluated": 0,
        "fng_armed_not_stripped": 0,
        # R181：情报陈旧小时样本（有 last_updated 的帖才进）
        "intel_age_hours": [],
        # R199：最近一次情报成功刷新时刻（campaign_intel llm_success）
        "last_intel_refresh_ts": None,
        # R333：stale_date_refs 写侧（main analyze_with_ai）自 R127 起逐次落盘
        # 「guidance 残留过期日期」计数，但报表零消费——有数据无出口（R276 同族）。
        # 三元组：命中刷新次数 / 引用总数 / 单次最大。
        "stale_date_refs_refreshes": 0,
        "stale_date_refs_hits": 0,
        "stale_date_refs_max": 0,
        # R175：情报刷新被失败退避跳过的轮次（区分「配额早退没刷」vs「想刷被退避挡」）
        "intel_cooldown_skips": 0,
        "reject_by_stage": collections.Counter(),
        "reject_by_provider": collections.Counter(),
        # R620：provider 质量产出 {短名: {ok, rej, fail}}——通过率的分子分母来源。
        # 动机：通道位次行只给"发N/拒M"，读者需心算；而生产实测通道间通过率
        # 差7 倍（openrouter 8% vs stepfun-flash 55%），**按调用量排序会得出
        # 完全相反的结论**。这是"排名指标选错"的典型：量大的通道未必贡献多。
        "provider_quality": {},
        # R623：provider **尝试计数** {短名: 次数}——「池内哪几条从未被尝试过」
        # 的分母来源。
        #
        # 为什么 provider_quality 不够：它只记 ok/rej/fail 三类，**全被拒或全被
        # 熔断跳过的通道在遥测里一行都不落**，于是"从未尝试"与"尝试了但全拒"在
        # 面板上同为空。生产实测这个差别是决定性的——近 30 天池内 12 站有
        # **8 站（67%）零遥测**，而唯一被验证过的一簇是 stepfun / stepfun-flash，
        # **两者同base_url 同 api_key**（R337 注：这是同一家网关的两个模型，
        # 不是两个容灾池）。该网关整体不可用时，链上剩 10 条**从未被验证过**的
        # 通道，正确性从未被任何生产数据检验。
        #
        # 判据（R618 纪律的延伸）：**全史 0 次不是安全信号，是危险信号**——
        # 它意味着这条通道的正确性从未被生产数据验证。
        "provider_attempts": {},
        "reject_reasons": collections.Counter(),
        # R302：永久失败（24h 冷却）按 提供商×原因 单列——push 侧 R301 报警只在跃迁沿
        # 响一次，报表是 pull 侧的常驻视图，但此前把 [credit 24h]/[permanent 24h] 标记
        # 埋在 60 字截断的高频原因 top5 里，"哪个通道当前永久死、为什么"看不清（生产
        # b.ai 余额耗尽 8 条只在 top5 占一行、极易漏读）。键 (provider, 原因标签)。
        "permanent_failures": collections.Counter(),
        # R304：每 (provider,原因) 的最近命中时刻——全史报表里 09-08 已退役的 minimax
        # 永久失败与今天 b.ai 余额耗尽同框而无时间线索，运营分不清"当前该处理"vs
        # "两周前的历史簇"（minimax R261 早已撤），加末次日期让 💀 行真正可行动。
        "permanent_failures_last": {},
        # R616：每 provider 的**末次成功投递**时刻。R304 补了"末次永久失败"日期，
        # 但单看日期仍无法行动——必须与"该provider 此后再没成功过"对比才能分清
        # 两种性质完全相反的状态：
        #   失败早于最后成功 → 已自愈（当时那个模型被换掉了，如09-08 的 minimax
        #     随默认名改为 openrouter/free 退役，而该通道 09-29 还在成功出稿）
        #     → 标 ℹ️ 退役簇，**不该催人工处置**（催了会让人去改一个早已修好的配置）
        #   失败晚于最后成功 → 仍死（如 b.ai 余额 09-29 耗尽，此后没再出一篇）
        #     → 标 ⚠️ 真需处置
        # 生产实锤：两项都是"💀 永久失败"，但一项已自愈、一项仍需充值，
        # 修复前同貌（都只印一个"需人工处置"）。
        "provider_last_success": {},
        # R163：质量门拒稿正文快照（最近几条）——短回/拒答型故障只报长度无法归因
        "reject_previews": [],
        "latency_by_provider": {},
        "tokens_by_provider": {},
        "errors": collections.Counter(),
        # R624：每条错误串的 {末次时刻, 窗口内命中数} —— 新鲜度维度。
        #
        # 为什么必须加：errors 是**全史累计 Counter，零新鲜度**，而遥测只 25 天
        # 历史、报表默认窗口"全史"——于是「近30 天 404 有 20 次」这种说法技术
        # 上成立，描述的却是全史。生产实测四类全在陈迹：
        #   404 僵尸名 全史 20 / 近7 天 0（末次 09-08，24 天前）
        #   超时     全史 23 / 近7 天 0（末次 09-21，11 天前）
        #   空内容   全史 24 / 近7 天 0（末次 09-22，10 天前）
        #   b.ai 余额 全史 11 / 近7 天 1（末次 09-29，3.2 天前，仍活）
        # **同一行的数字看着像"当前有多少问题"，实际绝大多数早已绝迹。**
        # R614 已为 alert_dropped_no_channel 立过同一判据（全史累计告警必须带
        # 新鲜度），errors 这条是同一类缺陷的最后一块。
        #
        # 只存末次时刻就够：渲染层拿它与 s["ts_max"]（数据集自身最新时刻）比，
        # 不另设"近期计数"——**参照点必须是数据集而非 now()**，否则回看历史
        # 数据时所有行都会被算成陈迹（全史 vs 当前，两个问题混成一个）。
        "error_last": {},
        "dry_skipped": 0,
        "runs": {},
        "ts_min": None,
        "ts_max": None,
    }
    lat_tmp, tok_tmp = collections.defaultdict(list), collections.defaultdict(list)
    runs_tmp = {
        "n": 0, "quota_blocked": 0, "active_hours_blocked": 0, "zero_candidates": 0,
        # R653：进入选稿的轮次 vs 在配额处提前退出的轮次（真实漏斗的分界）
        "selection_runs": 0, "quota_earlyexit_runs": 0,
        "sel_candidates": 0, "sel_published": 0, "sel_unprocessed": 0,
        # R656：高浏览窗 vs 其他时段的「选稿供给 vs 实际发出」（见累加处注释）
        "by_hour_sel": None,
        # R662：低浏览窗子配额阻断（`LOW_HOUR_CAP`）——必须与"配额饱和"分开记，
        # 否则两者在遥测上都是"没发帖"，**无法回答"额度到底被谁吃了"**
        "low_hour_blocked": 0, "low_hour_cap": None,
        # ★ R884：中文窗让额（与"配额饱和"必须分开计数，见下方聚合处注释）
        "zh_window_blocked": 0, "zh_window_cap": None, "zh_window_sent_last": None,
        # R666：配额饱和轮的**观测扫描**——打破"配额饱和 ⇒ 观测面零增长"。
        # `observe_gap_median` 是**全候选池**的真实分差 ⇒ R665 的"下界估计"
        # 可升级为真值。
        "observe_runs": 0, "observe_candidates": None, "observe_gaps": [],
        "observe_elapsed": [], "observe_tag_hits": collections.Counter(),
        "low_hour_sent_last": None, "low_hour_bj_hours": collections.Counter(),
        "candidates": 0, "published": 0, "unprocessed": 0,
        "skips": collections.Counter(), "last_trending": "",
        # ★ R904：无标的首样本（取窗口内最近一条有值的行）
        "no_token_top_title": None, "no_token_top_kind": None,
        "no_token_top_source": None,
        "token_limit_bypass": 0,  # R215：限流高影响放行计数（拦截的另一半）
        # ★ R971：R953/R956/R961/R963 的**闸门侧**计数此前只落 metrics、报表零出口
        #   ⇒ 「空轮保底放行几次 / 保底节奏窗口拒几次 / 高影响绕过窗口拒几次」
        #   在巡检面上完全看不见（R276「有数据无出口」同族）。三项分开计：
        #   一个是**放行**（保底），两个是**拒绝**（节奏窗口）。
        "token_limit_empty_floor": 0,
        "token_limit_floor_denied": 0,
        "token_limit_bypass_denied": 0,
        # R216：门槛校准两端顶分（窗口内最大，None=窗口内没有该类候选）
        "token_limit_capped_top": None, "token_limit_bypass_top": None,
        # ★ R879：顶分**故事**（与顶分同源的那一条）——只有分数时，R216 的
        #   「顶分贴门槛即复评」无法执行：分不出「真事件差 1 分被吞」还是
        #   「常规帖恰好过 29 分」，而两者处置方向相反。
        "token_limit_capped_top_title": None, "token_limit_bypass_top_title": None,
        # R220：每源入选率——源名首词 → [扫描, 入选]（源治理数据面）
        # R621：桶扩为 [扫描, 入选, 旧闻, 重复推送, 跨源同题]；另置
        # feed_yield_attr 记录窗口内是否**出现过**归因字段（区别于"归因累加为 0"
        # = 观测到确实没丢，见累加处注释）
        "feed_yield": {},
        "feed_yield_attr": False,
        # R334：R273/R274 注入截断（injection_hits/injection_feeds）自写侧起
        # 只有日志 + Step Summary 两个易失出口；R275 明言「人工第一眼巡检的页面
        # 完全静默…最后缺口」但只补了 write_github_step_summary。metrics_report
        # （持久巡检面）零消费——R276 同族「有数据无出口」。命中才显形。
        "injection_hits": 0,
        "injection_feeds": collections.Counter(),
        # R335：R276 写侧的源健康细化（feeds_empty_sources / fetch_timeout_sources）
        # 此前只进日志 + Step Summary，metrics_report 零消费——生产 09-22 BlockTempo
        # 空 feed ×3 有数据无出口。按源名累加轮次，命中才显形。
        "feeds_empty_sources": collections.Counter(),
        "fetch_timeout_sources": collections.Counter(),
        # R613：三类源健康告警的**最后发生时刻**。这三类都是全史累计计数，
        # 此前渲染时完全不带时间维度——于是「4 天前已自愈的空 feed」与
        # 「正在发生的空 feed」在面板上长得一模一样，运维只能每次人工翻
        # metrics.jsonl 判断是陈迹还是活警。生产实测：注入截断最后发生距今
        # 49h、空 feed 67h、硬故障 42h——面板却与事发当日完全同貌。
        # 加"最后发生"让告警自带新鲜度，陈迹降级为ℹ️、不再占用⚠️ 视觉预算。
        "source_alarm_last": {},
        # R617：provider 默认模型名探针（scripts/probe_provider_models.py）的消费面。
        # 动机是 R612 原则的极端形态——R615 把「默认名是否还是僵尸名」自动化了，
        # 但结论只print 到 Actions 日志，而 R614 已确认通知渠道 0 个：日志不会
        # 到达任何人。**探针在跑，答案被丢弃**，比没有探针更危险（它看起来
        # 在防R263）。这里消费 outcome=provider_probe 行，取**最新一轮**结论
        # （行按时间序追加，后写覆盖先写 = 最新值，同 R113 next_slot_frees 口径）。
        # 关键：sites_ok 与 sites_total 必须**同时**渲染。只显存活数会让
        # 「核实 3/12」被读成「全绿」——未核实站（无 key / 目录不可达）是
        # **未知**，不是通过（原则：未知 ≠ 已解决，同 R613方向）。
        "provider_probe": None,
        # R342：R276 写侧扫描漏斗（fetched/stale/cached/near_dup）自写侧起只有
        # 扫描日志 + Step Summary「管线吞吐」两个易失出口，metrics_report（持久
        # 巡检面）零消费——R276 注释明言 durable 趋势可查（near_dup 抬升=去重过
        # 紧吞事件 / cached 跳涨=缓存失效 / stale 峰值=源新鲜度劣化）却无报表
        # 出口。累加总量+单轮峰值：峰值抓单轮异常尖刺，总量给基线。{字段:[总,峰]}
        "fetch_funnel": {"fetched": [0, 0], "stale": [0, 0],
                         "cached": [0, 0], "near_dup": [0, 0]},
        # R344：源硬故障/停放频率（feeds_failed/feeds_parked 计数自 R90 起写
        # run_summary，R278 补了源名但只在新故障时落；生产三个实证轮 09-17×2/
        # 09-18×1 的 feeds_failed=1 只有计数、无源名，metrics_report 零消费=写侧
        # 无出口）。空feed/超时/注入各有源名出口，硬故障（网络/HTTP≠200/畸形XML）
        # 与停放是仅剩的静默源健康信号。轮次分母+源次总量+单轮峰值；全零不渲染。
        "feed_fail_runs": 0, "feed_fail_total": 0, "feed_fail_peak": 0,
        "feed_park_runs": 0, "feed_park_total": 0, "feed_park_peak": 0,
        # ★ R922：按**源名**的失败/停放计数（回答旧面板的「请查源名」）
        "feed_fail_by_source": collections.Counter(),
        "feed_park_by_source": collections.Counter(),
        # R625：feeds_ok（健康源数）——三态里唯一无出口的一态，见累加处注释。
        # **min 初值不能是 0**：真出现"0 个源健康"时（全集故障/风控）必须能被
        # min 捕捉到，用 0 起算会把这个最值吃的，只剩 max=9 一档。
        "feed_ok_runs": 0, "feed_ok_total": 0, "feed_ok_min": 999, "feed_ok_max": 0,
        "trend_freq": collections.Counter(),
        "last_hot_topics": "",  # R190：全网实时热点钩子供给（HN 等）
        "hot_topic_hits": 0,    # 出现过 hot_topics 的发帖轮数
        # R193：四路信号加权命中数（供给≠命中，此前不可见）
        "boost_hits": {"campaign": 0, "trend": 0, "hot": 0,
                       "eng_up": 0, "eng_down": 0},  # R608：浏览加权命中(+/-)
        "boost_runs": 0,
        # R650：时段偏置的三个出口（分母/分子/窗内轮数），缺一个都无法判读
        "hour_pref_shifted": 0,
        "hour_pref_runs": 0,
        "hour_in_window_runs": 0,
        "hour_in_window_yes": 0,
        # R611：**每路信号各自**有数据的轮数。boost_runs 是"任一路有命中"的轮数，
        # 四路信号上线时间不同（R608 浏览加权 10-02 才上线），拿它当浏览加权的
        # 分母会得出"208 轮里只命中 6 次"的假结论——实测那 +2-4 全部来自**唯一
        # 1 轮**有该字段的run_summary。分母必须是"该信号自己有多少轮数据"，
        # 否则新上线的信号永远显示成"几乎不命中"，正好掩盖它其实刚跑通。
        "boost_runs_by_signal": {"campaign": 0, "trend": 0, "hot": 0,
                                 "eng": 0},
        # R201：off-pool 活动币快照（最近一轮）
        "last_campaign_off_pool": "",
        "elapsed": [],  # R126：单轮耗时样本（秒），聚平均/最长
        "sleep_elapsed": [],  # R177：拟人 pacing 累计——解释 ~370s 总耗时
        "llm_elapsed": [],
        "intel_elapsed": [],  # R183：饱和轮也付情报时间（R182 前移后）
        "quota_wait_elapsed": [],  # R184：配额边界追赶等待（R154）单列
        # R280：抓取/配图/发布分段——R177 起就随 run_summary 落盘，但读侧
        # 从未消费（全史 run_summary 三分段零读取面）：总耗时逼近回调节奏时
        # "哪一段在吃钟"没有任何报表出口。抓取段直接对 R9 deadline（默认
        # 300s）负责；配图段含转码+S3 上传（R110：视频转码以分钟计）；
        # 发布段是币安侧延迟的代理。
        "fetch_elapsed": [],
        "image_elapsed": [],
        "publish_elapsed": [],
        # R196：饱和轮情报陈旧度（R195 写侧）——80 轮/天的 quota_blocked 可见
        "quota_intel_ages": [],
        "quota_intel_degraded": 0,
    }
    lat_tmp, tok_tmp = collections.defaultdict(list), collections.defaultdict(list)
    for r in rows:
        if not isinstance(r, dict):
            continue
        if r.get("dry_run") is True:
            # DRY 试运行行只计数不聚合：沙盒延迟/成功率不得毒化生产调优（打标见 append_metrics）
            s["dry_skipped"] += 1
            continue
        outcome = str(r.get("outcome", "unknown"))
        s["by_outcome"][outcome] += 1
        ts = r.get("ts")
        if isinstance(ts, str) and ts:
            if s["ts_min"] is None or ts < s["ts_min"]:
                s["ts_min"] = ts
            if s["ts_max"] is None or ts > s["ts_max"]:
                s["ts_max"] = ts
        err = r.get("error") or r.get("error_code")
        prov = r.get("provider") or "unknown"
        model = r.get("model")
        who = f"{prov}/{model}" if model else str(prov)
        if _is_delivered(r):
            s["by_provider"][who] += 1
            # R616：末次成功投递时刻。**键是 provider（不含 model）**——判定"永久
            # 失败是否已自愈"必须用provider 粒度，不能用 provider/model：
            # 生产实锤 `Preset-openrouter/minimax/minimax-m3:free` 09-08 因模型
            # 下架永久失败，但同一 provider 后来换成默认名 openrouter/free，
            # 09-29 仍在成功出稿——按 model 粒度会误判成"仍死"（该模型确实
            # 再没成功过），而运营真正要决定的是"这条通道还要不要管"。
            # 换个模型就救活一条通道 = 已自愈。
            if isinstance(ts, str) and ts:
                _pp = str(prov)
                _prev_ok = s["provider_last_success"].get(_pp)
                if _prev_ok is None or ts > _prev_ok:
                    s["provider_last_success"][_pp] = ts
            hour = r.get("hour_bj", "unknown")
            try:
                hour = int(hour)
            except (TypeError, ValueError):
                hour = "unknown"
            s["by_hour"][hour] += 1
            # R343：投递篇分周——weekday_bj 恒为 int 0~6（append_metrics 写
            # bj_now.weekday()）；越界/缺字段/历史行不进桶
            _wd = r.get("weekday_bj")
            if isinstance(_wd, int) and 0 <= _wd <= 6:
                s["by_weekday"][_wd] += 1
            if r.get("source"):
                s["by_source"][str(r["source"])] += 1
            # R652：平台维度。此前 platforms 只喂 `_is_delivered`，
            # 报表从不显示 ⇒ **看不出副平台开着还是关着**。
            # `platforms` 只记真实送达（main.py 明确"不记未送达的副平台"），
            # 所以这里的计数就是各平台的**真实产出**。
            _pls = r.get("platforms")
            if isinstance(_pls, list):
                for _p in _pls:
                    if isinstance(_p, str) and _p.strip():
                        s["by_platform"][_p.strip()] += 1
                if len([p for p in _pls if isinstance(p, str) and p.strip()]) > 1:
                    s["multi_platform_posts"] += 1
            toks = r.get("tokens")
            if isinstance(toks, list) and toks:
                s["by_token"][str(toks[0])] += 1
            # R222：内容新鲜度样本——中位数一旦明显抬升（生产基线 ~1.9h），
            # 大概率是某源日期格式变化让 parse_entry_age_hours 返 None
            # （时效过滤 fail-open），旧闻纯拼内容分入选
            _age = _num(r.get("age_hours"))
            if _age is not None:
                s["pub_ages"].append(_age)
            if r.get("image"):
                s["images"] += 1
            tier = r.get("image_tier")
            if tier:
                s["image_tiers"][str(tier)] += 1
            # R673：字段存在即计入分母（False 也是有效观测——纪律 12/17）
            if isinstance(r.get("has_raw_image"), bool):
                s["hri_n"] += 1
                if r["has_raw_image"]:
                    s["hri_yes"] += 1
            # R123：Write2Earn 生命线度量——全文零有效挂件的帖子数（保底机制
            # 失守的直接信号；预览区无 $ 只可能是截断伪影，不看全文计数会误报）
            # R610：稳定币-only 的零挂件是**契约合规**不是失守——R316 明确
            # 「USDC/USDT 等稳定币不做挂件」，R586更进一步在选稿阶段就跳过
            # 全稳定币的帖子（skip_counts["no_token"]）。生产实录：09-30 02:04
            # USDC-only 帖 widget_count=0，那正是 R586 修复前的合规帖，不是
            # 保底被绕过。原先把它计成失守，会让告警长期钉在 1/288 假阳性上，
            # 真正的失守反而被淹没（R123 告警的第一次失效就是"狼来了"式失效）。
            # 故按tokens 判定：全为 FORCE_STRIP 词 → 归入合规桶，不进告警分母。
            wc = r.get("widget_count")
            # R670：额度使用率分布（字段存在即计入，0 也是有效观测）
            if isinstance(wc, int) and not _is_stablecoin_only(r.get("tokens")):
                s["widget_hist"][wc] += 1
                # R670：降格上线时刻 = 该字段最后一次出现 >3 的 ts。
                # ★ 不写死日期常量——**从数据里取**（R659纪律）：
                #   上限可配，改代码不会改常量；写死会在调参后立刻失真。
                # ⚠️ **严格大于**分层线：分层线本身是"最后一个超限 ts"，
                # 用 `>=` 会把那个超限篇收进"降格后"桶 ⇒ 护栏误报失效
                _wts = r.get("ts") or ""
                if _cap_since and _wts > _cap_since:
                    s["widget_hist_new"][wc] += 1
            if wc == 0:
                if _is_stablecoin_only(r.get("tokens")):
                    s["zero_widget_stablecoin_only"] += 1
                else:
                    s["zero_widget_posts"] += 1
            # R125：返佣归因标签覆盖率——零标签帖 = #Write2Earn 归因丢失
            tc = r.get("tag_count")
            if tc == 0:
                s["zero_tag_posts"] += 1
            # R284：活动标签（返佣归因第 3 席）覆盖——tag_count>0 只证明保底双
            # 标签在，活动标签静默丢失（intel 无 active_tags / _inject_campaign_tag
            # 回归）时零可见。零覆盖且 intel_degraded≠True = 情报新鲜却没活动标签
            # 可注入 = 疑似注入回归；intel 降级时的零覆盖是合法语境（无供给）。
            # R291：显式字段（注入的活动标签原文）优先于 proxy 计数——旧 proxy 把
            # 模型自写的核心代币名也算"有活动标签"，injector 被 few-shot 挤成死
            # 代码时遥测显示 107/107 假全覆盖；legacy 行无该键，回退 proxy。
            if "campaign_tag" in r:
                s["campaign_tag_evaluated"] += 1
                _ct = r.get("campaign_tag")
                if _ct:
                    s["campaign_tag_covered"] += 1
                    s["campaign_tags"][str(_ct)] += 1
                elif r.get("intel_degraded") is not True:
                    s["campaign_tag_zero_fresh"] += 1
            else:
                ctc = r.get("campaign_tag_count")
                if ctc is not None:
                    s["campaign_tag_evaluated"] += 1
                    if ctc > 0:
                        s["campaign_tag_covered"] += 1
                    elif r.get("intel_degraded") is not True:
                        s["campaign_tag_zero_fresh"] += 1
            # R285：浏览/互动 join——content_id 是 R125 起就落盘的 join 键，
            # 直到本轮才第一次有消费面。三维归因样本按发布行的既有字段分桶，
            # 回答"哪类帖有流量"（时段/体裁/来源），无 stats 的行不进任何分母。
            # R628：分母（delivered_joinable_posts）——**只数"能被 join 的投递
            # 行"**，即带 content_id 的那批。口径必须与 stats_posts 的分子同源：
            # 分子是「投递行 ∩ 内容库」，若分母取全部投递行（含没有 content_id
            # 的历史格式回执），覆盖率会被系统性低估。
            #
            # 缩进纪律：本块处于 activity 分支的 else 层（12 空格），随活动标签
            # 统计同在 `if/else` 内——**任何整块重排都可能悄悄改执行条件**。
            # R628 首版就是把这段从 12 空格挪到 8 空格，块被外移一级，16 例既有用例
            # 行为随之改变（"夹具缺字段"与"块被外移"两种现象在测试里长得一样：
            # 都是静默不输出）。改此类块时只加行、不动缩进。
            if r.get("content_id") and _is_delivery_outcome(str(r.get("outcome") or "")):
                s["delivered_joinable_posts"] += 1
            st = _stats_lookup(r.get("content_id"))
            if st and isinstance(st.get("views"), int):
                s["stats_posts"] += 1
                s["stats_views_total"] += st["views"]
                s["stats_views"].append(st["views"])
                if isinstance(st.get("likes"), int):
                    s["stats_likes"].append(st["likes"])
                if isinstance(st.get("comments"), int):
                    s["stats_comments"].append(st["comments"])
                # R641：归因一律用**日均浏览速率**，不用绝对浏览量。
                # 浏览量是累积量：唯一快照里 09-27 的帖累积 5.7 天、10-01 的
                # 只有 1.0 天，绝对值排序比的是"活了多久"。除以曝光天数把两个
                # 因素分开，才回答"哪种帖更抓人"。
                # 曝光时长未知（ts/snap_ts 缺失）的样本**不进归因分母**，
                # 但仍计入上面的总量统计——它对"总浏览"是有效观测，
                # 只是不能参与跨帖比较（R612：未知不是通过，也不是失败）。
                _exp = _exposure_days(r.get("ts"), st.get("snap_ts"))
                if _exp is None or _exp <= 0:
                    s["stats_rate_skipped"] += 1
                else:
                    # 用一天为下界而非裸除：曝光不足 1 天的帖（如当天快照里
                    # 刚发的）速率会爆到几千/天，成为压倒性离群值。
                    _rate = st["views"] / max(_exp, 1.0)
                    s["stats_rates"].append(_rate)
                    _hb = _hour_bucket(r.get("hour_bj"))
                    if _hb:
                        s["stats_by_hourbucket"].setdefault(_hb, []).append(_rate)
                    _genre = "长文" if r.get("article") else "短讯"
                    s["stats_by_genre"].setdefault(_genre, []).append(_rate)
                    _src = str(r.get("source") or "")
                    if _src:
                        s["stats_by_source"].setdefault(_src, []).append(_rate)
                    # R602：文风维度 × 浏览——按已落盘的轮换标签分桶（空值不进分母）
                    for _field, _bucket in (("opening_hook", "stats_by_hook"),
                                            ("persona", "stats_by_persona"),
                                            ("ending_style", "stats_by_ending"),
                                            ("trade_cta_style", "stats_by_cta")):
                        _lab = r.get(_field)
                        if isinstance(_lab, str) and _lab.strip():
                            s[_bucket].setdefault(_lab.strip(), []).append(_rate)
            # R643/R644：可读性度量——**统计 final_preview（实际发布文本）**，
            # 不是原稿。修复在净化层，只有发布文本能证明修复是否真的生效
            #（R612「程序在用」≠「人在看」，这里反过来：修复在跑 ≠ 修好了）。
            # ⚠️ final_preview 被 R292 截断到 200 字符，故 cashtag_tight 是
            # **下界估计**；报绝对值会让读者以为全量如此，故同时给分母。
            _pv = r.get("final_preview")
            if isinstance(_pv, str) and _pv:
                _tags = re.findall(r"\$[A-Za-z0-9]{2,10}(?![A-Za-z0-9])", _pv)
                if _tags:
                    s["cashtag_total"] += len(_tags)
                    for _m in re.finditer(
                            r"\$[A-Za-z0-9]{2,10}(?![A-Za-z0-9])", _pv):
                        _e = _m.end()
                        _nxt = _pv[_e] if _e < len(_pv) else ""
                        _i = _m.start()
                        _prev = _pv[_i - 1] if _i > 0 else ""
                        if ((_nxt and "\u4e00" <= _nxt <= "\u9fff")
                                or ("\u4e00" <= _prev <= "\u9fff")):
                            s["cashtag_tight"] += 1
                s["layout_paragraphs"].append(
                    len(re.findall(r"\n\s*\n", _pv)))
            # R780：全文遥测口径（main.py 发布前对 final_content 算的紧贴处数）。
            # 历史行无该字段 ⇒ 不计入 _full_n（覆盖数）；预览口径的 cashtag_tight
            # 是新帖的下界（挂件多在 200 字外），两者并存、渲染时全文优先。
            # ⚠️ _full 记**有紧贴的帖数**（不是挂件总数）——占比的分母是帖，
            #    分子也必须是帖（R622 量纲对齐：挂件数/帖数会算出 133% 这种鬼数）；
            #    挂件总数另记 _widgets，供「N 处」的绝对值展示。
            _cst_full = r.get("cashtag_tight")
            if isinstance(_cst_full, int):
                s["cashtag_tight_widgets"] += max(_cst_full, 0)
                s["cashtag_tight_full_n"] += 1
                if _cst_full > 0:
                    s["cashtag_tight_full"] += 1
            # R286：长文标题眼钩普查（article_title 仅长文帖非空）——标题是信息流
            # 第一触点，数字/$挂件/疑问三类眼钩元素的覆盖率要有基线可查
            _at = r.get("article_title")
            if isinstance(_at, str) and _at.strip():
                _at = _at.strip()
                s["article_titles"].append(_at)
                if _is_post_fix(r, _ftz) is True:
                    s["article_titles_postfix"] += 1
                # R646：标题侧挂件的两个**不同**失败原因各有出口（R611 分侧计数）。
                # 实测标题侧紧贴率 75%（9/12）远高于正文 31%——标题是信息流
                # 第一触点，混进正文分母会同时掩盖两侧的修复效果。
                # ⚠️ 缩进纪律（R628）：本块只**追加**行，缩进与相邻行严格一致。
                # 首版曾整块重写（含 def 定义）导致后续语句降4 级被并入本if，
                # `首段钩子` 分母静默 296→25。改动此块前先跑
                # TestR646TitleSideGuardrail.test_opener_denominator_unchanged。
                _at_t = re.findall(r"\$[A-Za-z0-9]{2,10}(?![A-Za-z0-9])", _at)
                _tight_here = 0
                for _tm in re.finditer(
                        r"\$([A-Za-z0-9]{2,10})(?![A-Za-z0-9])", _at):
                    _e2 = _tm.end()
                    _nx = _at[_e2] if _e2 < len(_at) else ""
                    _i2 = _tm.start()
                    _pv2 = _at[_i2 - 1] if _i2 > 0 else ""
                    if ((_nx and "\u4e00" <= _nx <= "\u9fff")
                            or ("\u4e00" <= _pv2 <= "\u9fff")):
                        _tight_here += 1
                        s["title_cashtag_tight"] += 1
                s["title_cashtag_total"] += len(_at_t)
                # R659：**按修复上线时刻分层**——旧稿的违规不代表修复效果。
                # 上线后若恰逢配额满（不发帖），新稿分母为 0，
                # 护栏必须说"暂无新样本"而不是报"违规率仍高"（R612）。
                _fx = _is_post_fix(r, _ftz)
                if _fx is True:
                    s["title_cashtag_total_postfix"] += len(_at_t)
                    s["title_cashtag_tight_postfix"] += _tight_here
                elif _fx is False:
                    s["title_cashtag_tight_prefix"] += _tight_here
                    s["title_cashtag_prefix_marked"] += 1
                # R645/R646："纯名"（含币种代码却没 $）与"紧贴"是两个不同根因，
                # 必须分别可见——只报紧贴的话，修好一个会掩盖另一个。
                if "$" in _at:
                    s["title_with_cashtag"] += 1
                elif any(re.search(rf"(?<![A-Za-z0-9]){re.escape(_tk)}(?![A-Za-z0-9])",
                                   _at) for _tk in _pure_ticker_pool()):
                    s["title_pure_ticker"] += 1
                    if _is_post_fix(r, _ftz) is True:
                        s["title_pure_ticker_postfix"] += 1
                if any(c.isdigit() for c in _at):
                    s["title_hooks"]["数字钩子"] += 1
                if "$" in _at:
                    s["title_hooks"]["$挂件"] += 1
                if "？" in _at or "?" in _at:
                    s["title_hooks"]["疑问钩子"] += 1
                # R329：startswith 必须对 strip 后的串——" 刚出炉：…"/全角空格前缀
                # 会漏检；命中带日期，供告警区分 R296 前历史残留 vs 新命中
                if any(_at.startswith(w) for w in _TITLE_LEADINS):
                    s["title_leadin_hits"].append(
                        (str(r.get("ts") or "")[:10], _at))
            # R130：结尾套路分布——验证 ShuffleBag 生产轮换均匀性
            if r.get("ending_style"):
                s["by_ending"][str(r["ending_style"])] += 1
            # R647：结尾站队提问覆盖率。**字段存在即计入分母**（值为 False
            # 也是有效观测——"确实没写提问"与"没测到"必须能区分，纪律12/17）。
            # R664：**被哪几路加权命中**（回执字段 `boosted_by`，逗号分隔）。
            # ★ 补的是 `*_boost_hits` 聚合数**答不了**的问题：
            #   "加权打了多少个候选" ≠ "被加分的最后有没有被选中"。
            # ⚠️ 分母只能是**已发布回执** ⇒ 本项是**构成比**而非"命中率"，
            #   渲染层必须显式声明（否则会被读成命中率，R612）。
            #   `eng` 与 `eng_down` **分开计**（方向不同，R611 分侧）。
            _bbt = r.get("boosted_by")
            if isinstance(_bbt, str) and _bbt.strip():
                for _tg in [x.strip() for x in _bbt.split(",") if x.strip()]:
                    s["boosted_by_tags"][_tg] += 1
                s["boosted_by_total"] += 1
            # R665：加权**量级**——`base→impact` 差值 = 各路加权实际加的总分。
            # ⚠️ `base_impact_score` 是 R617 才加的字段 ⇒ 分母**只算有它的新稿**，
            #    混入上线前的旧稿会算出"97% 覆盖失败"的**假缺口**
            #    （我差点这么判，R641/R659 同款）。
            _bse = _num(r.get("base_impact_score"))
            _isc = _num(r.get("impact_score"))
            if _bse is not None and _isc is not None:
                s["boost_mag_n"] += 1
                _d = _isc - _bse
                s["boost_mag_values"].append(_d)
                if abs(_d) > 1e-9:
                    s["boost_mag_nonzero"] += 1
                if _d < -1e-9:
                    s["boost_mag_neg"] += 1
            # R672：最长段落汉字数。⚠️ **只统计短讯**——长文按 500~800 字设计，
            #   小标题段落天然更长，混进来会把分布整体拉高、掩盖短讯的问题。
            _pmc = _num(r.get("para_max_cjk"))
            if _pmc is not None and not r.get("article"):
                s["para_max_n"] += 1
                s["para_max_sum"] += _pmc
                if _pmc > 60:
                    s["para_max_over60"] += 1
                if _pmc > 80:
                    s["para_max_over80"] += 1
            # R672b：**复读指纹**（prompt 已预防，此处**验证是否奏效**）。
            # ★ 只统计**短讯**（长文结构不同，第3/4 段语义也不同）。
            if not r.get("article"):
                if isinstance(r.get("fp_p3"), bool):
                    s["fp_n"] += 1
                    if r["fp_p3"]:
                        s["fp_p3_yes"] += 1
                if isinstance(r.get("fp_p4"), bool):
                    s["fp_n4"] += 1
                    if r["fp_p4"]:
                        s["fp_p4_yes"] += 1
            if isinstance(r.get("ending_question"), bool):
                s["ending_q_marked"] += 1
                # R668：序号式 AI 腔。生产实测长文 23/27（**85%**）以「一、」开头，
                # 其中 14 篇是**完全相同的一句「一、发生了什么」**⇒ 模板化。
                # ⚠️ **只做度量不做门**：长文单通道，一次拒稿= 大概率丢稿（R331）。
                #   根因在 prompt 本身（长文第 3 条原文就要求「如『一、发生了什么』」）⇒ 已改。
                if isinstance(r.get("ordinal_heading"), bool):
                    s["ordinal_n"] += 1
                    if r["ordinal_heading"]:
                        s["ordinal_yes"] += 1
                    for _ln in (r.get("final_preview") or "").split("\n"):
                        _ls = _ln.strip()
                        if _ls:
                            s["ordinal_first_lines"].append(_ls[:20])
                            break
                if r["ending_question"]:
                    s["ending_q_yes"] += 1
                # R663：★ **异常优先留存**的自一致性检查。
                # main.py 只在"判据与末 120 字不一致"时落 `tail_conflict`
                # （R647 守卫禁止全量存尾段：323 篇 × 120 字 = +60% 膨胀）。
                # ⇒ 这里统计的是**异常样本数**，不是全库复核率——
                #    字段缺失（None）恰恰意味着"一致、无异常"，**不是失明**。
                _tc = r.get("tail_conflict")
                if isinstance(_tc, str) and _tc.strip():
                    s["tail_conflict_n"] += 1
                    s.setdefault("tail_conflict_samples", []).append(
                        (str(r.get("ts") or "")[:16], r["ending_question"], _tc))
            # R649：内容红线合规（分侧分子，False 也计入分母——纪律 17）
            for _f, _sn, _sd in (("dash_ok", "dash_ok_n", "dash_ok_d"),
                                 ("hype_ok", "hype_ok_n", "hype_ok_d"),
                                 ("conspiracy_ok", "consp_ok_n", "consp_ok_d")):
                if isinstance(r.get(_f), bool):
                    s[_sd] += 1
                    if r[_f]:
                        s[_sn] += 1
            # R592：实操建议角度分布——与开场钩子/结尾套路同为 prompt 轮换槽，监测跨帖建议
            # 是否又收敛到「回踩/现货拿稳/杠杆降到最低」固定套话；legacy 行无字段跳过。
            if r.get("trade_cta_style"):
                s["by_trade_cta_style"][str(r["trade_cta_style"])] += 1
            # R288：人设分布 + 时序（集中度告警要按发布顺序取近窗）
            if r.get("persona"):
                s["by_persona"][str(r["persona"])] += 1
                s["persona_seq"].append(str(r["persona"]))
            _imp = _num(r.get("impact_score"))
            if _imp is not None:
                s["impact_scores"].append(int(_imp))
            # R292：篇幅分体裁收集（短讯目标 140~200 / 长文目标 500~800）
            _cc = _num(r.get("content_chars"))
            _cj = _num(r.get("content_cjk"))
            if _cc is not None or _cj is not None:
                _g = "长文" if r.get("article") else "短讯"
                if _cc is not None:
                    s["chars_by_genre"].setdefault(_g, []).append(int(_cc))
                if _cj is not None:
                    s["cjk_by_genre"].setdefault(_g, []).append(int(_cj))
            # R293：首段钩子三要素（与 R286 标题眼钩同口径：数字/$挂件/疑问）
            _op = _extract_opener(r.get("final_preview"))
            if _op:
                s["opener_evaluated"] += 1
                if any(c.isdigit() for c in _op):
                    s["opener_hooks"]["数字"] += 1
                if "$" in _op:
                    s["opener_hooks"]["$挂件"] += 1
                if "？" in _op or "?" in _op:
                    s["opener_hooks"]["疑问"] += 1
            # R173：情报降级注入——None=历史行无字段，不进分母
            if r.get("intel_degraded") is True:
                s["intel_degraded_posts"] += 1
            elif r.get("intel_degraded") is False:
                s["intel_fresh_posts"] += 1
            # R181：情报陈旧小时数
            _iah = _num(r.get("intel_age_hours"))
            if _iah is not None:
                s["intel_age_hours"].append(_iah)
            # R289：FNG 滞回驱动量 + 互补剥离一致性（三件套里最后两个未消费字段）
            _fhc = r.get("fng_hook_count")
            if isinstance(_fhc, int):
                s["fng_evaluated"] += 1
                s["fng_hook_hist"][_fhc] += 1
                if r.get("fng_ban_active") is True and \
                        r.get("fng_market_stripped") is False:
                    s["fng_armed_not_stripped"] += 1
        if outcome == "intel_cooldown_skip":
            # R175：想刷新但被 2h 失败退避挡下——与配额早退（根本没走到这里）区分
            s["intel_cooldown_skips"] += 1
        elif outcome == "llm_success" and r.get("stage") == "campaign_intel":
            # R199：最近成功刷新时刻——判断下一次 12h 过期、以及饱和轮是否在喂陈旧情报
            if isinstance(ts, str) and ts:
                if s["last_intel_refresh_ts"] is None or ts > s["last_intel_refresh_ts"]:
                    s["last_intel_refresh_ts"] = ts
            # R333：consume stale_date_refs（R127 写侧，报表此前零出口）
            _sdr = _num(r.get("stale_date_refs"))
            if _sdr is not None and _sdr > 0:
                s["stale_date_refs_refreshes"] += 1
                s["stale_date_refs_hits"] += int(_sdr)
                if int(_sdr) > s["stale_date_refs_max"]:
                    s["stale_date_refs_max"] = int(_sdr)
        elif outcome == "llm_rejected":
            s["reject_by_stage"][str(r.get("stage", "unknown"))] += 1
            s["reject_by_provider"][who] += 1
            if r.get("reason"):
                reason_str = str(r["reason"])
                s["reject_reasons"][reason_str[:60]] += 1
                # R302：真·24h 永久失败按 提供商×原因 单列（前缀匹配部署的 fail_reason 标记）
                for tag, label in _PERMANENT_FAIL_TAGS:
                    if reason_str.startswith(tag):
                        key = (who, label)
                        s["permanent_failures"][key] += 1
                        # R304：记末次命中时刻（字符串 ISO ts 可字典序比较）
                        if isinstance(ts, str) and ts:
                            prev = s["permanent_failures_last"].get(key)
                            if prev is None or ts > prev:
                                s["permanent_failures_last"][key] = ts
                        break
            # R163：短回/质量拒稿的原文快照（有则收，窗口内只留最近 5 条）
            pv = r.get("content_preview")
            if isinstance(pv, str) and pv:
                s["reject_previews"].append({
                    "ts": r.get("ts"),
                    "stage": r.get("stage"),
                    "provider": who,
                    "reason": (r.get("reason") or "")[:40],
                    "finish_reason": r.get("finish_reason"),
                    "preview": pv[:80],
                })
                if len(s["reject_previews"]) > 5:
                    s["reject_previews"] = s["reject_previews"][-5:]
        # 失败行（llm_failed / 无 stage 的异常行）的 reason 是错误诊断的唯一载体——
        # 生产遥测里 404/超时/空回全写在 reason，error 字段几乎恒空。没写 stage 的
        # reject 行同样兜进 errors，避免"错误面板空但原因字段一大堆"的失真报表。
        if outcome == "llm_failed" and not err:
            err = r.get("reason")
        if err:
            _ek = str(err)[:60]
            s["errors"][_ek] += 1
            # R624：末次时刻（后写覆盖先写=取最新）。缺 ts 的历史行**不写**——
            # 时间戳缺失时按"新鲜度未知"处理，不能当成陈迹（判据：未知≠已解决）。
            _ets = r.get("ts")
            if _ets:
                _prev = s["error_last"].get(_ek)
                if _prev is None or str(_ets) > str(_prev):
                    s["error_last"][_ek] = str(_ets)
        lat = _num(r.get("llm_latency_sec"))
        if lat is not None:
            lat_tmp[str(prov)].append(lat)
        tok = _num(r.get("tokens_used"))
        if tok is not None:
            tok_tmp[str(prov)].append(tok)
        # R620：provider **质量产出**统计（通过率 + 净产出）。
        #
        # 为什么必须单独一栏：已有的「通道位次」行只显示"发N/拒M"，读者要心算
        # 才知道通道好坏。生产实测差距是 7 倍——Preset-openrouter 通过率 8%
        # vs Preset-stepfun-flash 55%。而按调用量排序会得出完全相反的结论
        #（openrouter 109 次调用看着"很常用"，实际每次都在烧额度却几乎不产出）。
        #
        # 口径（**分子是 binance_published，不是 llm_success**——实测全部46 条
        # llm_success 的 stage都是 campaign_intel，那是情报刷新不是发帖产出；
        # 发帖成功记在投递行上）。分母 = 投递成功 + 拒稿 + 失败，三者同粒度
        # 折叠到 provider 短名（同_provider_dispatch_order）。
        #
        # R623：尝试计数在此**单点累加**——口径须与 provider_quality 同源
        # （同一短名折叠、同一非真实通道过滤），否则两张表会数出不同的通道数，
        # "池内 12 站 / 有遥测 4 条" 这类对比就失去意义。
        #
        # 排除 provider_probe：那是 R617 探针**每轮一次的目录列举**，不是 LLM
        # 尝试。若计入，会让「每轮都被探针看见」的通道显示成"被尝试过N 次"，
        # 恰好把本条要抓的盲区（模型可用性从未被验证）伪装成已覆盖。
        if outcome != "provider_probe" and prov and str(prov) not in ("-", "unknown"):
            s["provider_attempts"][str(prov).split("/", 1)[0]] = \
                s["provider_attempts"].get(str(prov).split("/", 1)[0], 0) + 1
        if _is_delivered(r):
            _qp = str(prov).split("/", 1)[0]
            if _qp and _qp not in ("-", "unknown"):
                s["provider_quality"].setdefault(
                    _qp, {"ok": 0, "rej": 0, "fail": 0})["ok"] += 1
        elif outcome in ("llm_rejected", "llm_failed"):
            _qp = str(prov).split("/", 1)[0]
            if _qp and _qp not in ("-", "unknown"):
                _q = s["provider_quality"].setdefault(
                    _qp, {"ok": 0, "rej": 0, "fail": 0})
                if outcome == "llm_rejected":
                    _q["rej"] += 1
                else:
                    _q["fail"] += 1
        # R617：provider 默认名探针结论。每轮一行，取最新一轮（后写覆盖先写）。
        # 三态严格区分，这是本条存在的全部意义：
        #   probe_ok=True  且 sites_ok == sites_total → 全部核实通过
        #   probe_ok=True  但 sites_ok <  sites_total → **部分未核实**（无 key /
        #       目录不可达）。绝不能只显存活数：那会让「核实 3/12」读成「全绿」，
        #       而未核实站的默认名随时可能已经是僵尸名（R263 正是这么发生的）。
        #   probe_ok=False → 探针自身没跑成，结论不可信，按活警渲染。
        if outcome == "provider_probe":
            runs_tmp["provider_probe"] = {
                "ts": str(r.get("ts") or ""),
                "ok": r.get("probe_ok") is True,
                "total": _num(r.get("sites_total")),
                "sites_ok": _num(r.get("sites_ok")),
                "unknown": _num(r.get("sites_unknown")),
                "unknown_sites": str(r.get("unknown_sites") or ""),
                # R637：未登记 AUTH_MODE 的站（探针走无认证直查）。读侧缺失
                # 按 0 渲染（沿用 R618「读侧缺失按 0」惯例）——**老行没有这个
                # 字段是正常的**，不是"全部站都登记了认证方式"。
                "no_auth_count": _num(r.get("no_auth_count")),
                "no_auth_sites": str(r.get("no_auth_sites") or ""),
                # R695：把"未登记"按**有没有拿到 key** 拆成两类——处置动作完全
                # 相反：auth_gap 是**代码该补 AUTH_MODE 条目**（探针配置缺口），
                # nokey 是**用户该配 secret**。生产实锤：原 no_auth_count=5 已
                # 恒定 3 天 242 次不变，而其中只有 openrouter 有 key 且在用。
                # 读侧缺失按 0 渲染（同上惯例），老数据走 no_auth_* 兜底。
                "auth_gap_count": _num(r.get("auth_gap_count")),
                "auth_gap_sites": str(r.get("auth_gap_sites") or ""),
                "nokey_count": _num(r.get("nokey_count")),
                "nokey_sites": str(r.get("nokey_sites") or ""),
                # R695：认证方式**实测**结论（探针回报事实，不猜）。
                # both_ok_public = 目录公开 ⇒ **无法判定**，不可据此填 AUTH_MODE。
                "auth_probe_results": str(r.get("auth_probe_results") or ""),
                # R618：僵尸名单独成字段。必须与 unknown 分开——僵尸名是**已确证
                # 的事实**（默认名确实不在目录里），未核实只是覆盖缺口。生产
                # 实锤：aihubmix 的 coding-glm-5.3-flash-free 已从 417 模型目录
                # 消失，而同轮有 8 站因缺 key 未核实——若用单一 probe_ok 判据，
                # 这个真僵尸名会被"整轮不可信"吞掉。
                "zombies": _num(r.get("zombie_count")),
                "zombie_sites": str(r.get("zombie_sites") or ""),
                "error": str(r.get("probe_error") or ""),
                "elapsed": _num(r.get("probe_elapsed_sec")),
            }
        # R92：run_summary 行聚合——饱和/零候选/跳过分布的报表端消费，
        # 不再需要手写临时脚本回答"配额是否该调"（R90/R91 分析实录）
        if outcome == "run_summary":
            runs_tmp["n"] += 1
            _el = _num(r.get("run_elapsed_sec"))
            if _el is not None:
                runs_tmp["elapsed"].append(_el)
            # ★ R904：无标的首样本（最近一条有值的即可）
            if r.get("no_token_top_title"):
                runs_tmp["no_token_top_title"] = r.get("no_token_top_title")
                runs_tmp["no_token_top_kind"] = r.get("no_token_top_kind")
                runs_tmp["no_token_top_source"] = r.get("no_token_top_source")
            quota_blocked = r.get("quota_blocked") is True
            hours_blocked = r.get("active_hours_blocked") is True
            # ★ R884：**让额轮不是饱和**。两个子配额闸门（低窗 / 中文窗）为了不被
            #   误读成"零候选"也落 quota_blocked=True；若直接计入饱和，报表会把
            #   "额度被主动让出"显示成"额度用完了"——两者处置完全相反。
            _zh_win = r.get("zh_window_blocked") is True
            _lh_win = r.get("low_hour_blocked") is True
            if _zh_win:
                runs_tmp["zh_window_blocked"] += 1
            if quota_blocked and not (_zh_win or _lh_win):
                runs_tmp["quota_blocked"] += 1
            # R113/R6：配额释放估算取"最近一条带该字段的 run_summary"（行按时间序
            # 追加，后写覆盖先写 = 最新值）。**不能只在 quota_blocked 行里找**：
            # R129 之后正常发帖轮也会写该字段，只在配额行里找会让报表长期显示
            # 一个早已过期的旧估算（正是 R129 要修的问题，读侧当时漏改）。
            if r.get("next_slot_frees"):
                runs_tmp["next_slot_frees"] = r["next_slot_frees"]
            if r.get("next_slot_frees_min") is not None:
                try:
                    runs_tmp["next_slot_frees_min"] = int(r["next_slot_frees_min"])
                except (TypeError, ValueError):
                    pass
            if hours_blocked:
                runs_tmp["active_hours_blocked"] += 1
            cand = int(_num(r.get("candidates")) or 0)
            pub = int(_num(r.get("published")) or 0)
            unproc = int(_num(r.get("unprocessed")) or 0)
            # R653：**配额饱和轮在配额检查处提前 return，根本不进入选稿**。
            # 实证：1777/2078 轮（85.5%）的 candidates/published/unprocessed
            # **全是 0** ⇒ 它们从未走过选稿与排序。
            # 判据用「有候选或已发布或未处理」而非「非饱和」——
            # 后者会把"非饱和但真没稿"错算进选稿轮。
            _entered = bool(cand or pub or unproc)
            runs_tmp["selection_runs" if _entered else "quota_earlyexit_runs"] += 1
            # R662：低窗子配额阻断**独立计数**——它与"配额饱和"都是"没发帖"，
            # 若不分开，护栏会把"额度被低窗吃掉"显示成"额度用完了"，
            # 而这两者的处置完全相反（前者调 LOW_HOUR_CAP，后者调 MAX）。
            # ⚠️ `low_hour_cap` 必须**每轮都落**（不只阻断轮）——
            # 否则"已启用但零阻断"这一状态**没有任何证据**，
            # 护栏会误判为"未启用"（R612：沉默不是通过）。
            if r.get("zh_window_cap") is not None:
                runs_tmp["zh_window_cap"] = r.get("zh_window_cap")
            if r.get("zh_window_sent") is not None:
                runs_tmp["zh_window_sent_last"] = r.get("zh_window_sent")
            if r.get("low_hour_cap") is not None:
                _lc = r.get("low_hour_cap")
                if isinstance(_lc, (int, float)):
                    runs_tmp["low_hour_cap"] = _lc
            if r.get("low_hour_blocked") is True:
                runs_tmp["low_hour_blocked"] += 1
                _lsn = r.get("low_hour_sent")
                if isinstance(_lsn, (int, float)):
                    runs_tmp["low_hour_sent_last"] = _lsn
                try:
                    runs_tmp["low_hour_bj_hours"][int(r.get("low_hour_bj_hour"))] += 1
                except (TypeError, ValueError):
                    pass
            # R666：观测扫描（饱和轮也构建候选，只观测不发布）。
            # ★ `observe_gap_median` 是**全候选池**的真实分差
            #   ⇒ 可把 R665 的"下界估计"升级为**真值**。
            if r.get("observe_scan") is True:
                runs_tmp["observe_runs"] += 1
                _oc = _num(r.get("observe_candidates"))
                if _oc is not None:
                    runs_tmp["observe_candidates"] = (
                        int(_oc) if runs_tmp["observe_candidates"] is None
                        else max(runs_tmp["observe_candidates"], int(_oc)))
                _og = _num(r.get("observe_gap_median"))
                if _og is not None:
                    runs_tmp["observe_gaps"].append(_og)
                _oe = _num(r.get("observe_elapsed_sec"))
                if _oe is not None:
                    runs_tmp["observe_elapsed"].append(_oe)
                _ot = r.get("observe_boost_tags")
                if isinstance(_ot, str) and _ot.strip():
                    for _pair in _ot.split():
                        if ":" in _pair:
                            _k, _v = _pair.rsplit(":", 1)
                            try:
                                runs_tmp["observe_tag_hits"][_k] += int(_v)
                            except ValueError:
                                pass
            if _entered:
                runs_tmp["sel_candidates"] += cand
                runs_tmp["sel_published"] += pub
                runs_tmp["sel_unprocessed"] += unproc
                # R656：**按北京时段拆解选稿供给 vs 实际发出**。
                # 这是 R654/R655 结论的关键修正——必须能区分两种"发不出"：
                #  (a) **候选不足**（该时段没有稿可排）
                #  (b) **配额被占**（候选充足但发不出）
                # 实测生产：高浏览窗内有 62 轮进入选稿、**2673 个候选（充足）**，
                # 却只发出 51 篇 ⇒ 属 (b)。**候选不是瓶颈**，
                # R650 的时段偏置方向正确，只是被"配额位置"限制。
                # 判据用 hour_bj；缺失时归入 unknown（不混入任何时段）。
                try:
                    _bh = int(r.get("hour_bj"))
                except (TypeError, ValueError):
                    _bh = -1
                _b = runs_tmp.get("by_hour_sel")
                if not isinstance(_b, dict):
                    # ⚠️ 不能用 setdefault：键已存在但值为 None 时它返回 None
                    # （预声明了"by_hour_sel": None），比缺键更隐蔽。
                    _b = {"pref_cand": 0, "pref_pub": 0, "pref_runs": 0,
                          "oth_cand": 0, "oth_pub": 0, "oth_runs": 0}
                    runs_tmp["by_hour_sel"] = _b
                if _in_pref_hour(_bh):
                    _b["pref_cand"] += cand
                    _b["pref_pub"] += pub
                    _b["pref_runs"] += 1
                elif _bh >= 0:
                    _b["oth_cand"] += cand
                    _b["oth_pub"] += pub
                    _b["oth_runs"] += 1
            runs_tmp["candidates"] += cand
            runs_tmp["published"] += pub
            runs_tmp["unprocessed"] += unproc
            # 零候选 = 真去抓了但没有候选。配额满/时段外的轮根本没抓（cand=0
            # 只是"没看"），混入会让饱和期被双重标记成"配额饱和 N 轮 / 零候选 N 轮"
            if cand == 0 and pub == 0 and not quota_blocked and not hours_blocked:
                runs_tmp["zero_candidates"] += 1
            # R10：外部依赖降级信号——决定本轮 no_token/盘面缺失是"真的没有"
            # 还是"数据源降级了"（没有它归因会跑偏）。取最近一次出现的值。
            if r.get("symbols_degraded"):
                runs_tmp["symbols_degraded"] = str(r["symbols_degraded"])
            if r.get("market_missing"):
                runs_tmp["market_missing"] = str(r["market_missing"])
            tr = r.get("trending")
            if isinstance(tr, str) and tr.strip():
                runs_tmp["last_trending"] = tr
                # R117：热搜 token 频次——跨快照统计市场注意力的持续度
                for tok in tr.split():
                    runs_tmp["trend_freq"][tok] += 1
            # R190：热点钩子供给（与币种热搜互补的跨域注意力）
            ht = r.get("hot_topics")
            if isinstance(ht, str) and ht.strip():
                runs_tmp["last_hot_topics"] = ht
                runs_tmp["hot_topic_hits"] += 1
            # R193：加权命中数
            _bh = {}
            for _k, _f in (("campaign", "campaign_boost_hits"),
                           ("trend", "trend_boost_hits"),
                           ("hot", "hot_boost_hits"),
                           ("eng_up", "engagement_boost_up"),
                           ("eng_down", "engagement_boost_down")):
                _v = _num(r.get(_f))
                if _v is not None and _v > 0:
                    _bh[_k] = int(_v)
            # R650：时段偏置**单独一路**，不并入 boost_hits。
            # 理由（R611「并列信号不能共用分母」）：这一路回答的是
            # "有多少轮落在高浏览窗 / 偏置搬动了多少候选"，与"命中了哪些加权"
            # 是不同问题；混进同一计数器会让"时段是否生效"永远看不见。
            _hp = _num(r.get("hour_pref_shifted"))
            if _hp is not None:
                runs_tmp["hour_pref_shifted"] += int(_hp)
                runs_tmp["hour_pref_runs"] += 1
            _hw = r.get("hour_pref_in_window")
            if _hw is not None:
                runs_tmp["hour_in_window_runs"] += 1
                if _hw:
                    runs_tmp["hour_in_window_yes"] += 1
            if _bh:
                runs_tmp["boost_runs"] += 1
                for _k, _v in _bh.items():
                    runs_tmp["boost_hits"][_k] += _v
            # R611：每路信号各自的有数据轮数（eng 合并 up/down 为一路）。
            # 判据：字段**存在**即算有数据轮（值为 0 也是有效观测——"这轮没命中"
            # 与"这轮没这个字段"是两件事，只有前者能进命中率分母）。
            for _sig, _flds in (("campaign", ("campaign_boost_hits",)),
                                ("trend", ("trend_boost_hits",)),
                                ("hot", ("hot_boost_hits",)),
                                ("eng", ("engagement_boost_up",
                                         "engagement_boost_down"))):
                if any(_num(r.get(_f)) is not None for _f in _flds):
                    runs_tmp["boost_runs_by_signal"][_sig] += 1
            _cop = r.get("campaign_off_pool")
            if isinstance(_cop, str) and _cop.strip():
                runs_tmp["last_campaign_off_pool"] = _cop
            for k, v in r.items():
                if k.startswith("skipped_") and isinstance(v, (int, float)):
                    runs_tmp["skips"][k[len("skipped_"):]] += int(v)
            # R215：限流高影响放行（放行字段不带 skipped_ 前缀，显式收集）
            _tlb = _num(r.get("token_limit_bypassed"))
            if _tlb is not None and _tlb > 0:
                runs_tmp["token_limit_bypass"] += int(_tlb)
            # ★ R971：闸门侧计数（R953/R961/R963）—— 有数据无出口会让人看不见
            #   闸门到底有没有咬合（放行几次 / 拒绝几次）。
            for _fld in ("token_limit_empty_floor", "token_limit_floor_denied",
                         "token_limit_bypass_denied"):
                _v = _num(r.get(_fld))
                if _v is not None and _v > 0:
                    runs_tmp[_fld] += int(_v)
            # R216：门槛校准两端顶分——窗口内取最大（有则收，历史行无字段不进）
            _ct = _num(r.get("token_limit_capped_top"))
            if _ct is not None and (runs_tmp["token_limit_capped_top"] is None
                                    or _ct > runs_tmp["token_limit_capped_top"]):
                runs_tmp["token_limit_capped_top"] = int(_ct)
                # ★ R879：标题必须与**取最大分那次**同步换，不能取窗口内任意一条
                runs_tmp["token_limit_capped_top_title"] = r.get(
                    "token_limit_capped_top_title")
            _bt = _num(r.get("token_limit_bypass_top"))
            if _bt is not None and (runs_tmp["token_limit_bypass_top"] is None
                                    or _bt > runs_tmp["token_limit_bypass_top"]):
                runs_tmp["token_limit_bypass_top"] = int(_bt)
                runs_tmp["token_limit_bypass_top_title"] = r.get(
                    "token_limit_bypass_top_title")
            # R220：每源入选率累加（有则收，历史行无字段不进）
            for _fname, _fy in (r.get("per_feed_yield") or {}).items():
                if isinstance(_fy, dict):
                    # R621：桶从 [扫描, 入选] 扩到 5 元组，末三位是丢弃归因。
                    # 历史行只有前两项 => 归因累加 0（R621 原则 4：缺失即 0，
                    # 不因旧数据缺字段而崩）。**但"累加出 0"与"字段缺失"必须
                    # 可区分**：前者是观测到没丢，后者是没观测过。故另置
                    # feed_yield_attr 布尔，而不是靠桶长度去反推（桶总是 5 长，
                    # 反推必然误判——这正是 R617 isinstance(int/float) 那类坑）。
                    _agg = runs_tmp["feed_yield"].setdefault(
                        _fname, [0, 0, 0, 0, 0])
                    _agg[0] += int(_fy.get("entries") or 0)
                    _agg[1] += int(_fy.get("kept") or 0)
                    _agg[2] += int(_fy.get("discarded_stale") or 0)
                    _agg[3] += int(_fy.get("discarded_cached") or 0)
                    _agg[4] += int(_fy.get("discarded_dup") or 0)
                    if any(k in _fy for k in ("discarded_stale",
                                              "discarded_cached", "discarded_dup")):
                        runs_tmp["feed_yield_attr"] = True
            # R334：注入截断（R273/R274 写侧，报表此前零出口）
            _ih = _num(r.get("injection_hits"))
            if _ih is not None and _ih > 0:
                runs_tmp["injection_hits"] += int(_ih)
                if isinstance(ts, str) and ts:
                    _p = runs_tmp["source_alarm_last"]
                    if _p.get("injection") is None or ts > _p["injection"]:
                        _p["injection"] = ts
            _isrc = r.get("injection_feeds")
            if isinstance(_isrc, dict):
                for _fn, _fc in _isrc.items():
                    _v = _num(_fc)
                    if _v is not None and _v > 0:
                        runs_tmp["injection_feeds"][str(_fn)] += int(_v)
            # R335：源健康细化（R276 写侧，报表此前零出口）
            for _sk, _dk in (("feeds_empty_sources", "feeds_empty_sources"),
                             ("fetch_timeout_sources", "fetch_timeout_sources")):
                _sv = r.get(_sk)
                if isinstance(_sv, str) and _sv.strip():
                    for _fn in _sv.split(" | "):
                        if _fn.strip():
                            runs_tmp[_dk][_fn.strip()] += 1
                elif isinstance(_sv, (list, tuple)):
                    for _fn in _sv:
                        if _fn:
                            runs_tmp[_dk][str(_fn)] += 1
                if isinstance(_sv, (str, list, tuple)) and _sv and \
                        isinstance(ts, str) and ts:
                    _p = runs_tmp["source_alarm_last"]
                    if _p.get(_sk) is None or ts > _p[_sk]:
                        _p[_sk] = ts
            # R613：feeds_failed（硬故障）最后发生时刻
            if (_num(r.get("feeds_failed")) or 0) > 0 and \
                    isinstance(ts, str) and ts:
                _p = runs_tmp["source_alarm_last"]
                if _p.get("feeds_failed") is None or ts > _p["feeds_failed"]:
                    _p["feeds_failed"] = ts
            # R342：扫描漏斗累加（R276 写侧，报表此前零出口）——总量给基线、
            # 单轮峰值抓异常尖刺；有则收，历史行无字段/零值不进（不抬计数）。
            for _fk in ("fetched", "stale", "cached", "near_dup"):
                _fv = _num(r.get(_fk))
                if _fv is not None and _fv > 0:
                    _acc = runs_tmp["fetch_funnel"][_fk]
                    _acc[0] += int(_fv)
                    if int(_fv) > _acc[1]:
                        _acc[1] = int(_fv)
            # R344：源硬故障/停放计数累加（R90/R278 写侧，报表此前零出口）——
            # int 字段且 >0 才计入"故障轮/停放轮"（历史行无字段或零值不进，
            # 不抬分母、零故障轮不渲染，与漏斗/源健康同零噪音口径）。
            _ffl = _num(r.get("feeds_failed"))
            if _ffl is not None and _ffl > 0:
                runs_tmp["feed_fail_runs"] += 1
                runs_tmp["feed_fail_total"] += int(_ffl)
                if int(_ffl) > runs_tmp["feed_fail_peak"]:
                    runs_tmp["feed_fail_peak"] = int(_ffl)
            # ★★ R922：把**源名**也累加。旧面板只报「硬故障 1062 轮/共 1875 源次，
            #   峰 5」然后写一句「请查源名」——而源名**就在数据里**
            #   （`feeds_failed_sources` 是 " | " 拼接的字符串）⇒ 养护人得手工翻
            #   5000 行遥测才能知道该撤哪个源（R780 同族：数据在、出口没有）。
            #   生产实锤（12-05，1659 轮）：**Watcher.Guru 占 1037 轮失败**，
            #   其余源合计不到 100 ⇒ 一行名字就把"该看谁"回答完了。
            for _fld, _bucket in (("feeds_failed_sources", "feed_fail_by_source"),
                                  ("feeds_parked_sources", "feed_park_by_source")):
                _names = r.get(_fld)
                if not isinstance(_names, str) or not _names.strip():
                    continue
                for _n in _names.split("|"):
                    _n = _n.strip()
                    if _n:
                        runs_tmp[_bucket][_n] += 1
            _fpk = _num(r.get("feeds_parked"))
            if _fpk is not None and _fpk > 0:
                runs_tmp["feed_park_runs"] += 1
                runs_tmp["feed_park_total"] += int(_fpk)
                if int(_fpk) > runs_tmp["feed_park_peak"]:
                    runs_tmp["feed_park_peak"] = int(_fpk)
            # R625：feeds_ok（正常抓到条目的源数）——**三态里唯一没有出口的一态**。
            #
            # 为什么必须补：R344/R613 已把故障(feeds_failed)与停放(feeds_parked)
            # 做成带新鲜度的告警行，但**"本轮几个源健康"从来没渲染过**。后果是
            # 面板只能回答"有没有坏源"，回答不了"还剩几个能用的"——而后者才是
            # 源治理的真正问题（3/9 健康与9/9 健康是两种完全不同的处境）。
            # 生产实测 feeds_ok 均 8.94/最大 9，**9 源几乎轮轮全健康**，这条
            # 事实目前完全不可见。
            #
            # 分母纪律（R621）：feeds_ok 只在**非配额饱和轮**出现（270/276 轮），
            # 因为饱和轮 sys.exit 在抓取之前。所以**不抬分母、不与故障轮混算**——
            # 另立"抓取轮"分母，缺该字段的行不进分母（字段存在即计入，值 0 也是
            # 有效观测：真的一个源都没抓到时 fields 仍在）。
            _fok = _num(r.get("feeds_ok"))
            if _fok is not None:
                runs_tmp["feed_ok_runs"] += 1
                runs_tmp["feed_ok_total"] += int(_fok)
                if int(_fok) < runs_tmp["feed_ok_min"]:
                    runs_tmp["feed_ok_min"] = int(_fok)
                if int(_fok) > runs_tmp["feed_ok_max"]:
                    runs_tmp["feed_ok_max"] = int(_fok)
            # R177：分段耗时（有则收，历史行无字段不进）
            _sl = _num(r.get("sleep_elapsed_sec"))
            if _sl is not None and _sl > 0:
                runs_tmp["sleep_elapsed"].append(_sl)
            _llm = _num(r.get("llm_elapsed_sec"))
            if _llm is not None and _llm > 0:
                runs_tmp["llm_elapsed"].append(_llm)
            _intel = _num(r.get("intel_elapsed_sec"))
            if _intel is not None and _intel > 0:
                runs_tmp["intel_elapsed"].append(_intel)
            # R184：配额边界追赶等待——此前混在 run_elapsed 里无法归因
            _qw = _num(r.get("quota_wait_elapsed_sec"))
            if _qw is not None and _qw > 0:
                runs_tmp["quota_wait_elapsed"].append(_qw)
            # R280：抓取/配图/发布分段——R177 起就随 run_summary 落盘，读侧
            # 从未消费（全史 run_summary 三分段零读取面）：总耗时逼近回调节奏
            # 时"哪一段在吃钟"没有任何报表出口
            for _k in ("fetch_elapsed_sec", "image_elapsed_sec", "publish_elapsed_sec"):
                _v = _num(r.get(_k))
                if _v is not None and _v > 0:
                    runs_tmp[_k.replace("_sec", "")].append(_v)
            # R196：饱和轮情报陈旧度（仅 quota_blocked 轮，避免与发帖回执重复计）
            if quota_blocked:
                _ia = _num(r.get("intel_age_hours"))
                if _ia is not None:
                    runs_tmp["quota_intel_ages"].append(_ia)
                if r.get("intel_degraded") is True:
                    runs_tmp["quota_intel_degraded"] += 1
    s["runs"] = {
        **{k: v for k, v in runs_tmp.items() if k not in ("skips", "trend_freq", "elapsed", "sleep_elapsed", "llm_elapsed", "intel_elapsed", "quota_wait_elapsed", "quota_intel_ages", "fetch_elapsed", "image_elapsed", "publish_elapsed")},
        "skips": dict(runs_tmp["skips"]),
        "trend_freq": dict(runs_tmp["trend_freq"].most_common(8)),
    }
    # R126：单轮耗时聚合——平均/最长（秒），20 分钟节奏下的堆积预警
    if runs_tmp["elapsed"]:
        s["runs"]["avg_elapsed_sec"] = round(sum(runs_tmp["elapsed"]) / len(runs_tmp["elapsed"]), 1)
        s["runs"]["max_elapsed_sec"] = round(max(runs_tmp["elapsed"]), 1)
        s["runs"]["n_elapsed"] = len(runs_tmp["elapsed"])
    # R177：拟人 sleep 与 LLM 分段——总耗时 ~370s 的大头是 pacing 不是模型。
    # R6：各分段样本数必须一起透出——LLM 均值只覆盖"有该字段"的轮次，与
    # "单轮耗时"（覆盖全部轮次）不是同一批样本，不标样本量会读出
    # "分段和 > 总量"的假象（实测 平均 29.7s / LLM 52.0s）。
    if runs_tmp["sleep_elapsed"]:
        s["runs"]["avg_sleep_sec"] = round(sum(runs_tmp["sleep_elapsed"]) / len(runs_tmp["sleep_elapsed"]), 1)
        s["runs"]["max_sleep_sec"] = round(max(runs_tmp["sleep_elapsed"]), 1)
        s["runs"]["n_sleep_sec"] = len(runs_tmp["sleep_elapsed"])
    if runs_tmp["llm_elapsed"]:
        s["runs"]["avg_llm_sec"] = round(sum(runs_tmp["llm_elapsed"]) / len(runs_tmp["llm_elapsed"]), 1)
        s["runs"]["n_llm_sec"] = len(runs_tmp["llm_elapsed"])
    if runs_tmp["intel_elapsed"]:
        s["runs"]["avg_intel_sec"] = round(sum(runs_tmp["intel_elapsed"]) / len(runs_tmp["intel_elapsed"]), 1)
        s["runs"]["n_intel_sec"] = len(runs_tmp["intel_elapsed"])
    # R184：追赶等待均值——R177 分段只覆盖情报/LLM/拟人间隔，18:06/18:29 轮
    # 150~270s 的未解释差额实为 R154 等待；R280 补齐抓取/配图/发布后总账可对平
    if runs_tmp["quota_wait_elapsed"]:
        s["runs"]["avg_quota_wait_sec"] = round(
            sum(runs_tmp["quota_wait_elapsed"]) / len(runs_tmp["quota_wait_elapsed"]), 1)
    # R196：饱和轮情报陈旧度
    if runs_tmp["quota_intel_ages"]:
        _qia = runs_tmp["quota_intel_ages"]
        s["runs"]["avg_quota_intel_age_h"] = round(sum(_qia) / len(_qia), 1)
        s["runs"]["max_quota_intel_age_h"] = round(max(_qia), 1)
    # R280：抓取/配图/发布分段聚合。抓取段直接对 R9 deadline（默认 300s）负责，
    # max 比均值更早暴露逼近；配图段含转码+S3 上传（R110：视频转码以分钟计）；
    # 发布段是币安侧延迟的代理（本地写完≠平台可见）
    for _seg in ("fetch", "image", "publish"):
        _vals = runs_tmp[f"{_seg}_elapsed"]
        if _vals:
            s["runs"][f"avg_{_seg}_sec"] = round(sum(_vals) / len(_vals), 1)
            s["runs"][f"max_{_seg}_sec"] = round(max(_vals), 1)
            s["runs"][f"n_{_seg}_sec"] = len(_vals)
    for prov, vals in lat_tmp.items():
        s["latency_by_provider"][prov] = round(sum(vals) / len(vals), 1)
    for prov, vals in tok_tmp.items():
        s["tokens_by_provider"][prov] = {
            "avg": int(round(sum(vals) / len(vals), 0)),
            "total": int(sum(vals)),
        }
    # R612：浏览加权表覆盖审计。回答一个此前没人能回答的问题——
    #「R608 到底在给哪些币加分/减分，被min_n 挡在表外的又是哪些」。
    # by_token 已是**首标的**发布量（与 main.apply_engagement_boost 的
    # extract_tokens(...)[0] 同口径），所以"发得多"与"进表"是直接可比的。
    _eng = load_token_engagement()
    if _eng and _eng["tokens"]:
        _mn = _eng["min_n"]
        _in, _out = [], []
        for _tk, _rec in _eng["tokens"].items():
            _pub_n = int(s["by_token"].get(_tk, 0))
            _item = {"token": _tk, "n": _rec["n"],
                     "median_views": _rec["median_views"], "published": _pub_n}
            (_in if _rec["n"] >= _mn else _out).append(_item)
        _in.sort(key=lambda x: -x["median_views"])
        _out.sort(key=lambda x: -x["median_views"])
        s["eng_boost"] = {"min_n": _mn, "in_table": _in, "out_table": _out}

    # R654：滚动 24h 配额的**真实水位**——R653「86% 轮次提前退出」的根因。
    # 机制（main.py:9152）：`sent_24h = count_since(24)` 是**滚动**窗口，
    # 且`>= MAX_DAILY_POSTS` 即提前 return。⇒ 每篇帖发布时，
    # 它的"前 24h 已发数"决定当时还剩多少配额。
    # 实测：该值在**高浏览窗（北京 08–10 = UTC 00–02，R973；旧读数 10.8/12 系 09-12 口径）**
    # ⇒ **配额在发帖前就已接近饱和**，任何排序优化都几乎无从下手。
    # 这解释了 R650 时段偏置为何在当前结构下难以见效：不是权重不够，
    # 而是**窗口里根本没有空位**。
    try:
        # ★★ R918：`max_daily_posts` 只写在 **run_summary** 行（发布行没有该字段），
        #   而旧实现从**发布行**读（还要求 hour_bj 非空）⇒ 永远读不到 ⇒ `_qmax`
        #   恒为兜底 12。生产实证（12-04 线上件，5000 行）：**1564 条 run_summary
        #   全部是 60**，而面板打出「58.0/12（483%）」——**百分比 >100% 本身就是
        #   这个 bug 的自证**（真实水位 58/60 = 97%）。
        #   ⚠️ 后果不只是显示难看：下面那两行"提高配额线性增产 +33%/+67%"是按 12
        #   算的；在真实配额 60 下 +4/+8 篇只有 +7%/+13% ⇒ 面板等于**建议用户把
        #   产量砍到 1/4，却把它写成"增产"**（R843 同族：没有出处的数字会反过来
        #   指导错误决策）。
        _qmax, _qsrc = 12, "fallback"
        for _r in rows:
            _qv = _num(_r.get("max_daily_posts"))
            if _qv is None:
                continue
            try:
                _qv = int(_qv)
            except (TypeError, ValueError):
                continue
            if _qv <= 0:
                continue        # 0 = 不限额，不是"上限 0"
            _qmax, _qsrc = _qv, "field"   # rows 按时间追加 ⇒ 后者覆盖前者（取最新）
        _pts = []
        for _r in rows:
            if not _is_delivery_outcome(_r.get("outcome")):
                continue
            _t = _parse_iso(_r.get("ts"))
            if _t is not None:
                _pts.append((_t, _r.get("hour_bj")))
        _pts.sort(key=lambda x: x[0])
        _win = []
        _all_occ, _pref_occ, _oth_occ = [], [], []
        _slot_release = []          # R655：每篇帖"退出窗口"的北京小时
        _last_slot_h = []           # 抢到"最后一个空位"的那些帖的北京小时
        for _t, _hbj in _pts:
            _lo = _t - timedelta(hours=24)
            while _win and _win[0] < _lo:
                _win.pop(0)
            _c = len(_win)
            _win.append(_t)
            _all_occ.append(_c)
            # R655：窗口空位在**该帖 ts+24h** 释放 ⇒ 释放时刻的北京小时
            # 就是 24 小时前的发帖时段。滚动窗口让"夜间发帖→夜间释放→
            # 夜间再发帖"形成**严格对角自锁**（实测交叉表 24/24 全对角），
            # 仅 18% 的释放时刻落在高浏览窗 ⇒ **排序无法打破（时间不可逆）**。
            try:
                _bhj = int(_hbj)
            except (TypeError, ValueError):
                _bhj = -1
            if _bhj >= 0:
                _slot_release.append(_bhj)      # +24h 不跨北京日边界
                if _c == _qmax - 1:
                    _last_slot_h.append(_bhj)
            if _in_pref_hour(_bhj):
                _pref_occ.append(_c)
            elif _bhj >= 0:
                _oth_occ.append(_c)
        if _all_occ:
            _ls_n = len(_last_slot_h)
            _last_slot_share = 100 * _ls_n / len(_all_occ) if _ls_n else None
            _last_slot_pref = (100 * sum(1 for h in _last_slot_h if _in_pref_hour(h))
                               / _ls_n if _ls_n else None)
            s["quota_window_occupancy"] = {
                "max": _qmax,
                "max_source": _qsrc,
                "all_median": statistics.median(_all_occ),
                "pref_window_median": (statistics.median(_pref_occ)
                                       if _pref_occ else None),
                "other_median": (statistics.median(_oth_occ)
                                 if _oth_occ else None),
                "samples": len(_all_occ),
                # R655
                "last_slot_share": _last_slot_share,
                "last_slot_pref": _last_slot_pref,
                "slot_release_pref_share": (
                    100 * sum(1 for h in _slot_release if _in_pref_hour(h))
                    / len(_slot_release) if _slot_release else None),
            }
    except (TypeError, ValueError, KeyError):
        # 口径不可解析时**不静默给0**——"量不到"与"量到 0"必须能区分（R612）
        s["quota_window_occupancy"] = None

    return s


def auth_gap_hint(verdict) -> str:
    """R919：把探针的**实测结论串**翻译成"接下来该做什么"。

    ⚠️ 为什么必须翻译、不能让人"照抄结论"：探针的结论串与 `AUTH_MODE` 的**取值**
    不是同一套字面量——
      · 结论 `bearer_ok` ⇒ 应填 `"bearer"`（少一个 `_ok`）。原样照抄会写进一个
        `_try_auth` 不认识的 mode，而 `_try_auth` 对未知 mode 会**静默退回 bearer**
        ⇒ 配置看着"填好了"，实际仍是猜的（R619 同族："方式错了"被报成"key 坏了"）。
      · 结论 `both_ok_public` ⇒ 目录公开、两种方式都成功 = **无法判定**；
        填哪个都可能是错的（`probe_provider_models._probe_auth_mode` 的 docstring
        与读侧注释都明写"不可据此填 AUTH_MODE"）。
    生产实证（12-04 线上件）：面板原文
        「认证方式实测：`both_ok_public`（照此补 AUTH_MODE 即可）」
    ——**把"无法判定"当成了"照这个填"**，而它不仅不能填，值本身也不是合法 mode。
    """
    v = str(verdict or "").strip()
    # ⚠️ 原始结论串要**保留可读**（审计/排障要能对回探针输出），
    #    但必须紧跟"该填什么/别填"——只给结论串等于让人猜。
    if v == "bearer_ok":
        return ("认证方式实测：`bearer_ok`（`Bearer` 被接受、`?key=` 被拒）"
                "⇒ `AUTH_MODE` 填 `\"bearer\"`（**不是**照抄结论串）")
    if v == "query_ok":
        return ("认证方式实测：`query_ok`（`?key=` 被接受、`Bearer` 被拒）"
                "⇒ `AUTH_MODE` 填 `\"query\"`（**不是**照抄结论串）")
    if v == "both_ok_public":
        return ("认证方式实测：`both_ok_public`——目录公开、两种方式都成功 "
                "⇒ **无法判定**，**不要**填 `AUTH_MODE`（填哪个都可能是错的）")
    if v.startswith("both_rejected"):
        return ("认证方式实测：`%s`——两种方式都被拒 "
                "⇒ **先查 key 是否失效**（不是方式问题）" % v)
    if v.startswith("error"):
        return ("认证方式实测：`%s`——本轮测不出（网络/解析异常）"
                "⇒ 下轮再看，别据此改配置" % v)
    if not v:
        return "本轮未取到实测结论（需 CI 注入对应 secret）"
    return "认证方式实测：`%s`（未知结论形态，按 probe 的 docstring 判读）" % v


def vocab_reconcile_lines(intel_path: str = None) -> list:
    """R928b：**词表覆盖对账**——当期情报里的活动名，词表命中不了哪些。

    ★ 为什么要进面板（R864 已经把它做进了日报）：
      日报只投递到钉钉，而钉钉 token 自 10-10 起失效 ⇒ 对账一直在生成、
      **从未送达任何人**。第 14 次词表落后（R928）就是这样发生的：
      对账其实**报对了**（输出里就有 "Zero Gas Fees on Binance Wallet Gacha"），
      只是没人看见。指标面板是每轮都会被读的 ⇒ 同一条信息必须也出现在这里。
    ★ 这是**启发式提示、不是门**：命中不了 ≠ 一定要加词，由人判断（R864 纪律）。

    返回若干行（不带缩进）。读不到情报时返回一行说明（"量不到" ≠ "全覆盖"）。
    """
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = intel_path or os.path.join(root, "campaign_intel.json")
    try:
        with open(path, encoding="utf-8") as f:
            guidance = (json.load(f) or {}).get("strategy_guidance") or ""
    except FileNotFoundError:
        return ["🧩 词表对账：无 campaign_intel.json ⇒ 未判（不是「全覆盖」）"]
    except Exception as e:
        return ["🧩 词表对账：读取失败（%s）⇒ 未判" % type(e).__name__]
    if not guidance.strip():
        return ["🧩 词表对账：情报无 strategy_guidance ⇒ 未判"]
    try:
        import campaign_vocab as _cv
        miss = _cv.uncovered_activity_terms(guidance)
    except Exception as e:
        return ["🧩 词表对账：对账失败（%s）⇒ 未判" % type(e).__name__]
    if miss:
        return ["🧩 词表对账：**%d 个候选未命中** —— %s" % (len(miss), " ｜ ".join(miss)),
                "↳ 当期情报里像活动名、但词表认不出的片段 ⇒ 提及率被**低估**；"
                "人工判断是否补词（启发式，非门槛）"]
    return ["🧩 词表对账：当期情报的活动名**全部命中** ✓"]


def _reject_cause(reason) -> str:
    """R804：未交付故事的**末次拒因**归类（用于日报点名"为什么丢"）。

    只做粗粒度归因，不替代 main.py 的失败分类：这里回答的是运营问题
    "丢的稿主要死在通道失控还是限额"，不是"哪条通道永久死"。
    顺序敏感：生产 reason 常同时含"预算/finish=length/吐空"，
    必须先判预算失控，否则会被"吐空"抢走。
    """
    s = str(reason or "")
    # ★★ R813：**R810 的「全冷却跳过」必须单独归类**。它是主动止损（避免烧配额），
    #   不是通道故障；生产实证（10-20 日报）24h 未交付 34 篇里 **20 篇**是这一类，
    #   旧归类把它算进"其他" ⇒ 运营看到"其他 20"完全无法行动，而真实主因
    #   （池枯竭主动跳过）反而被掩盖。同理补 R802 的语种跑偏。
    if "冷却期" in s or "无可用通道" in s:
        return "全冷却跳过"
    if "语种跑偏" in s:
        return "语种跑偏"
    if "finish=length" in s or "残句" in s or "预算" in s:
        return "通道预算/失控"
    if "429" in s or "rate-limit" in s or "Rate limit" in s:
        return "429 限额"
    if "timed out" in s.lower() or "timeout" in s.lower():
        return "超时"
    if "空回" in s or "吐空" in s or "empty" in s.lower():
        return "空回"
    return "其他"


def funnel(rows):
    """发布成功率漏斗（R119 改故事口径）：分母 = "真正进入 LLM 尝试的故事"。
    此前按行计数，但 failover 让一个故事落多行（生产实证 13:03Z：b.ai 429 拒一行
    + openrouter 发布一行；12:48Z：拒一行 + 外层 failed 一行）——同一故事被算
    两次尝试，4 天实测行口径 30.5% vs 故事口径 66.7%，failover 噪声把成功率腰斩。
    故事键 = (日期, title)：拒稿行与投递行都带 title 截断（news_id 仅投递侧有，
    title 是唯一全侧可用键）；跨日同题按不同故事计。无 title 孤儿行（异常路径）
    退化为旧行计数，历史测试语义不变。
    返回额外带 failover_rescued = 先拒稿后投递的故事数（failover/重试救回量，
    衡量多提供商链的真实价值）。"""
    delivered_stories: set = set()
    rejected_stories: set = set()
    attempted_stories: set = set()
    last_rej: dict = {}          # ★ R804：(date,title) -> 末次拒稿行（按 ts 取最新）
    orphan_attempted = 0
    orphan_delivered = 0
    for r in rows:
        if not isinstance(r, dict) or r.get("dry_run") is True:
            continue
        outcome = str(r.get("outcome", ""))
        is_del = _is_delivered(r)
        title = str(r.get("title") or "").strip()
        if not title:
            # 孤儿行退化为行计数
            if is_del:
                orphan_delivered += 1
            elif outcome in ATTEMPT_OUTCOMES and r.get("stage") != "campaign_intel":
                orphan_attempted += 1
            continue
        key = (str(r.get("ts", ""))[:10], title)
        if is_del:
            delivered_stories.add(key)
            attempted_stories.add(key)
        elif outcome in ATTEMPT_OUTCOMES and r.get("stage") != "campaign_intel":
            attempted_stories.add(key)
            if outcome in ("llm_rejected", "llm_failed", "publish_failed"):
                rejected_stories.add(key)
                _prev = last_rej.get(key)
                if _prev is None or str(r.get("ts") or "") >= str(_prev.get("ts") or ""):
                    last_rej[key] = r
    delivered = len(delivered_stories) + orphan_delivered
    attempted = len(attempted_stories) + orphan_attempted + orphan_delivered
    # ★★ R804：未交付故事的末次拒因归类。生产实证（10-19 24h）：
    #   attempted 68 / delivered 58 ⇒ 10 篇未交付，日报只报"尝试失败率 38~59%"，
    #   读者会误以为没丢稿；实际 7 篇死于 openrouter 失控啰嗦（9,868 字符残句 /
    #   耗 14k~16k token 吐空）、3 篇死于 Google 429（Retry-After 7~9h）。
    lost_keys = rejected_stories - delivered_stories

    def _cause_of(_row) -> str:
        # ★ R813：质量/数字门是**内容侧**拒因，与通道侧分开点名——否则运维会把
        #   "内容被拦"和"通道挂了"混在一类里（R731 家族）。
        _st = str((_row or {}).get("stage") or "")
        if _st == "quality":
            return "内容质量"
        if _st == "numbers":
            return "数字门"
        # ★ R877：网关内容审核是**内容侧**拒因（R813 口径：别混进"通道挂了"）。
        #   它不进跨运行断路器 ⇒ 不会出现在 permanent/冷却面板里；若不在这里点名，
        #   运维只看到"尝试失败率上升"，完全不知道是审核拦的、也无从行动。
        if _st == "moderation":
            return "网关审核"
        return _reject_cause((_row or {}).get("reason"))

    _causes = collections.Counter(_cause_of(last_rej.get(k) or {}) for k in lost_keys)
    return {"attempted": attempted, "delivered": delivered,
            "rate": round(delivered / attempted, 3) if attempted else None,
            "failover_rescued": len(rejected_stories & delivered_stories),
            "lost": attempted - delivered,
            "lost_causes": dict(_causes)}


def _top(counter, n=TOP_N):
    return counter.most_common(n)


def _format_permanent_failures(counter, last_seen=None, last_success=None):
    """R302：把 (provider, 原因) → 次数 渲染成 '提供商 (原因 ×N)'，命中数降序
    （最该处理的排最前）；空计数器返回空串（沿用"停放的源"零命中零噪音惯例）。
    R304：带 last_seen（(provider,原因)→末次 ISO ts）时追加 '最近 MM-DD'。

    R616：返回 (活警段, 退役段) 两段而非单串。判据是**末次失败与末次成功的时间
    先后**，不是日期本身：
      - 末次成功晚于末次失败 → 该通道此后仍在成功出稿，永久失败**已自愈**
        （典型：某个免费模型被下架后默认名换成聚合路由，通道反而更健康了）
        → 归入退役段，只保留信息不催人工处置；
      - 末次失败晚于末次成功 → 此后再没成功过，**仍死**，需人工处置。
    缺时间戳时归入活警（未知 ≠ 已解决，与 R613 同一方向）。
    """
    if not counter:
        return ("", "")
    last_seen = last_seen or {}
    last_success = last_success or {}
    live, retired = [], []
    for (prov, label), cnt in counter.most_common():
        ts = last_seen.get((prov, label))
        # 失败键是 provider/model，成功键只有 provider —— 取前缀匹配到最近的
        # provider 段（键内不含空格，直接按 "/" 切第一段即 provider 名）。
        ok = last_success.get(prov.split("/", 1)[0])
        recovered = (isinstance(ts, str) and isinstance(ok, str)
                     and len(ts) >= 10 and len(ok) >= 10 and ok > ts)
        seg = f"{prov} ({label} ×{cnt}"
        if isinstance(ts, str) and len(ts) >= 10:
            seg += f", 最近 {ts[5:10]}"
        if recovered:
            seg += "，此后该通道已恢复出稿"
        seg += ")"
        (retired if recovered else live).append(seg)
    return (" | ".join(live), " | ".join(retired))


def _provider_pool_from_main(main_path=None):
    """R623：AST 解析 main.py 的 extra_keys 字面量键名 → 池内通道清单。

    为什么必须 AST 而不是 import / 正则 / 硬编码（R617 已立判据，此处复用）：
    - import main 有副作用（读环境、写状态文件），报表必须保持纯只读；
    - 正则改个缩进就静默漏站（R615 硬编码 2 站、池内 12 站，历史 3 次僵尸名
      事件 2 次落在盲区）；
    - 硬编码清单与池定义各改一处，必然漂移。

    解析失败**必须响亮失败并返回空**（空池 = 面板显式报"失明"），
    绝不能静默退化成"全部通道都已被尝试"——那是把未知显示成通过（R617 纪律：
    沉默不是通过）。
    """
    try:
        import ast
    except Exception:
        return []
    tree = _parse_main_ast(main_path)
    if tree is None:
        return []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "extra_keys":
                    if isinstance(node.value, ast.Dict):
                        return [k.value for k in node.value.keys
                                if isinstance(k, ast.Constant) and isinstance(k.value, str)]
    return []




def _bypass_impact_from_main(main_path=None):
    """★★ R763：AST 解析 main.py 的 `TOKEN_LIMIT_BYPASS_IMPACT`（放行门槛）。

    ★ 为什么不写死 30：**R731 家族——报告不得自算生产口径**。该门槛是 env
      可配的（`_env_int("TOKEN_LIMIT_BYPASS_IMPACT", 30)`），写死会让"改了
      env 之后报告静默失真"——R719 三处错档位同根（脚本自己算了一遍生产
      逻辑：喂错参数、用错基线、默认值过期），修法就是口径只留一份实现。
    ★ 为什么不 import main：模块级副作用（读环境、写状态文件），报表必须纯
      只读（R623 同款判据）⇒ 走 AST（R657 缓存，零重复解析）。
    ★ 解析失败/形态变更返回 None ⇒ 调用方把该列显示 `?` 并说明，**绝不退回
      写死的 30**（R617：沉默不是通过；R718：静默降级让缺陷完全隐身；
      "算错的报告比没有报告更糟"）。
    """
    import ast
    tree = _parse_main_ast(main_path)
    if tree is None:
        return None
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        for tgt in node.targets:
            if (isinstance(tgt, ast.Name)
                    and tgt.id == "TOKEN_LIMIT_BYPASS_IMPACT"):
                v = node.value
                # 形态1：纯字面量（TOKEN_LIMIT_BYPASS_IMPACT = 30）
                if isinstance(v, ast.Constant) and isinstance(v.value, int):
                    return v.value
                # 形态2：_env_int("...", 30) ⇒ 取默认值（第二参）
                if (isinstance(v, ast.Call) and len(v.args) >= 2
                        and isinstance(v.args[1], ast.Constant)
                        and isinstance(v.args[1].value, int)):
                    return v.args[1].value
    return None


def _natural_score_gaps(rows):
    """R665：自然候选 `impact_score` 的**相邻唯一值间距**（排序分差的中位）。

    ★ 这是"加权要跨过多少个名次"的基准线：
    若候选分只有 …20、21、22…，相邻间距 1 分 ⇒ 加 4 分能跨 4 个名次；
    若分很稀（…20、28…，间距 8）⇒ 加 4 分**连一个名次都跨不过**。

    ⚠️ **必须排除人工置顶种子**（`PRIORITY_SEED_SCORE=999`，R661）：
    否则稀疏度被它撑大，会把"幅度够不够"**判反**。
    ⚠️ 只用**已发布回执**的分（这是我们能观测到的分布），
    **不是当轮全部候选**（那没有落盘）⇒ 属**下界估计**，须在渲染里说明。
    """
    vals = []
    for r in rows or []:
        if r.get("outcome") != "binance_published":
            continue
        if str(r.get("source") or "").startswith("priority_seed"):
            continue
        v = _num(r.get("impact_score"))
        if v is not None:
            vals.append(v)
    if len(vals) < 3:
        return []
    u = sorted(set(vals))
    return sorted(u[i + 1] - u[i] for i in range(len(u) - 1))


def _boost_effectiveness_from_main(main_path=None):
    """R661：AST 判定**每个改`impact_score` 的加权是否真的区分候选**。

    ★ R660 血泪：给**所有**候选减同一个常数 ⇒
      `(s_i − a) − (s_j − a) = s_i − s_j` ⇒ 相对顺序不变 ⇒ **零影响**。
      而它有完整注释、遥测字段、单元测试、护栏输出——**看起来已实现**。
    ⇒ 这个"看起来实现了"必须能被**机械判定**，否则会反复有人踩。

    **判据（只看代码结构，不跑生产）**：
      ·加减分被包在 `if` 内 ⇒ 只有**部分**候选被改分 ⇒ **真区分**
      · 加减分在循环体内**无条件**执行 ⇒ **全部候选同量平移** ⇒ **零影响**

    ⚠️ "有条件"不保证真区分——条件恒真（如 `if True`）同样是平移。
    故本函数**只报告结构事实**（无条件平移 / 全部有条件），
    由渲染层如实标注，不替读者下"一定有效"的结论（R651：显著≠可行动）。

    返回 `{方法名: {"guarded": n, "unguarded": m, "amps": [...]}}`；
    解析失败返回 `{}`（调用方须显式报"无法判定"，不得静默当"全部正常"）。
    """
    try:
        import ast
    except Exception:
        return {}
    tree = _parse_main_ast(main_path)
    if tree is None:
        return {}
    out = {}
    try:
        cls = next(n for n in tree.body
                   if isinstance(n, ast.ClassDef) and n.name == "NewsFetcher")
    except StopIteration:
        return {}
    for fn in cls.body:
        if not isinstance(fn, ast.FunctionDef):
            continue
        def _is_score_target(t):
            return (isinstance(t, ast.Subscript)
                    and isinstance(t.value, ast.Name)
                    and t.value.id == "item"
                    and isinstance(t.slice, ast.Constant)
                    and t.slice.value == "impact_score")

        # ⚠️ **必须同时抓 AugAssign 与直接赋值**（R661 修复）：
        # `apply_hour_preference_boost`（R660 已证无效的那个）写的是
        #   `item["impact_score"] = cur - PENALTY`
        # **不是** `item["impact_score"] -= PENALTY`
        # 首版审计只认 AugAssign ⇒ **漏掉了它**，报表因此显示
        # "4 个加权全部有条件区分"，而最无效的那个恰好不在其中。
        # ⇒ **判据覆盖不全时，护栏会给出虚假安心**（R612 变体）。
        subs = []
        for _n in ast.walk(fn):
            # ⚠️ `ast.Assign` 的目标是**复数** `.targets`，`.target` 是
            # `ast.AugAssign` 才有的单数属性。写成 `getattr(_n, "target")`
            # 会让所有直接赋值**静默漏掉**——R661 首版就是这么漏掉
            # `apply_hour_preference_boost` 的。
            if isinstance(_n, ast.AugAssign):
                if _is_score_target(_n.target):
                    subs.append(_n)
            elif isinstance(_n, ast.Assign):
                for _t in _n.targets:
                    if _is_score_target(_t) and isinstance(_n.value, ast.BinOp) \
                            and isinstance(_n.value.op, (ast.Sub, ast.Add)):
                        subs.append(_n)
                        break
        if not subs:
            continue
        guarded = unguarded = 0
        for a in subs:
            # 沿父链判断该赋值是否位于某个 `if` 的 body 内
            inside_if = False
            for parent in ast.walk(fn):
                for child in ast.iter_child_nodes(parent):
                    if child is a and isinstance(parent, ast.If):
                        inside_if = True
                        break
                if inside_if:
                    break
            if inside_if:
                guarded += 1
            else:
                unguarded += 1
        amps = []
        for a in subs:
            if isinstance(a, ast.AugAssign):
                sign = "+" if isinstance(a.op, ast.Add) else "-"
                amps.append(sign + ast.unparse(a.value))
            else:      # Assign: value 形如 `cur - PENALTY`
                v = a.value
                if isinstance(v, ast.BinOp):
                    sign = "+" if isinstance(v.op, ast.Add) else "-"
                    amps.append(sign + ast.unparse(v.right))
        out[fn.name] = {"guarded": guarded, "unguarded": unguarded,
                        "amps": list(dict.fromkeys(amps))}
    return out


def _time_pref_penalty_from_main(main_path=None):
    """R660：AST 读 `TIME_PREF_PENALTY` 的真实值（main.py:447）。

    **为什么必须探而不是硬编码**：R650 的偏置幅度写在 `main.py`，
    报表若硬编码 2，两者会各自漂移——而**这个数字的大小直接决定
    偏置是否可能有效**（相对 impact_score 跨度可以忽略不计）。
    判据同 R617：import 有副作用、正则会误匹配、硬编码必然漂移。

    读不到返回 None，调用方**显式渲染"幅度未知"**，
    绝不静默用 0 代替（R612：沉默不是通过）。
    """
    try:
        import ast
    except Exception:
        return None
    tree = _parse_main_ast(main_path)
    if tree is None:
        return None
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "TIME_PREF_PENALTY":
                    if isinstance(node.value, ast.Constant) and \
                            isinstance(node.value.value, (int, float)):
                        return node.value.value
    return None


def _priority_pinned_from_main(main_path=None):
    """R621：AST 解析 main.py 的 priority 置顶通道清单。

    main._ordered_providers 的真实调用顺序是三层：运行内失败数 → -priority →
    延迟/成本分。**priority 在延迟之前**——用户显式置顶的通道（如 stepfun 系，
    2026-09-23「多用 step5」）无视延迟插队先试。而通道位次行此前按纯延迟排序
    并宣称「靠前先试」，会让人把 15.5s 的 google 误当首选（实测它是链尾兜底，
    只发 1 篇；真正的首选 stepfun-flash 发了 28 篇）。

    匹配 main.py 的实际写法：
        if p.name == "Preset-xxx":
            p.priority = <expr>
    解析失败/找不到返回空集——空集 = 无置顶通道，显示回退到纯延迟序（不撒谎，
    只是缺一层信息；与 _provider_pool_from_main 的「响亮失败」判据同源）。
    """
    pinned = []
    tree = _parse_main_ast(main_path)
    if tree is None:
        return []
    try:
        import ast
    except Exception:
        return []

    def _name_in_test(test):
        """从 `p.name == "Preset-xxx"` 里取 "Preset-xxx"；取不到返回 None。"""
        if isinstance(test, ast.Compare) and len(test.ops) == 1 \
                and isinstance(test.ops[0], ast.Eq) and len(test.comparators) == 1:
            cmp = test.comparators[0]
            if isinstance(cmp, ast.Constant) and isinstance(cmp.value, str):
                return cmp.value
        return None

    # 扁平遍历：任何 `if <x>.name == "Preset-xxx"` 且 if/elif 体内出现
    # `.priority =` 赋值的，都视为置顶通道。
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        name = _name_in_test(node.test)
        if name is None:
            continue
        for sub in ast.walk(ast.Module(body=node.body + (node.orelse or []),
                                       type_ignores=[])):
            if isinstance(sub, ast.Assign):
                for tgt in sub.targets:
                    if isinstance(tgt, ast.Attribute) and tgt.attr == "priority":
                        if name not in pinned:
                            pinned.append(name)
                        break
    return pinned


def _provider_dispatch_order(by_provider, reject_by_provider, latency_by_provider,
                            pinned=None):
    """R337：把「发/拒」计数按 failover 实际调用顺序汇总成每通道一行，回答反复出现的
    「某源份额低=没在用？」误读——链尾的兜底源天然只在前序全挂时才够得到，份额小
    不等于闲置。键统一折叠到短通道名（who.split('/',1)[0]，与 latency_by_provider
    同粒度=failover 单元；openrouter 名下多模型合并计入一个通道）；剔除 '-'/'unknown'/
    空通道（非真实通道无法归位）。无延迟样本的通道排在有延迟者之后（视为链尾未知位）。
    返回 [(prov, 发, 拒, 延迟或None), ...]；无可归位数据返回 []。

    R621：**置顶通道先行**。main._ordered_providers 的真实顺序是
    失败数 → -priority → 延迟分——priority 在延迟**之前**。此前本函数按纯延迟排序
    并宣称「靠前先试」，把 15.5s 的 google 排到链首，而真实首选是用户置顶的
    stepfun-flash（生产实录：stepfun-flash 发 28 篇、google 只发 1 篇）。
    pinned（来自 _priority_pinned_from_main）按 main.py 实际写法解析，置顶通道
    固定排在非置顶之前；置顶组内部仍按延迟序（AST 拿不到 priority 数值，组内序是
    近似——对现状恰好正确：flash(25.6s) 先于 step-5(82.9s)）。解析失败返回空集，
    显示回退纯延迟序（缺一层信息但不撒谎，与 _provider_pool_from_main 同判据）。"""
    pub = collections.Counter()
    rej = collections.Counter()
    for who, cnt in (by_provider or {}).items():
        pub[str(who).split("/", 1)[0]] += cnt
    for who, cnt in (reject_by_provider or {}).items():
        rej[str(who).split("/", 1)[0]] += cnt
    provs = {p for p in (set(pub) | set(rej)) if p and p not in ("-", "unknown")}
    lat = latency_by_provider or {}
    inf = float("inf")
    rows = [(p, pub.get(p, 0), rej.get(p, 0), lat.get(p)) for p in provs]
    pinned = set(pinned or [])

    def _sort_key(t):
        # 置顶通道在前（0），其余在后（1）；组内按延迟升序，无延迟样本视为链尾
        return (0 if t[0] in pinned else 1,
                t[3] if t[3] is not None else inf,
                -(t[1] + t[2]), t[0])

    rows.sort(key=_sort_key)
    return rows


CTA_RE = re.compile(r"(扣|打)\s*[123]")
PROMO_RE = re.compile(r"Black ?Friday|Bonanza|Tournament|Season|大师赛|活動頁|活动页|官方入口"
                      r"|返佣|返傭", re.I)


def text_skeleton(rows):
    """★ R895：正文**结构**指标（段数集中度 / 二选一 CTA / 推广句）。

    只统计有 `final_text` 的发布行；样本 <5 返回 None。
    为什么要有这一条：现有雷达全是"句内"指标（句长 CV、复读短语、套话），
    结构层（几段、怎么收尾、带不带活动）此前**完全不可见**。
    ⚠️ 只报事实：高集中度不等于差，但它 + 点赞率≈0 同时出现时该有人看。
    """
    texts = [r.get("final_text") for r in (rows or [])
             if str(r.get("outcome", "")).startswith("binance_published") and r.get("final_text")]
    if len(texts) < 5:
        return None
    paras = collections.Counter(
        len([x for x in t.split("\n\n") if x.strip()]) for t in texts)
    n = len(texts)
    top2 = sum(c for _k, c in paras.most_common(2))
    return {
        "n": n,
        "para_top": paras.most_common(2),
        "para_share": top2 / float(n),
        "cta": sum(1 for t in texts if CTA_RE.search(t)) / float(n),
        "promo": sum(1 for t in texts if PROMO_RE.search(t)) / float(n),
    }


def render_text(s, rows=None):
    """人类可读简报"""
    lines = [
        "## metrics 遥测简报",
        f"- 样本: {s['total']} 行"
        + (f"（时间跨度 {s['ts_min'][:16]} → {s['ts_max'][:16]}）" if s["ts_min"] else "（尚无带时间戳样本）")
        + (f"，其中 {s['dry_skipped']} 行 dry-run 已排除" if s["dry_skipped"] else ""),
        f"- outcome 分布: {dict(s['by_outcome']) or '—'}",
    ]
    # R330：错误报警因 0 渠道被丢弃必须单独成行——混在 outcome 分布里等于消失
    # （生产实锤：R301 permanent 报警进黑洞，_alert_state 全史为空才发现）。
    # R614：与 R613 同源——这行是全史累计，缺时间维度时陈迹与"此刻仍在丢报警"
    # 同貌。生产实测最后一条静默丢弃距今 66h，渠道 0 个是**持续状态**（不是
    # 瞬时事件），所以主体措辞不变（配置指引长期有效），只补"最后发生"让
    # 读者知道最近一次丢的是什么、隔了多久。
    if s['by_outcome'].get('alert_dropped_no_channel'):
        _drop = [r for r in (rows or [])
                 if r.get("outcome") == "alert_dropped_no_channel"]
        _dlast = ""
        if _drop:
            _ts_d = max((str(r.get("ts") or "") for r in _drop), default="")
            if _ts_d:
                _dlast = _ts_d[:16].replace("T", " ")
        _note_d = f"，最后发生 {_dlast}" if _dlast else ""
        lines.append(
            f"  📵 运营报警静默丢弃 ×{s['by_outcome']['alert_dropped_no_channel']}"
            f"（通知渠道 0 个{_note_d}，permanent 失败/崩溃等错误报警未能送达"
            f"——请配置 SERVERCHAN_KEY/PUSHPLUS_TOKEN/BARK_KEY/TELEGRAM_*/"
            f"WEBHOOK_URL 任一）")
    # R933：Issue 兜底是"送达成功"，不能和上面的静默丢弃混为一谈。
    if s['by_outcome'].get('alert_delivered_github_issue'):
        _issue = [r for r in (rows or [])
                  if r.get("outcome") == "alert_delivered_github_issue"]
        _ts_i = max((str(r.get("ts") or "") for r in _issue), default="")
        _note_i = f"，最后发生 {_ts_i[:16].replace('T', ' ')}" if _ts_i else ""
        lines.append(
            f"  🛟 GitHub Issue 兜底送达 ×{s['by_outcome']['alert_delivered_github_issue']}"
            f"{_note_i}（外部通知渠道失效，但运维告警已持久化到仓库 Issue）")
    # R617：provider 默认模型名探针（R263 僵尸名检查）的结论消费面。
    # 放在报警静默丢弃行之后：两者是同一族缺口——「本该被看到的运维信号没有
    # 到达人」。R615 把僵尸名检查自动化了，但只 print 到 Actions 日志，而上一行
    # 刚证明通知渠道是 0 个：探针在跑，答案被丢弃。这里给它一个持久出口。
    # 数据挂在 s["runs"] 下（与 run_summary 同族：都是「本轮跑下来怎么样」的
    # 轮次级结论，而非投递事件）。
    _pp = (s.get("runs") or {}).get("provider_probe")
    if _pp:
        _ppt = str(_pp.get("ts") or "")[:16].replace("T", " ")
        _tot = _pp.get("total")
        _okc = _pp.get("sites_ok")
        _unk = _pp.get("unknown")
        _zz = _pp.get("zombies")
        # _num() 归一化后返回 **float**（不是 int），所以这里按数值有效性判断，
        # 不能用 isinstance(x, int) —— 那样会让分母恒为假、把「核实 3/12」渲染成
        # 「核实 —」，进而让"部分未核实"分支永不触发、退化成"全部通过"。
        # 教训同原则 2：判断字段是否存在时，要用字段实际会被归一化成的那种类型。
        _tot_i = int(_tot) if isinstance(_tot, (int, float)) else None
        _okc_i = int(_okc) if isinstance(_okc, (int, float)) else None
        _unk_i = int(_unk) if isinstance(_unk, (int, float)) else None
        _zom_i = int(_zz) if isinstance(_zz, (int, float)) else None
        # 分母不成立时不显示比例（避免 "None/None"），只报绝对数。
        _cov = (f"{_okc_i}/{_tot_i}" if _okc_i is not None and _tot_i else "—")
        _unk_note = f"，未核实 {_unk_i} 站" if _unk_i else ""
        # R618：僵尸名与未核实必须**分行渲染**，且僵尸名优先。
        # 我在 R617 首版犯的错：用 probe_ok 单判据，把「有站未核实」当成
        # 「整轮结论不可信」→ 渲染成"探针未完成"→ 生产实锤的 aihubmix 僵尸名
        # （coding-glm-5.3-flash-free 已从 417 模型目录消失）被活活吞掉。
        # **已确证的事实不该被"另一批未知"稀释**——这与 R614「瞬时/持续分级」
        # 同一方向：僵尸名是确定结论，未核实是覆盖缺口，两者的处置动作完全不同
        # （换名 vs 补 key）。
        if _zom_i:
            _zn = _pp.get("zombie_sites") or ""
            lines.append(
                f"  💀 provider 默认名僵尸名 {_zom_i} 站（{_zn}，"
                f"最近 {_ppt or '?'}）——改 *_MODEL env 指向该站现存活名，"
                f"或撤掉该 preset；不换则该通道每次调用都404 空转")
        # R637：未登记 AUTH_MODE 的站——它们的「核实通过」**依赖 /models 恰好
        # 公开**，而这个前提不在任何字段里。
        # `_num` 归一化返 float（MEMORY 附注），直接 f-string 会打 "5.0 站"
        #
        # ── R695：把这一行拆成「配置缺口」与「用户还没配」两类 ──
        # 生产实锤：原字段 `no_auth_count=5` 已**恒定 3 天 242 次不变**。
        # **恒定不变的告警等于噪声**——没人动、没人查，因为看不出该做什么。
        # 而这 5 站里只有 **openrouter 有 secret 且主流程真实在用**，
        # 其余 4 站连 key 都没有 ⇒ 混报会稀释排障方向（R620"排序键恒等"同型）。
        # 处置动作完全相反：auth_gap 是**代码该补条目**，nokey 是**用户该配 key**。
        _gap_n = int(_pp.get("auth_gap_count") or 0)
        if _gap_n:
            _gap = _pp.get("auth_gap_sites") or ""
            _probe = _pp.get("auth_probe_results") or ""
            _for_openrouter = "openrouter" in _gap.split(",")
            _why = ""
            # 认证方式实测结论（探针回报事实，**不猜**）——R619：方式不能猜。
            # ★ R919：**不能让人"照抄结论串"**——结论串（`bearer_ok`/`both_ok_public`）
            #   不是 AUTH_MODE 的合法取值；照抄会把"key 坏了"或"无法判定"写成配置。
            #   由 `auth_gap_hint()` 翻译成"该填什么/别填"。
            for _item in _probe.split(","):
                _site, _, _verdict = _item.partition("=")
                if _site.strip() == "openrouter" and _verdict:
                    _why = "；" + auth_gap_hint(_verdict)
                    break
            if not _why:
                _why = "；本轮未取到实测结论（需 CI 注入对应 secret）"
            lines.append(
                f"  ⚠️ {_gap_n} 站**有 key 却没登记认证方式**（{_gap}）"
                f"——「存活」依赖 /models 恰好公开，若哪天改为需认证会集体转未核实"
                f"而原因不落在任何字段{_why}"
                + ("。★ 这条通道在主流程真实在用，配置缺口属**代码问题**"
                   if _for_openrouter else ""))
        _nokey_n = int(_pp.get("nokey_count") or 0)
        if _nokey_n:
            _nk = _pp.get("nokey_sites") or ""
            lines.append(
                f"  ℹ️ {_nokey_n} 站未配 key（{_nk}）——从未上场，"
                f"登记认证方式对它们**无意义**（拿不到凭据），要启用需先配 secret")
        #旧字段仅在拆分缺失时兜底（历史数据没有新字段；新数据以拆分口径为准）
        if not _gap_n and not _nokey_n:
            _noauth_n = int(_pp.get("no_auth_count") or 0)
            if _noauth_n:
                _na = _pp.get("no_auth_sites") or ""
                lines.append(
                    f"  ℹ️ {_noauth_n} 站未登记认证方式（{_na}）——它们的目录核实"
                    f"走**无认证直查**，「存活」依赖 /models 恰好公开；"
                    f"若哪天改为需认证，会集体转为未核实而**原因不出现在任何字段**")
        if not _pp.get("ok") and not _zom_i:
            # 探针自己没跑成**且**没抓到任何僵尸名 → 活警：此时面板上关于
            # provider健康的一切结论都不可信。probe_error 本身已带未核实站数，
            # 不再叠加 _unk_note（同一事实说两遍）。
            _why = _pp.get("error") or "原因未记录"
            lines.append(
                f"  🩺 provider 默认名探针未完成（{_why}，"
                f"最近 {_ppt or '?'}）——本轮僵尸名结论不可信，"
                f"检查 scripts/probe_provider_models.py")
        elif _unk_i:
            # 部分未核实：默认名"没被报死"≠"还活着"。R263 的三次事故里有两次
            # 就发生在未核实的站上，所以这行必须显式给出未核实站名，
            # 否则读者会把「没告警」当成「都活着」。
            _names = _pp.get("unknown_sites") or ""
            lines.append(
                f"  ⚠️ provider 默认名仅部分核实：存活 {_cov}{_unk_note}"
                f"（{_names}，最近 {_ppt or '?'}）"
                f"——未核实≠存活，这些站的默认名可能已是僵尸名（R263）")
        elif not _zom_i:
            lines.append(
                f"  🩺 provider 默认名全部核实通过 {_cov}"
                f"（最近 {_ppt or '?'}）")
    elif rows is not None:
        # 有遥测但一条 provider_probe 都没有：探针从未成功落盘过。这与
        # 「核实通过」必须区分——沉默不是通过（R612：没人看=等于没有）。
        lines.append(
            "  ℹ️ provider 默认名探针: 本窗口无结论行（探针未接入或未落盘）"
            "——僵尸名检查处于失明状态")
    if rows is not None:
        f = funnel(rows)
        if f["attempted"]:
            rescued = f.get("failover_rescued") or 0
            lines.append(f"- 发布成功率: {f['delivered']}/{f['attempted']} 篇"
                         f"（{f['rate'] * 100:.1f}%，故事口径=同题多行去重，"
                         f"failover 救回 {rescued} 篇）")
    runs = s.get("runs") or {}
    if runs.get("n"):
        parts = [f"配额饱和 {runs['quota_blocked']} 轮", f"零候选 {runs['zero_candidates']} 轮"]
        if runs.get("active_hours_blocked"):
            parts.append(f"时段外 {runs['active_hours_blocked']} 轮")
        lines.append(f"- 运行摘要（{runs['n']} 轮）: {' / '.join(parts)}"
                     f"，累计候选 {runs['candidates']} → 发布 {runs['published']}"
                     + (f"（未处理 {runs['unprocessed']}）" if runs.get("unprocessed") else ""))
        # R662：低窗子配额阻断**必须单列**——它和"配额饱和"都是"没发帖"，
        # 混在一个数字里就无法回答"额度到底被谁吃了"，
        # 而两者处置完全相反（调 LOW_HOUR_CAP vs 调 MAX_DAILY_POSTS）。
        _lhb = runs.get("low_hour_blocked", 0)
        # ★ R884：中文窗（R883 实验）——阻断轮单列，且"已启用但零阻断"也要可见
        _zwb = runs.get("zh_window_blocked", 0)
        _zwc = runs.get("zh_window_cap")
        if _zwb or (_zwc is not None and _zwc):
            lines.append(
                f"  ⏸️ **中文窗让额 {_zwb}/{runs['n']} 轮**"
                + (f"（上限 {_zwc}，末次窗外 zh={runs.get('zh_window_sent_last')}）"
                   if _zwc else "（**未启用**）")
                + "：窗外轮次主动静默，把额度留给 UTC 00–02（北京 08–10）")
            lines.append(
                "     ↳ 判读：这是 R883 **预注册实验**的处置臂；判定与回滚见 "
                "`scripts/zh_window_prereg.py`（**别用饱和/产量口径替代它**）")
        if _lhb:
            _lc2 = runs.get("low_hour_cap")
            _lsl = runs.get("low_hour_sent_last")
            _bjh = runs.get("low_hour_bj_hours") or {}
            _top_bj = _bjh.most_common(3)
            lines.append(
                f"  ⏸️ **低浏览窗子配额阻断 {_lhb}/{runs['n']} 轮**"
                + (f"（上限 {_lc2}，末次低窗已发 {_lsl}）" if _lc2 is not None else "")
                + "：这些轮次**总配额未满**却主动静默，"
                "把额度让给高浏览窗（北京 08-10 = UTC 00-02，R973 实测窗口）")
            if _top_bj:
                lines.append(
                    f"     ↳ 阻断发生的北京小时: "
                    + "、".join(f"{h}时×{c}" for h, c in _top_bj)
                    + "　—— 用于核对「让渡是否发生在该让的时段」")
            lines.append(
                f"     ↳ 判读：`LOW_HOUR_CAP` 当前"
                + (f" = {_lc2}" if _lc2 is not None else "= **未启用**")
                + "。设为 0 则本机制关闭；"
                "⚠️ 容量按**实际窗口**算：高窗 = 京 08-10 = **2h × 3 轮/h ≈ 6 轮/天**，"
                "每轮 1~2 篇 ⇒ 上限 ≈6~12 篇；`LOW_HOUR_CAP=N` 把低窗压到 N 篇/天，"
                "总量降幅 = 低窗现产量 − N（低窗现产量看上方「分时」）。"
                "（旧回放的「高窗 3.9×、总量 −7%」是 **12 篇/天 + 6h 窗时代** 的结论，**现在不适用**。）")
        elif runs.get("low_hour_cap") is not None:
            _cap0 = runs["low_hour_cap"]
            if not _cap0:
                # ⚠️ **0 = 未启用**，与"启用了但没触发阻断"是两件事（R612）。
                # 混在一起会让"机制没效果"与"没启用"看起来一样。
                lines.append(
                    f"  ℹ️ 低窗子配额：**未启用**（`LOW_HOUR_CAP = 0`，默认值）"
                    f"⇒ R662 机制处于关闭态，高浏览窗占比见上面「时段偏置」行。"
                    f"⚠️ **开之前先算容量**：高窗 = 京 08-10 = **2h × 3 轮/h ≈ 6 轮/天**，"
                    f"每轮 1~2 篇 ⇒ 上限 ≈6~12 篇；`LOW_HOUR_CAP=N` 把低窗压到 N 篇/天，"
                    f"总量降幅 = 低窗现产量 − N ⇒ **是产量换浏览的取舍，不是免费杠杆**。"
                    f"（旧回放「高窗 3.9×、总量 −7%」属 **12 篇/天 + 6h 窗时代**，**现在不适用**。）")
            else:
                lines.append(
                    f"  ℹ️ 低窗子配额上限 = {_cap0}，但本窗口**零阻断**"
                    f"（若上限偏高或高窗轮次没跑到，都会是零"
                    f"——**不可据此判机制无效**）")
        # R666：观测扫描（`OBSERVE_ON_SATURATED`）——它的产出**必须可见**，
        # 否则又是"探针在跑、答案被丢弃"（R617）。
        # ★ 关键价值：`observe_gap_median` 是**全候选池**的真实分差，
        #   可把 R665 的"下界估计"升级为**真值**。
        _obsr = runs.get("observe_runs") or 0
        if _obsr:
            _og = sorted(runs.get("observe_gaps") or [])
            _oe = sorted(runs.get("observe_elapsed") or [])
            lines.append(
                f"  🔬 **观测扫描** {_obsr} 轮（饱和轮也构建候选，**不发布**）: "
                f"候选中位 {runs.get('observe_candidates')}"
                + (f"，分差中位 **{_og[len(_og)//2]:g}**（**全候选池真值**）"
                   if _og else "")
                + (f"，耗时中位 {_oe[len(_oe)//2]:.0f}s" if _oe else ""))
            _otg = runs.get("observe_tag_hits") or {}
            if _otg:
                lines.append(
                    "     ↳ 全候选池里的加权标记: "
                    + " · ".join(f"{k} {v}" for k, v in
                                sorted(_otg.items(), key=lambda x: -x[1])))
            if _og:
                lines.append(
                    f"     ↳ ★ 这个分差是**全候选池**的，**不再是 R665 的"
                    f"「下界估计」** ⇒ 用它重算「加权能跨几个名次」得**真值**")
        elif runs.get("n"):
            lines.append(
                f"  ℹ️ 观测扫描**未启用**（`OBSERVE_ON_SATURATED = 0`）⇒"
                f"配额饱和轮**不构建候选** ⇒ **回执侧字段零样本**"
                f"（本窗口饱和 {100.0 * runs.get('quota_blocked', 0) / runs['n']:.0f}%），"
                f"R665 的分差只能用已发布回执"
                f"（**下界估计**）")
        # R653：**真实漏斗**。上一行把"配额饱和 1777 轮"与"候选 12833"并列，
        # 看起来像"排了 12833 条只发出 286 条（效率 2.2%）"——**这是误读**：
        # 那 1777 轮在配额检查处**提前 return**，候选/发布/未处理全是 0，
        # **从未进入选稿与排序**。真正选稿的只有 301 轮。
        # ⇒ 判定"排序效率低"是错的：那 2.2% 的分母里绝大部分根本没被排过。
        if runs.get("selection_runs") is not None and runs.get("n"):
            _sr = runs["selection_runs"]
            _ee = runs.get("quota_earlyexit_runs", 0)
            # ⚠️ 两个比例必须**各自独立算**：用 `1 - 选稿占比` 会在四舍五入
            # 下产生负数（实测选稿 14.5% → 1-14 = -13%）。
            # 且"选稿轮占比"与"提前退出轮占比"是两个不同分母，混算必错。
            _share = _sr / runs["n"] * 100
            _ee_share = _ee / runs["n"] * 100
            if _ee:
                lines.append(
                    f"  🔍 真实漏斗: 进入选稿 **{_sr}/{runs['n']}** 轮"
                    f"（{_share:.0f}%），配额已满直接退出 **{_ee}** 轮"
                    f"（{_ee_share:.0f}%，这些轮次**不产生候选**，"
                    f"上面的累计候选只来自选稿轮）")
            if _sr:
                _sc = runs.get("sel_candidates", 0)
                _sp = runs.get("sel_published", 0)
                _rate = 100 * _sp / _sc if _sc else 0
                lines.append(
                    f"     ↳ 选稿轮内漏斗: 候选 {_sc} → 发布 {_sp}"
                    f"（处理率 {_rate:.1f}%）"
                    + (f"，未处理 {runs.get('sel_unprocessed', 0)}"
                       if runs.get("sel_unprocessed") else ""))
                # ⚠️ **低处理率本身不是缺陷**：单日配额有上限（当前 60），而选稿轮
                # 会把当天所有候选都拉进排序。实测 2.2% 是**配额/候选比**的
                # 必然结果，不是"排序没把好稿排前面"——后者需要另一个判据
                # （见 `通道质量产出` 与浏览量归因），**别用这个数字下结论**。
                if 0 < _rate < 5:
                    lines.append(
                        f"     ↳ 处理率低**大概率是配额所致**（{_sp} 篇 ÷ "
                        f"{_sc} 候选 = **单日配额上限**的自然结果），"
                        f"**不是排序效率问题**——要判排序质量请看浏览量归因维度")
        # R656：★ 关键分界——**"发不出"有两种完全不同的原因**，
        # 必须用"选稿供给 vs 实际发出"按时段拆开才能区分：
        #   (a) 候选不足（该时段没稿可排）⇒ 该加源/ 加频次
        #   (b) 配额被占（候选充足但发不出）⇒ 该动配额结构
        # 实测生产：高浏览窗内**62 轮进入选稿、2673 个候选（充足）**，
        # 却只发出 **51 篇** ⇒ 属 (b)。
        # ⇒ **候选不是瓶颈**；R650 时段偏置的方向是对的，
        #   只是被"夜间发帖占住了次日的槽"限制（R655 自锁）。
        # ⚠️ 这一行是对 R654/R655"排序无施力点"的重要**修正**：
        #   不是"没有杠杆"，而是"**杠杆被配额位置挡住**"——
        #   这两者的处置完全不同（前者无解，后者可动配额）。
        _bh = runs.get("by_hour_sel")
        if _bh and (_bh["pref_cand"] or _bh["oth_cand"]):
            _pc, _pp, _pr = _bh["pref_cand"], _bh["pref_pub"], _bh["pref_runs"]
            _oc, _op, _or_ = _bh["oth_cand"], _bh["oth_pub"], _bh["oth_runs"]
            _pt = f"  📐 时段内供给/产出: 高浏览窗 候选 {_pc} → 发布 {_pp}"
            _pt += (f"（{_pr} 轮）" if _pr else "（无轮次）")
            if _oc:
                _pt += f" · 其他时段 候选 {_oc} → 发布 {_op}（{_or_} 轮）"
            lines.append(_pt)
            if _pc and _pp and _pc / _pp >= 5:
                # 阈值 5×：生产实测 2673/51 ≈ 52×。**不设成 100×**——
                # 那会让这条线在真实数据上永不触发（我第一版就设了 100×，
                # 结果护栏存在却从不响，等于没有）。
                # 判据的语义是"候选量远大于产出量 ⇒ 不可能是候选不足"。
                lines.append(
                    f"     ↳ **高浏览窗候选充足却发不出**（候选 {_pc} ≈ "
                    f"{_pc/_pp:.0f}× 发布量）⇒ 属**配额被占**而非候选不足。"
                    f"杠杆（时段偏置）方向正确但被配额位置挡住；"
                    f"**真处置是动配额结构**（减量 / 自然日窗口 / 提高额度）")
        # R10：降级可见——否则"标的表只剩兜底池"会伪装成"这些新闻没有标的"
        if runs.get("symbols_degraded"):
            lines.append(f"  ⚠️ 有效标的表最近一次降级: {runs['symbols_degraded']}"
                         f"（该轮新币新闻可能被误判为 no_token）")
        # R650：时段偏置生效情况。**判读纪律**：`hour_in_window_yes/runs`
        # 是"多少轮落在高浏览窗"，偏置**只能改排序、改不了 cron**——
        # 若该比例长期停在 18% 附近，说明配额被别的东西（心跳/候选）卡住，
        # 排序偏置无能为力，该去查调度与候选供给，不是继续调幅度。
        if runs.get("hour_pref_runs"):
            _hpr = runs["hour_pref_runs"]
            _hps = runs["hour_pref_shifted"]
            _hiw = runs.get("hour_in_window_yes", 0)
            _hiwr = runs.get("hour_in_window_runs", 0) or 1
            _hpct = _hiw / _hiwr * 100
            lines.append(
                f"  🕐 时段偏置（R650）: {_hpr} 轮有遥测 · 搬动 {_hps} 候选 · "
                f"落在高浏览窗 {_hiw}/{_hiwr}（{_hpct:.0f}%）"
                f"（北京08-10=UTC00-02，R973 实测窗口；vpd 中位：08 时 13.3 vs 09 时 1.9 vs 11 时 0.4；p=0.0097 系旧 6h 窗口径）")
            # ★ R918：上限必须按**当前配额**现算。旧文案写死「12 篇/天最多约 3 篇」，
            #   在 60 篇配额下窗内理论上限 ≈15 篇 ⇒ 会让人以为"窗口已到顶、别再加量"。
            #   「+6%」保留但显式标注是 R650 时代口径（12 篇/天、18% 占比），换配额后须重算。
            _hmx = ((s.get("quota_window_occupancy") or {}).get("max")) or 12
            lines.append(
                f"     ↳ **天花板提示**：目标窗仅 2h/24h（京 08-10），{_hmx} 篇/天最多约 "
                f"{_hmx * 2 / 24:.0f} 篇落窗内；即便配额全投进去，总日均浏览贡献"
                f"也只个位数百分比（**+6% 是 R650 当时 12 篇/天 + 6h 窗的口径，已不适用**）。"
                f"**别把它当成 2 倍收益的开关**——它是不错的边际改善，不是主杠杆")
            if _hpct < 30:
                lines.append(
                    f"     ↳ 当前 {_hpct:.0f}%：排序偏置改不了 cron，"
                    f"若长期偏低该查调度/候选供给，而非调大幅度")
        if runs.get("market_missing"):
            lines.append(f"  ⚠️ 盘面行情最近一次缺失标的: {runs['market_missing']}")
        # R113：配额释放估算直读——运营者不再需要查原始遥测
        if runs.get("next_slot_frees"):
            frees_min = runs.get("next_slot_frees_min")
            frees_str = f"（约 {frees_min} 分钟后）" if frees_min == frees_min else ""
            lines.append(f"  ⏳ 下一配额槽: {runs['next_slot_frees'][:16]} UTC{frees_str}")
        if runs.get("last_trending"):
            lines.append(f"  最近热搜 [{runs['last_trending']}]")
        if runs.get("trend_freq"):
            freq_str = " / ".join(f"{k}×{v}" for k, v in
                                  list(runs["trend_freq"].items())[:5])
            lines.append(f"  热搜持续度 {freq_str}")
        # R190：全网热点钩子供给——与币种热搜互补，看跨域注意力是否在喂稿
        if runs.get("last_hot_topics"):
            hits = runs.get("hot_topic_hits") or 0
            hooks = " | ".join(t[:28] for t in runs["last_hot_topics"].split(" | ")[:3])
            lines.append(f"  🌐 热点钩子（{hits} 轮有供给）: {hooks}")
        # R193：四路信号加权命中——供给≠命中
        bh = runs.get("boost_hits") or {}
        if any(bh.values()):
            # R611：分母按信号各自的数据轮数给，不用 boost_runs（四路上线时间不同，
            # 混用分母会让刚上线的信号显示成"几乎不命中"——R611 实测：浏览加权
            # +2-4 全部来自唯一 1 轮有该字段的 run_summary，与 208 轮无关）。
            _rs = runs.get("boost_runs_by_signal") or {}
            _ehr = _rs.get("eng", 0)
            _eng = (f" / 浏览加权 +{bh.get('eng_up', 0)} -{bh.get('eng_down', 0)}"
                    f"（{_ehr} 轮有数据）" if _ehr else
                    f" / 浏览加权 +{bh.get('eng_up', 0)} -{bh.get('eng_down', 0)}"
                    f"（⚠️ 0 轮有数据，上线后尚无观测）")
            lines.append(
                f"  📈 加权命中（活动/热搜/热点 {runs.get('boost_runs', 0)} 轮）: "
                f"活动 {bh.get('campaign', 0)} / 热搜 {bh.get('trend', 0)} / 热点 {bh.get('hot', 0)}{_eng}")
            # R664：★ **"命中"不等于"生效"**——上面的数字只是"加权打了多少个候选"，
            # 答不出「被加分的候选**最后有没有被选中**」。
            # `boosted_by`（回执字段）才答这个问题⇒ 两个面必须并列。
            # 判据（R611）：**分子分母各自独立**——
            #   分子 = 被选中且带该标记的篇数；分母 = 带该标记的回执总数。
            # ⚠️ 当前两者都来自**已发布回执**，所以"选中率"恒为 100%——
            #   **这不是缺陷，是口径**：`boosted_by` 只在**发布时**落盘，
            #   未被选中的候选**根本没有回执**⇒ **本行只能回答
            #   "被选中的稿里有多少带该标记"，不能回答"加权命中率"**。
            #   要答后者需要"全部候选的标记分布"（另一张表，未做）。
            # ⇒ 因此本行**只报构成比，不报"命中率"**，避免读成后者。
            _bb = s.get("boosted_by_tags") or {}
            _bb_n = s.get("boosted_by_total") or 0
            if _bb_n:
                _parts = " · ".join(
                    f"{k} {v}" for k, v in sorted(_bb.items(), key=lambda x: -x[1]))
                lines.append(
                    f"     ↳ **已发出**的 { _bb_n } 篇里，带加权标记的构成: {_parts}")
                lines.append(
                    f"       （⚠️ 这是**构成比不是命中率**——`boosted_by` 只在"
                    f"**发布时**落盘，**未被选中的候选没有回执**⇒ "
                    f"本行答的是「被选中的稿里哪些带标记」，"
                    f"**答不出「加权打中的候选有多少最终被选中」**）")
            else:
                lines.append(
                    f"     ↳ ℹ️ `boosted_by` **零观测**（R664 刚上线，老回执无此字段）"
                    f"⇒ **加权是否真影响选中，当前无法判定**"
                    f"——别把上面的「命中数」当生效证明（R660 同型风险）")
        # R665：加权**量级**够不够跨名次。
        # ★ 挂在**回执域**（不依赖 `runs`）——它的数据源是已发布回执，
        #   若挂在上面的 `if runs.get("boost_runs")` 内，纯发文场景
        #   **整段不渲染**（我首版就这么挂在 `if _ffp:` 内，被测试抓到）
        #   ⇒ **判读面板不能被不相干条件门控**（R643 同款）。
        _bmn = s.get("boost_mag_n") or 0
        if _bmn:
            _nz = s.get("boost_mag_nonzero") or 0
            _vv = [abs(v) for v in (s.get("boost_mag_values") or [])
                   if abs(v) > 1e-9]
            _ng = s.get("boost_mag_neg") or 0
            _med_b = sorted(_vv)[len(_vv) // 2] if _vv else 0
            lines.append(
                f"  📐 加权**量级**（R617 后新稿 {_bmn} 篇）: "
                f"命中加权 {_nz} 篇（{_nz/_bmn*100:.0f}%），"
                f"实际加分数中位 **{_med_b:g}**"
                + (f"，其中 **{_ng} 篇被减分**（浏览加权降权，方向相反，R611）"
                   if _ng else ""))
            _gg = _natural_score_gaps(rows)
            if _gg:
                _med_g = _gg[len(_gg) // 2]
                _rat = (_med_b / _med_g) if _med_g else 0
                if _med_b >= _med_g:
                    lines.append(
                        f"     ↳ 同批候选相邻分差中位 **{_med_g:g}** ⇒ "
                        f"加权能跨过约 **{_rat:.1f} 个名次**"
                        f"　⇒ **量级足够**（与 R650 的 -2 分均匀平移完全不同）")
                else:
                    lines.append(
                        f"     ↳ ⚠️ 同批候选相邻分差中位 **{_med_g:g}** > "
                        f"加权幅度 **{_med_b:g}** ⇒ **跨不过一个名次**"
                        f"⇒ 即便 R661 的结构判据通过，**实际也改不了排序**"
                        f"（R660 同型：结构有效≠有效果）")
                lines.append(
                    f"     ↳ ⚠️ **下界估计**：分差取自**已发布回执**的分"
                    f"（不是当轮全部候选，那没落盘）⇒ "
                    f"真实候选池更密 ⇒ 实际能跨的名次**可能更少**")
        elif s.get("boost_mag_values") is not None and s.get("total"):
            lines.append(
                f"  ℹ️ 加权**量级**：**无法判定**——"
                f"`base_impact_score` 零覆盖（R617 才加的字段，老回执没有）"
                f"⇒ 这**不是缺口**而是**分母不存在**，"
                f"**不可与「字段未落盘」混为一谈**（R612）")
        if runs.get("last_campaign_off_pool"):
            lines.append(f"  🪙 活动币 off-pool: {runs['last_campaign_off_pool']}")
        # R196：饱和轮情报陈旧度——配额期实际在用多旧的情报
        if runs.get("avg_quota_intel_age_h") is not None:
            deg = runs.get("quota_intel_degraded") or 0
            flag = " ⚠️" if deg else ""
            lines.append(
                f"  🧊 饱和轮情报{flag}: 均值 {runs['avg_quota_intel_age_h']}h / "
                f"最长 {runs.get('max_quota_intel_age_h', 0)}h，降级 {deg} 轮")
        # R126：单轮耗时——逼近 20 分钟回调节奏时即为堆积预警
        if runs.get("avg_elapsed_sec") is not None:
            warn = " ⚠️逼近回调节奏" if runs.get("max_elapsed_sec", 0) > 1100 else ""
            lines.append(f"  ⏱️ 单轮耗时: 平均 {runs['avg_elapsed_sec']}s / "
                         f"最长 {runs['max_elapsed_sec']}s（回调节奏 1200s）{warn}")
        # R177：分段拆解——拟人 pacing 是总耗时大头，别误读成 LLM 变慢
        # R280：抓取/配图/发布同样是"总账差额归因"项，六段任一在场即出整行
        _seg_keys = ("avg_sleep_sec", "avg_llm_sec", "avg_intel_sec", "avg_fetch_sec",
                     "avg_image_sec", "avg_publish_sec")
        if any(runs.get(k) is not None for k in _seg_keys):
            parts = []
            n_total = runs.get("n_elapsed") or 0

            def _seg(label, val, n, extra=""):
                """分段均值 + 样本量。样本数少于总轮数时标注，避免与"单轮耗时"误比。"""
                if val is None:
                    return None
                tag = f"(样本 {n} 轮)" if n and n_total and n < n_total else ""
                return f"{label} {val}s{extra}{tag}"

            parts = [p for p in (
                _seg("抓取", runs.get("avg_fetch_sec"), runs.get("n_fetch_sec"),
                     f"(最长 {runs.get('max_fetch_sec', 0)}s)"),
                _seg("情报", runs.get("avg_intel_sec"), runs.get("n_intel_sec")),
                _seg("LLM", runs.get("avg_llm_sec"), runs.get("n_llm_sec")),
                _seg("配图", runs.get("avg_image_sec"), runs.get("n_image_sec"),
                     f"(最长 {runs.get('max_image_sec', 0)}s)"),
                _seg("发布", runs.get("avg_publish_sec"), runs.get("n_publish_sec"),
                     f"(最长 {runs.get('max_publish_sec', 0)}s)"),
                _seg("拟人间隔", runs.get("avg_sleep_sec"), runs.get("n_sleep_sec"),
                     f"(最长 {runs.get('max_sleep_sec', 0)}s)"),
            ) if p]
            # R184：追赶等待——不列则 run_elapsed 的差额无法归因（R177 漏项）
            if runs.get("avg_quota_wait_sec") is not None:
                parts.append(f"配额追赶等待 {runs['avg_quota_wait_sec']}s")
            lines.append(f"  耗时构成（均值）: {' · '.join(parts)}")
        # ★ R904：无标的候选的**样本**——只有计数时判不了"内容如此"还是"解析漏了"
        if runs.get("no_token_top_title"):
            lines.append("  🕳️ 无标的样本「%s」（%s，%s）"
                         % (str(runs["no_token_top_title"])[:48],
                            runs.get("no_token_top_kind") or "?",
                            runs.get("no_token_top_source") or "?"))
        if runs.get("skips"):
            lines.append(f"  跳过分布 {runs['skips']}")
        # R215：放行是限流决策的另一半——只看拦截会把"限流正常"误读成"疯狂拦截"
        # 阈值数字不在此硬编码（脚本独立运行不 import 主模块，双份事实源会漂移），
        # 阈值经 main.py --healthcheck 的「运行策略」行可见
        if runs.get("token_limit_bypass"):
            lines.append(f"  ⭕ 限流高影响放行 {runs['token_limit_bypass']} 次（热度达标绕过单币上限）")
        # ★ R971：闸门侧计数上报表——此前只落 metrics、巡检面看不见（R276 同族）
        if runs.get("token_limit_empty_floor"):
            lines.append(f"  🧯 空轮保底放行 {runs['token_limit_empty_floor']} 次（本轮零产出、触顶但热度达标）")
        if runs.get("token_limit_floor_denied"):
            lines.append(f"  🧯 空轮保底节奏窗口拒绝 {runs['token_limit_floor_denied']} 次"
                         f"（同币窗口内已保底达上限）")
        if runs.get("token_limit_bypass_denied"):
            lines.append(f"  🧯 高影响放行节奏窗口拒绝 {runs['token_limit_bypass_denied']} 次"
                         f"（同币窗口内已放行达上限）")
        # R216：门槛校准行——拦截顶分贴门槛 = 真事件被吞需复评；稳居 20~26
        # 常规档 = 门槛健康。门槛数值不在此硬编码（R106：双份事实源会漂移），
        # 经 main.py --healthcheck 的「运行策略」行可见。
        calib = []
        # ★ R879：顶分必须带**故事**——只有分数时这条雷达读不出可执行结论
        #   （生产实读「拦截顶分 29 / 放行门槛 30」，但不知道被拦的是什么事）。
        #   历史行没有标题字段 ⇒ 退回旧文案（不假装有数据）。
        def _with_story(label, score, title):
            if not title:
                return f"{label} {score}"
            _t = str(title)
            if len(_t) > 28:
                _t = _t[:28] + "…"
            return f"{label} {score}「{_t}」"

        if runs.get("token_limit_capped_top") is not None:
            calib.append(_with_story("拦截顶分", runs["token_limit_capped_top"],
                                     runs.get("token_limit_capped_top_title")))
        if runs.get("token_limit_bypass_top") is not None:
            calib.append(_with_story("放行顶分", runs["token_limit_bypass_top"],
                                     runs.get("token_limit_bypass_top_title")))
        if calib:
            lines.append(f"  🎚️ 限流门槛校准: {' / '.join(calib)}（顶分贴门槛即复评）")
        # R220：每源入选率——0% 源是"扫描了却从未进入候选池"的死重候选，
        # 换源/撤源决策首次有可回查数据面（此前只进易失 Step Summary）。
        # R621：入选率带丢弃归因。此前只有 入选/扫描 两个数，把三种根因压成
        # 一个比率——离线复现证明「好源被跨源去重吃掉」与「坏源发旧闻」都能
        # 渲染成同一个低入选率，换源决策因此无依据。现在每个入选率数字后面
        # 附主导丢弃原因，且 ⚠️ 只在**源自身问题**（旧闻/重复推送）时点亮：
        # 被跨源去重吃掉不是源的过错（R621 判据：告警必须指向可处置的根因）。
        if runs.get("feed_yield"):
            parts = []
            # R621：判据是「窗口内有没有行携带 discarded_* 字段」（累加期置位
            # feed_yield_attr），而**不是**「有没有非零丢弃值」——一个真的一条
            # 都没被丢的源（25/25）也必须免于"归因暂无数据"的误报，那会把健康源
            # 说成不可信。
            _has_attr = bool(runs.get("feed_yield_attr"))
            for _fname, _v in sorted(runs["feed_yield"].items(),
                                     key=lambda x: (-x[1][1], -x[1][0])):
                _ents, _kept = _v[0], _v[1]
                # 归因取最大项；并列时不猜（留空），避免把"原因不明"渲染成有因
                _ds, _dc, _dd = (_v + [0, 0, 0])[2:5]
                _dom, _domn = max(((_ds, "旧闻"), (_dc, "重复推送"), (_dd, "跨源同题")),
                                  key=lambda t: t[0])
                # 并列时不猜（渲染成"原因不明"），避免把不确定的归因说成有因
                _tied = sum(1 for x in (_ds, _dc, _dd) if x == _dom) > 1
                _why = ""
                if _dom > 0:
                    _why = f"，主因{'并列' if _tied else _domn} {_dom}"
                # ⚠️ 的判据从「kept==0」收紧为「kept==0 且主因是源自身问题」。
                # R621：被跨源去重吃光是**别的源更优**的正常结果（离线复现里
                # 那个 0% 入选的源是好源），标⚠️ 会把运营引去撤掉健康源。
                flag = " ⚠️" if (_ents >= 20 and _kept == 0
                                  and (_dom > 0 and not _tied and _domn != "跨源同题")) else ""
                parts.append(f"{_fname} {_kept}/{_ents}{_why}{flag}")
            lines.append(f"  📡 源入选率(入选/扫描): {' · '.join(parts)}")
            # ★★ R792：键规约切换过渡提示。R791 把 per_feed_yield 的键从「源名
            #   首词」改成「去括号段」，窗口内两种规约会并存约 1 天（5000 行轮转）：
            #   历史行聚成 "The"/"Bitcoin"，新行是 "The Block"/"The Defiant" ⇒
            #   同一批源显示成两行，短名行的转化率/入选率会被误读成另一个源。
            #   检测=某键是另一键的「首词+空格」前缀（故 CryptoNews 不会把 Crypto
            #   误判——它不以 "Crypto " 开头）。
            _short_old = sorted(k for k in runs["feed_yield"]
                                if any(k2 != k and k2.startswith(k + " ")
                                       for k2 in runs["feed_yield"]))
            if _short_old:
                lines.append("     ℹ️ 源名键规约切换中（R791）：%s 等短名是旧「首词」规约的"
                             "历史残留，与完整名行是同一批源；窗口滚过约 1 天后只剩完整名，"
                             "短名行的数字勿与完整名行重复解读"
                             % "、".join(_short_old[:4]))
            if not _has_attr:
                # R621：归因全缺= 窗口内全是R621 上线前的历史行。此时**不能**
                # 读成"这些源一条都没被丢"，那会把未知显示成通过（R617纪律：
                # 沉默不是通过）。
                lines.append("     ℹ️ 丢弃归因暂无数据（本窗口遥测均为 R621 之前的历史行，"
                             "入选率低无法区分源劣化与跨源同题，暂勿据此换源）")
        # ★★ R957：**零产出源点名**。此前"设置正确但从不产出"的源在报表里完全隐形：
        #   · 入选率面板只看 `kept` ⇒ 把这类源当健康（DailyHodl kept 25.6%，看着很好）；
        #   · 发布侧 `by_source` 只列**有发布**的源 ⇒ 0 篇的源直接不出现。
        #   12-13 实测：DailyHodl 11 天 11701 条只发出 **1 篇**（11-25，距今 18 天）、
        #   99Bitcoins 上线 54 轮 1080 条 **0 篇**（旧闻 90.3%）——两个都靠人工翻
        #   原始 metrics.jsonl 才发现。判据：窗内 entries ≥ 300 且**发布率 < 0.5‰**（= 1 篇/2000 条）。
        #   ⚠️ 不能用"发布恰好为 0"：DailyHodl 在 5000 行窗口里还留着 18 天前那 1 篇，
        #     就会被判成"不是零产出"而漏报（实测踩到，第一版就是这么写的）。
        #   ⚠️ 只用总量会误伤新源：新加源第一天必然 0 篇，所以门槛是"一天灌 300+ 条
        #     候选还几乎不发"，且只报不做决定（换源/撤源仍要人工看 audit_perf ④）。
        _bs_pub = s.get("by_source") or {}
        _pub_base = {}
        for _k, _n in _bs_pub.items():
            _b = str(_k).split(" (")[0]
            _pub_base[_b] = _pub_base.get(_b, 0) + int(_n or 0)
        _zero = []
        for _fname, _v in (runs.get("feed_yield") or {}).items():
            _ents = int(_v[0]) if _v else 0
            if _ents < ZERO_YIELD_MIN_ENTRIES:
                continue
            _np = _pub_base.get(_fname, 0)
            if _np >= _ents / 2000.0:
                continue
            _zs = (_v + [0, 0, 0])[2]
            _zero.append((_ents, _zs, _np, _fname))
        if _zero:
            _zero.sort(reverse=True)
            _bits = ["%s %d 条→%d 篇（旧闻 %.0f%%）" % (_n, _e, _p, 100.0 * _zs / _e)
                     for _e, _zs, _p, _n in _zero[:5]]
            lines.append("  🕳 零产出/近零产出源（窗内 %d+ 条候选、发布率 <0.5‰）: %s —— "
                         "请评估换源/撤源（判据见 R957，人工复核用 audit_perf ④）"
                         % (ZERO_YIELD_MIN_ENTRIES, "、".join(_bits)))
        # R613：源健康告警的新鲜度。三类都是全史累计，缺时间维度时陈迹与活警
        # 同貌（生产：注入截断最后发生距今 49h、空 feed 67h、硬故障 42h，面板
        # 仍与事发当日完全一样）。这里按"距最后一次发生多久"给新鲜度标签：
        # 24h 内=活警（⚠️，按原口径），超过则降为ℹ️ 陈迹——**不删数据**，
        # 只是不再占用告警视觉预算，让当期真问题浮出来。
        _al = runs.get("source_alarm_last") or {}
        _now = s.get("ts_max")

        def _fresh(key, hours=24):
            """返回 (最后发生 ts, 距今小时数 or None)。

            None = **无法判定新鲜度**（无时间戳/解析失败），调用方须按"活警"
            处理而不是降级。方向性刻意如此：把未知态报成陈迹会藏起一个可能正在
            发生的问题（告警漏判的代价远大于多报一条），与本项目"判负向漏判
            倾斜"的纪律一致。只有拿到**确切的陈旧证据**（距今 ≥24h）才降级。
            """
            _t = _al.get(key)
            if not _t or not _now:
                return (None, None)
            try:
                _a = datetime.fromisoformat(str(_t).replace("Z", "+00:00"))
                _b = datetime.fromisoformat(str(_now).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                return (str(_t), None)
            if _a.tzinfo is None:
                _a = _a.replace(tzinfo=timezone.utc)
            if _b.tzinfo is None:
                _b = _b.replace(tzinfo=timezone.utc)
            _h = (_b - _a).total_seconds() / 3600.0
            return (str(_t), max(0.0, _h))

        def _ago(h):
            if h is None:
                return "时间未知"
            if h < 1:
                return f"{h * 60:.0f} 分钟前"
            if h < 48:
                return f"{h:.0f} 小时前"
            return f"{h / 24:.1f} 天前"

        # R334：注入截断（R273/R274 写侧）——R275 补了 Step Summary，metrics_report
        # 此前仍零消费。安全面：某源夹带 payload 时持久巡检页不得静默。
        if runs.get("injection_hits"):
            _srcs = runs.get("injection_feeds") or {}
            if hasattr(_srcs, "most_common"):
                _pairs = _srcs.most_common(5)
            else:
                _pairs = sorted(_srcs.items(), key=lambda x: -int(x[1] or 0))[:5]
            _detail = "、".join(f"{n} ×{v}" for n, v in _pairs) if _pairs else ""
            _note = f"（{_detail}）" if _detail else ""
            # R613：注入截断是安全面告警，**陈迹也必须留在面板上**（不能因
            # 降级而消失——那会变成"看不到就以为没发生过"），只把措辞从"请评估
            # 停放该源"降为"历史累计"并标注最后发生时间。
            _t, _h = _fresh("injection")
            _stale = _h is not None and _h >= 24
            _icon = "  ℹ️" if _stale else "  🚨"
            _act = ("（历史累计，最后发生 " + _ago(_h) + "，当期未复现）"
                    if _stale else "——请评估停放该源")
            lines.append(f"{_icon} 注入截断: {runs['injection_hits']} 条{_note}{_act}")
        # R335：源健康细化（R276 写侧）——空 feed / 抓取超时按源可见，
        # 与源入选率同属源治理面。零命中零噪音。
        _sh = []
        _sh_stale = False
        if runs.get("feeds_empty_sources"):
            _pairs = sorted(runs["feeds_empty_sources"].items(), key=lambda x: -x[1])[:4]
            _sh.append("空feed " + "、".join(f"{n} ×{v}" for n, v in _pairs))
            _t, _h = _fresh("feeds_empty_sources")
            if _h is not None and _h >= 24:
                _sh_stale = True
                _sh[-1] += f"（末次 {_ago(_h)}）"
        if runs.get("fetch_timeout_sources"):
            _pairs = sorted(runs["fetch_timeout_sources"].items(), key=lambda x: -x[1])[:4]
            _sh.append("超时 " + "、".join(f"{n} ×{v}" for n, v in _pairs))
            _t, _h = _fresh("fetch_timeout_sources")
            if _h is not None and _h >= 24:
                _sh_stale = True
                _sh[-1] += f"（末次 {_ago(_h)}）"
        if _sh:
            _head = "  ℹ️" if _sh_stale else "  ⚠️"
            _tail = "（陈迹，当期未见复现）" if _sh_stale else "——请评估换源/撤源"
            lines.append(f"{_head} 源健康异常: {' / '.join(_sh)}{_tail}")
        # R344：源硬故障/停放频率（feeds_failed/feeds_parked 写侧，报表此前零出口）——
        # 空feed/超时按源名已在上方，硬故障（网络/HTTP≠200/畸形XML）与停放的历史
        # 故障轮只有计数无源名，是仅剩的静默源健康信号。全窗零故障零停放不渲染。
        _fh = []
        _fh_stale = False
        if runs.get("feed_fail_runs"):
            _fh.append(f"硬故障 {runs['feed_fail_runs']} 轮/共 {runs.get('feed_fail_total', 0)} 源次"
                       f"（峰 {runs.get('feed_fail_peak', 0)}）")
            _t, _h = _fresh("feeds_failed")
            if _h is not None and _h >= 24:
                _fh_stale = True
                _fh[-1] += f"（末次 {_ago(_h)}）"
        if runs.get("feed_park_runs"):
            _fh.append(f"停放 {runs['feed_park_runs']} 轮/共 {runs.get('feed_park_total', 0)} 源次"
                       f"（峰 {runs.get('feed_park_peak', 0)}）")
        if _fh:
            _head = "  ℹ️" if _fh_stale else "  🩺"
            _tail = "（陈迹，当期未见复现）" if _fh_stale else ""
            lines.append(f"{_head} 源故障/停放: {' / '.join(_fh)}{_tail}")
            # ★★ R922：**直接点名**。旧文案写「请查源名」却一个名字都不出——
            #   而 `feeds_failed_sources` 就在同一行遥测里。养护人要撤源/换源，
            #   必须看到"谁"；只给总量等于把答案留在原始日志里（R780 同族）。
            for _lbl, _bucket in (("硬故障", "feed_fail_by_source"),
                                  ("停放", "feed_park_by_source")):
                _ctr = runs.get(_bucket) or {}
                if not _ctr:
                    continue
                # ⚠️ 变量名不能叫 `_top`：render_text 里已有一个同名**辅助函数**
                #    （`_top(seq)` 负责格式化 TopN），同名会把它覆盖成 list ⇒
                #    后面「投递 N 篇：分时 …」那行报 'list' object is not callable
                #    （实测踩到，整份报表 rc=1）。局部变量命名也要避开外层函数名。
                _tops = sorted(_ctr.items(), key=lambda kv: -kv[1])[:5]
                _rest = sum(_ctr.values()) - sum(v for _, v in _tops)
                _s = "、".join(f"{_n} ×{_v}" for _n, _v in _tops)
                if _rest > 0:
                    _s += f"、其他合计 ×{_rest}"
                lines.append(f"     ↳ 按源（{_lbl}）：{_s}")
        # R625：健康源数——**三态里唯一没有出口的一态**，与上方故障行同框。
        #
        # 为什么必须与故障同框而不是单独一行：源治理的问题是"**还剩几个能用**"，
        # 只报故障数读者要自己用「源总数 − 故障 − 停放 − 空」去心算，而源总数
        # 又不在面板上（池内 9 源是代码常量）。生产实测 feeds_ok 均 8.94/最大 9，
        # 也就是说**这9 源几乎轮轮全健康**——而这个结论目前完全不可见，
        # 面板只能回答"有没有坏源"。
        #
        # 分母是「抓取轮」而非全部轮：feeds_ok 只在非配额饱和轮出现
        # （生产 270/276 轮，饱和轮 sys.exit 在抓取之前）。混算分母会把
        # 「0.14 个健康源/轮」这种无意义数字渲染出来（R621分母纪律）。
        if runs.get("feed_ok_runs"):
            _ok_runs = runs["feed_ok_runs"]
            _ok_avg = runs.get("feed_ok_total", 0) / _ok_runs
            lines.append(f"  🟢 源健康: {_ok_runs} 个抓取轮平均 {_ok_avg:.1f} 个源正常"
                         f"（最少 {runs.get('feed_ok_min')} / 最多 {runs.get('feed_ok_max')}）"
                         + (f" · 同窗硬故障 {runs.get('feed_fail_runs', 0)} 轮"
                            if runs.get("feed_fail_runs") else " · 同窗零硬故障"))
        # R342：扫描漏斗（R276 写侧，报表此前零出口）——去重/缓存/陈旧趋势，
        # 单轮峰值抓尖刺（near_dup 抬升=去重吞事件 / cached 跳涨=缓存失效 /
        # stale 峰值=源劣化）；全零不渲染（零噪音，沿用源健康惯例）。
        _ff = runs.get("fetch_funnel") or {}
        _ffp = []
        for _fk, _lbl in (("fetched", "抓取"), ("near_dup", "近重"),
                          ("cached", "缓存"), ("stale", "陈旧")):
            _tm = _ff.get(_fk)
            if isinstance(_tm, (list, tuple)) and len(_tm) == 2 and _tm[0] > 0:
                _ffp.append(f"{_lbl} {_tm[0]}(峰{_tm[1]})")
        if _ffp:
            lines.append(f"  🔻 扫描漏斗: {' / '.join(_ffp)}")
    if rows is not None:
        q = quality_scan(rows)
        if q["scanned"]:
            violations = q["fng_anchor"] + q["banned_device"] + q["ai_flavor"]
            status = "全部通过" if not violations else f"{violations} 处命中"
            lines.append(f"- 内容合规巡检（最近 {q['scanned']} 篇回执文本）: {status}"
                         + (f" {q['offenders']}" if q["offenders"] else ""))
            # ★★ R784：**雷达扫描口径诚实化**。R784 起雷达优先扫 final_text
            #   （发布全文）；实测 711 篇发布帖 100% content_chars>200 ⇒ 旧
            #   preview 口径对每一篇都只覆盖开头 ~66%，段2~3 与结尾不可见。
            #   覆盖率 <100% 时是"全文+preview 混合口径"⇒ 跨 R784 部署边界
            #   的近/远对比会混入口径差（近半新帖全文 ⇒ 命中天然更高），
            #   必须把覆盖率打在节标题旁边，否则读者会把口径升级读成复读复发。
            _fcov = q.get("full_cov") or 0
            if 0 < _fcov < q["scanned"]:
                lines.append(f"  ⓘ 全文遥测覆盖 {_fcov}/{q['scanned']} 篇"
                             f"（R784 起落 final_text；未覆盖的旧帖按 200 字 preview"
                             f" 口径扫描 ⇒ 混合口径，跨部署边界的涨跌含口径差）")
            elif _fcov == 0:
                lines.append(f"  ⓘ 全文遥测覆盖 0/{q['scanned']} 篇 ⇒ 本轮全部按 200 字"
                             f" preview 口径扫描（段2~3/结尾不可见，R647 盲区）")
            # R162：FNG 禁令咬合度量——armed 篇中避开 vs 违反（历史帖无状态字段不进分母）
            if q["fng_ban_armed"]:
                flag = " ⚠️" if q["fng_violation"] else ""
                lines.append(f"  🚦 FNG 禁令咬合{flag}: 武装 {q['fng_ban_armed']} 篇中避开 "
                             f"{q['fng_avoided']} / 违反 {q['fng_violation']}")
            # R603：操纵归因叙事占比——R596 压「利好不涨=有人出货」的腔调，逐字「我猜」
            # 已消失但语义框架仍在（靠多样化词汇绕过前缀指纹雷达）。按帖占比跨窗追踪：
            # 持续下行=R596 起效；长期高位（>40%）才是加固 R596 的信号，避免 n 小时过拟合。
            if q["manip_frame"]:
                _mf = q["manip_frame"]
                _pct = 100 * _mf / q["scanned"]
            # R610：判定「修复是否生效」看**近半**（修复后新帖）而非整窗。
            # 整窗在修复刚上线时 mostly 是修复前旧稿，会把已生效的加固报成无效
            # （R604 实录：整窗 50% 假警报，近半 0/10 真水位）。近半明显低于
            # 远半即"已生效、待窗口滚出旧稿"；两半都高才是真的无效，才值得再动手。
            if q["manip_frame"]:
                _mf = q["manip_frame"]
                _pct = 100 * _mf / q["scanned"]
                _r = q.get("manip_frame_recent", 0)
                _o = q.get("manip_frame_older", 0)
                _rn = (q["scanned"] + 1) // 2
                _on = q["scanned"] - _rn
                if _rn >= 3 and _on >= 3:
                    _rpct = 100 * _r / _rn
                    _opct = 100 * _o / _on
                    # 判据以**近/远对比**为主、绝对值为辅。理由：加固刚上线的
                    # 当天近半必然混有加固前旧稿，此时近半绝对值高只说明
                    # "样本还没滚干净"，不说明修复无效。
                    # 只有"近半 ≥ 远半"（没降）才值得再动手；降了就是在生效，
                    # 等窗口滚干净即可。绝不因为近半绝对值高就催"再加固"——
                    # 那会让下一轮去改已经修好的东西（R604 就是这么被误判的）。
                    #
                    # R629 更正：原注释写"发布速率只有 4~6 篇/天，一次加固上线当天
                    # 近半必然混有旧稿"——**该数字是错的**。生产实测自 09-10 起
                    # 稳定 12 篇/天（= MAX_DAILY_POSTS 配额，滚动 24h 最多 13 篇），
                    # 20 篇窗口 **1.7 天**滚干净；即使遥测最早段（09-07~09-11）
                    # 也是 10 篇/天。**不存在"4~6 篇/天"的生产阶段**，所以
                    # "样本还没滚干净"这个借口**比原以为的窄得多**——当近半
                    # 绝对值高时，更可能是真问题，别用"等窗口"把它放过去。
                    # 行尾的「近半跨度」已给出实际时间跨度，供自行判断。
                    if _rpct >= 40 and _rpct >= _opct:
                        _warn = " ⚠️（近半未低于远半，加固可能未生效，待更多新帖确认）"
                    elif _r == 0:
                        _warn = "（近半已清零↓，加固生效，待旧帖滚出窗口）"
                    else:
                        _warn = "（近半 < 远半，加固生效中↓）"
                    _lo, _hi = q.get("recent_span") or (None, None)
                    _span = f" · 近半跨度 {_lo}→{_hi}" if _lo else ""
                    lines.append(f"  🎭 操纵归因叙事: 近半 {_r}/{_rn}（{_rpct:.0f}%）· "
                                 f"远半对照 {_o}/{_on}（{_opct:.0f}%）· "
                                 f"整窗 {_mf}/{q['scanned']}（{_pct:.0f}%）{_warn}{_span}")
                else:
                    _warn = " ⚠️（叙事指纹，样本不足需继续观察）" if _pct >= 40 else ""
                    lines.append(f"  🎭 操纵归因叙事: {_mf}/{q['scanned']} 篇（{_pct:.0f}%）{_warn}")
            # R605：句长 burstiness（节奏方差）——整合自 textpulse 2026 6万+文本研究：
            # AI 文本句长偏均匀（CV 小），人类起伏大（人≈0.449/AI≈0.376）。我们 prompt
            # 的「长短句交错」此前无度量，这里给中位 CV + 偏平尾；研究自陈个体判决不可靠，
            # 故只观测不设门。中位 ≥0.449 说明节奏比人类基线还活。
            _cvs = q.get("burstiness_cvs") or []
            _trunc = q.get("cv_truncated") or 0
            _elig = q.get("cv_eligible") or 0
            if len(_cvs) >= 3:
                _cvs_sorted = sorted(_cvs)
                _med = _cvs_sorted[len(_cvs_sorted) // 2]
                _flat = sum(1 for c in _cvs if c < 0.35)
                _tag = "（节奏健康，优于人类基线0.449）" if _med >= 0.449 else (
                    "（偏平，接近 AI 基线0.376，建议强化长短句交错）" if _med < 0.40 else "")
                lines.append(f"  🎵 句长节奏 CV 中位 {_med:.2f}（{len(_cvs)} 篇；人≈0.45/AI≈0.38）"
                             f" · 偏平 {_flat} 篇{_tag}")
                # ★ R747：样本必须可代表全窗，否则中位数是"可度量子集"的中位数而非
                #   "全站节奏"——把覆盖率与截断数打出来，防止又一次拿片段噪声下结论。
                _cover = 100 * _elig // max(1, q["scanned"])
                lines.append(f"     ↳ 覆盖率 {_elig}/{q['scanned']} 篇（{_cover}%；"
                             f"{_trunc} 篇无 final_text 全文遥测、不可度量）"
                             + (" ⚠️ 覆盖率过低 ⇒ 该中位数只代表短帖子集" if _cover < 40 else ""))
            elif q["scanned"] >= 3:
                lines.append(f"  🎵 句长节奏 CV: **不可度量**（窗口内 {q['scanned']} 篇仅 "
                             f"{len(_cvs)} 篇有 final_text 全文遥测且 ≥3 句；{_trunc} 篇无全文）"
                             "⇒ 勿据 200 字片段 CV 下结论（R747/R784）")
            # ★ R895：正文骨架（结构层）——只报事实，不判好坏
            _sk = text_skeleton(rows)
            if _sk:
                _pk = "／".join("%d 段×%d" % (k, c) for k, c in _sk["para_top"])
                lines.append(
                    f"  🧱 正文骨架：{_pk} 占 {_sk['para_share']:.0%}（{_sk['n']} 篇）"
                    f" ｜ 二选一 CTA {_sk['cta']:.0%} ｜ 推广/活动 {_sk['promo']:.0%}")
                if _sk["para_share"] >= 0.85:
                    lines.append("     ↳ 段数高度集中 ⇒ 读者易辨识为模板；"
                                 "结合点赞率一起看（本行不判好坏）")
            # R607：「利好不涨」描述复读——加密新闻最常见场景被收敛到固定描述句
            # （连个像样的反弹都没有/盘面不买账/连个水花都没溅）。句中短语、前缀雷达
            # 看不见。只追踪：≥40% 才提示（且可能是话题驱动而非风格退化，需读样本甄别）。
            if q.get("flat_desc"):
                _fd = q["flat_desc"]
                _fp = 100 * _fd / q["scanned"]
                # R610：同操纵归因——近半判当期水位、远半作对照。
                # 这个指标尤其需要：它的 33% 上升本就可能是"近期新闻恰好多为
                # 利好不涨"的话题假象，近/远对照能把话题驱动与风格收敛分开。
                _fr = q.get("flat_desc_recent", 0)
                _fo = q.get("flat_desc_older", 0)
                _rn = (q["scanned"] + 1) // 2
                _on = q["scanned"] - _rn
                if _rn >= 3 and _on >= 3:
                    _frpct = 100 * _fr / _rn
                    _fopct = 100 * _fo / _on
                    # 同 R610：近/远对比优先。近半 < 远半 = 话题驱动（这批新闻
                    # 恰好多是利好不涨，描述本就该多），非风格退化；只有近半没降
                    # 甚至升高，才需要读样本甄别是否该给"换着说法"的技法指导。
                    if _frpct >= 40 and _frpct >= _fopct:
                        _fw = " ⚠️（近半未低于远半，读样本辨别风格退化还是话题驱动）"
                    elif _frpct < _fopct:
                        _fw = "（近半 < 远半，话题驱动特征，无需改 prompt）"
                    else:
                        _fw = "（近/远持平，需更多样本）"
                    lines.append(f"  📉 利好不涨描述复读: 近半 {_fr}/{_rn}（{_frpct:.0f}%）· "
                                 f"远半对照 {_fo}/{_on}（{_fopct:.0f}%）· "
                                 f"整窗 {_fd}/{q['scanned']}（{_fp:.0f}%）{_fw}")
                else:
                    _fw = (" ⚠️（描述收敛，读样本辨别是风格退化还是近期多利好不涨）"
                           if _fp >= 40 else "")
                    lines.append(f"  📉 利好不涨描述复读: {_fd}/{q['scanned']} 篇（{_fp:.0f}%）{_fw}")
            # R614：实操段套话复读（别急着/拿稳/插针/回踩/降杠杆）——R592 与 R613
            # 两处 prompt 修复的度量面（此前纯人工 grep 验证）。同 flat_desc 口径：
            # 只追踪不设门 + 近/远半窗对照区分「风格回归」与「本批新闻恰是该场景」。
            if q.get("stock_advice"):
                _sa = q["stock_advice"]
                _sp = 100 * _sa / q["scanned"]
                _sr = q.get("stock_advice_recent", 0)
                _so = q.get("stock_advice_older", 0)
                _rn2 = (q["scanned"] + 1) // 2
                _on2 = q["scanned"] - _rn2
                if _rn2 >= 3 and _on2 >= 3:
                    _srpct = 100 * _sr / _rn2
                    _sopct = 100 * _so / _on2
                    if _srpct >= 40 and _srpct >= _sopct:
                        _sw = " ⚠️（近半未低于远半，修复可能未生效，读样本确认）"
                    elif _srpct < _sopct:
                        _sw = "（近半 < 远半，修复生效中↓）"
                    else:
                        _sw = "（近/远持平，需更多样本）"
                    lines.append(f"  🧰 实操段套话复读: 近半 {_sr}/{_rn2}（{_srpct:.0f}%）· "
                                 f"远半对照 {_so}/{_on2}（{_sopct:.0f}%）· "
                                 f"整窗 {_sa}/{q['scanned']}（{_sp:.0f}%）{_sw}")
                else:
                    _sw = " ⚠️（套话收敛）" if _sp >= 40 else ""
                    lines.append(f"  🧰 实操段套话复读: {_sa}/{q['scanned']} 篇（{_sp:.0f}%）{_sw}")
            # R732：「放量」确认信号收敛的度量面（R732 prompt 修复的验证口径）。
            # 同 flat_desc/stock_advice：只追踪不设门 + 近/远半窗对照区分
            # 「风格回归」与「本批新闻恰好多谈量能」。近半 < 远半 = 修复生效中。
            if q.get("vol_confirm"):
                _va = q["vol_confirm"]
                _vp = 100 * _va / q["scanned"]
                _vr = q.get("vol_confirm_recent", 0)
                _vo = q.get("vol_confirm_older", 0)
                _rn3 = (q["scanned"] + 1) // 2
                _on3 = q["scanned"] - _rn3
                if _rn3 >= 3 and _on3 >= 3:
                    _vrpct = 100 * _vr / _rn3
                    _vopct = 100 * _vo / _on3
                    if _vrpct >= 40 and _vrpct >= _vopct:
                        _vw = " ⚠️（近半未低于远半，修复可能未生效，读样本确认）"
                    elif _vrpct < _vopct:
                        _vw = "（近半 < 远半，修复生效中↓）"
                    else:
                        _vw = "（近/远持平，需更多样本）"
                    lines.append(f"  📊 放量确认信号收敛: 近半 {_vr}/{_rn3}（{_vrpct:.0f}%）· "
                                 f"远半对照 {_vo}/{_on3}（{_vopct:.0f}%）· "
                                 f"整窗 {_va}/{q['scanned']}（{_vp:.0f}%）{_vw}")
                else:
                    _vw = " ⚠️（放量收敛，R732 修复待新帖验证）" if _vp >= 40 else ""
                    lines.append(f"  📊 放量确认信号收敛: {_va}/{q['scanned']} 篇（{_vp:.0f}%）{_vw}")
            # R734：watch-lead「先看/盯 X 能不能」收敛（第3段模板第三格）。
            # track-only，本轮不改 prompt（见 _WATCH_LEAD_RE 注释的三条判断）；
            # 近/远半窗是下窗口「是否跨 40% 行动线」的判据。
            if q.get("watch_lead"):
                _wa = q["watch_lead"]
                _wp = 100 * _wa / q["scanned"]
                _wr = q.get("watch_lead_recent", 0)
                _wo = q.get("watch_lead_older", 0)
                _rn4 = (q["scanned"] + 1) // 2
                _on4 = q["scanned"] - _rn4
                if _rn4 >= 3 and _on4 >= 3:
                    _wrpct = 100 * _wr / _rn4
                    _wopct = 100 * _wo / _on4
                    if _wrpct >= 40 and _wrpct >= _wopct:
                        _ww = " ⚠️（近半≥40% 且未低于远半 ⇒ 已过 R603 行动线，可考虑给 prompt 菜单）"
                    elif _wrpct < _wopct:
                        _ww = "（近半 < 远半，无需动作）"
                    else:
                        _ww = "（近/远持平，需更多样本）"
                    lines.append(f"  📋 实操 watch-lead 收敛: 近半 {_wr}/{_rn4}（{_wrpct:.0f}%）· "
                                 f"远半对照 {_wo}/{_on4}（{_wopct:.0f}%）· "
                                 f"整窗 {_wa}/{q['scanned']}（{_wp:.0f}%）{_ww}")
                else:
                    _ww = " ⚠️（watch-lead 收敛，track-only 观察中）" if _wp >= 40 else ""
                    lines.append(f"  📋 实操 watch-lead 收敛: {_wa}/{q['scanned']} 篇（{_wp:.0f}%）{_ww}")
            # R738：「热搜缺席」第2段模板收敛（track-only，R603/R734 同款：22% < 40% 行动线
            # 时只追踪不改 prompt；跨 40% 再给菜单）。
            if q.get("hotlist_absent"):
                _ha = q["hotlist_absent"]
                _hp = 100 * _ha / q["scanned"]
                _hr = q.get("hotlist_absent_recent", 0)
                _ho = q.get("hotlist_absent_older", 0)
                _rn5 = (q["scanned"] + 1) // 2
                _on5 = q["scanned"] - _rn5
                if _rn5 >= 3 and _on5 >= 3:
                    _hrpct = 100 * _hr / _rn5
                    _hopct = 100 * _ho / _on5
                    if _hrpct >= 40 and _hrpct >= _hopct:
                        _hw = " ⚠️（近半≥40% 且未低于远半 ⇒ 过 R603 行动线，可考虑给 prompt 菜单）"
                    elif _hrpct < _hopct:
                        _hw = "（近半 < 远半，无需动作）"
                    else:
                        _hw = "（近/远持平，需更多样本）"
                    lines.append(f"  📻 热搜缺席模板收敛: 近半 {_hr}/{_rn5}（{_hrpct:.0f}%）· "
                                 f"远半对照 {_ho}/{_on5}（{_hopct:.0f}%）· "
                                 f"整窗 {_ha}/{q['scanned']}（{_hp:.0f}%）{_hw}")
                else:
                    _hw = " ⚠️（热搜缺席收敛，track-only 观察中）" if _hp >= 40 else ""
                    lines.append(f"  📻 热搜缺席模板收敛: {_ha}/{q['scanned']} 篇（{_hp:.0f}%）{_hw}")
            # R741：活动 CTA 套话复读（track-only）。campaign 信息本身是返佣红线必须保留，
            # 追的是**引入句逐字复读**；战役期内改 prompt 无法验证 ⇒ 跨战役 >40% 再给菜单。
            if q.get("campaign_cta"):
                _ca = q["campaign_cta"]
                _cp = 100 * _ca / q["scanned"]
                _cr = q.get("campaign_cta_recent", 0)
                _co = q.get("campaign_cta_older", 0)
                _rn6 = (q["scanned"] + 1) // 2
                _on6 = q["scanned"] - _rn6
                if _rn6 >= 3 and _on6 >= 3:
                    _crpct = 100 * _cr / _rn6
                    _copct = 100 * _co / _on6
                    if _crpct >= 40 and _crpct >= _copct:
                        _cw = " ⚠️（近半≥40% ⇒ 下个战役开始时给「活动提法每帖换说法」菜单）"
                    elif _crpct < _copct:
                        _cw = "（近半 < 远半，无需动作）"
                    else:
                        _cw = "（近/远持平，需更多样本）"
                    lines.append(f"  🎁 活动CTA套话复读: 近半 {_cr}/{_rn6}（{_crpct:.0f}%）· "
                                 f"远半对照 {_co}/{_on6}（{_copct:.0f}%）· "
                                 f"整窗 {_ca}/{q['scanned']}（{_cp:.0f}%）{_cw}")
                else:
                    _cw = " ⚠️（活动CTA复读，track-only 观察中）" if _cp >= 40 else ""
                    lines.append(f"  🎁 活动CTA套话复读: {_ca}/{q['scanned']} 篇（{_cp:.0f}%）{_cw}")
            # R758：活动 CTA **结尾整句模板**收敛（读全文遥测 campaign_cta_tpl）。
            # 与上面的引入句雷达互补：引入句在 preview 内，结尾整句模板只在文尾。
            # ⚠️ 覆盖率 <100% 时占比分母用**有遥测帖数**（cv 列同步给出），
            #   并明说"仅对有遥测的 N 篇有意义"——不可把无遥测旧帖当未命中
            #   （R747：指标的量测口径要先自证；R731：分布必带样本基数）。
            _tpl = q.get("campaign_cta_tpl", 0)
            _tcov = q.get("campaign_cta_tpl_cov", 0)
            if _tcov > 0:
                _tp = 100 * _tpl / _tcov
                _tcr = q.get("campaign_cta_tpl_recent", 0)
                _tco = q.get("campaign_cta_tpl_older", 0)
                _trc = q.get("campaign_cta_tpl_cov_recent", 0)
                _toc = q.get("campaign_cta_tpl_cov_older", 0)
                if _trc >= 3 and _toc >= 3:
                    _trpct = 100 * _tcr / _trc
                    _topct = 100 * _tco / _toc
                    if _trpct >= 40 and _trpct >= _topct:
                        _tw = (" ⚠️（近半≥40% ⇒ 收敛复发：R758 轮换池未生效，"
                               "查 campaign_cta_style 是否每帖不同）")
                    elif _trpct < _topct:
                        _tw = "（近半 < 远半 ⇒ R758 轮换生效中）"
                    else:
                        _tw = "（近/远持平，需更多样本）"
                    lines.append(f"  🎁 活动CTA结尾模板收敛: 近半 {_tcr}/{_trc}"
                                 f"（{_trpct:.0f}%）· 远半对照 {_tco}/{_toc}"
                                 f"（{_topct:.0f}%）· 整窗 {_tpl}/{_tcov}"
                                 f"（{_tp:.0f}%）{_tw}")
                else:
                    _tw = " ⚠️（结尾模板收敛，track-only 观察中）" if _tp >= 40 else ""
                    lines.append(f"  🎁 活动CTA结尾模板收敛: {_tpl}/{_tcov} 篇"
                                 f"（{_tp:.0f}%，仅计有全文遥测的帖）{_tw}")
            elif q.get("campaign_cta_tpl_cov") == 0 and _tpl == 0:
                lines.append("  🎁 活动CTA结尾模板收敛: 无遥测数据"
                             "（窗口内帖子均早于 R758 上线，campaign_cta_tpl "
                             "字段不存在——不是 0 命中）")
        # R759：正文活动提及率（campaign_mention 遥测，覆盖数分母）。
        # 这不是收敛指标是**红线监护**：R758 提法菜单是条件句，若模型从此不在
        # 正文提活动（只靠注入标签保归因），互动驱动器就丢了（R741：KGST 提及
        # 1%→17% 靠正文提及）。判据=提及率是否维持在战役期应有水位；无遥测
        # 时明说，不并进"未检出"（R747）。
        _cmv = q.get("campaign_mention", 0)
        _cmcov = q.get("campaign_mention_cov", 0)
        if _cmcov > 0:
            _cmp = 100 * _cmv / _cmcov
            _cmr = q.get("campaign_mention_recent", 0)
            _cmo = q.get("campaign_mention_older", 0)
            _cmrc = q.get("campaign_mention_cov_recent", 0)
            _cmoc = q.get("campaign_mention_cov_older", 0)
            if _cmrc >= 3 and _cmoc >= 3:
                _cmrpct = 100 * _cmr / _cmrc
                _cmopct = 100 * _cmo / _cmoc
                lines.append(f"  🎁 正文活动提及率: 近半 {_cmr}/{_cmrc}"
                             f"（{_cmrpct:.0f}%）· 远半对照 {_cmo}/{_cmoc}"
                             f"（{_cmopct:.0f}%）· 整窗 {_cmv}/{_cmcov}"
                             f"（{_cmp:.0f}%）")
            else:
                lines.append(f"  🎁 正文活动提及率: {_cmv}/{_cmcov} 篇"
                             f"（{_cmp:.0f}%，仅计有全文遥测的帖）")
            # ★★ R921：**按语种拆开**（数据从 R803 起就在收，但一直没人渲染 =
            #   "指标建了不消费"，R780/R617 同族）。
            #   现场（12-05 线上件）：面板打「近半 6/10（60%）· 远半 8/10（80%）」，
            #   看起来像"提及率掉了 20pp"；按语种拆开才发现是**构成差**：
            #   zh-CN 7/13=54% ｜ zh-TW 7/7=100%（近半窗口里 zh-CN 占比更高）。
            #   6 天大样本的真值：zh-CN 70%(80/117) · zh-TW 67%(50/75) · en 92%(101/110)
            #   ⇒ 整体并未下滑，**是语种构成 + 小样本**在制造"趋势"（R803 同型）。
            #   n<8 的分桶只报数不下判断（R725：小样本禁止驱动机制）。
            _cml = q.get("campaign_mention_by_lang") or {}
            if len(_cml) >= 2:
                _parts, _min_cov = [], 10 ** 9
                for _lg, _v in sorted(_cml.items(), key=lambda kv: -kv[1]["cov"]):
                    _cov = _v.get("cov") or 0
                    if not _cov:
                        continue
                    _min_cov = min(_min_cov, _cov)
                    _pct = 100.0 * _v.get("hit", 0) / _cov
                    _parts.append("%s %d/%d（%.0f%%）"
                                  % ("未知" if _lg in ("?", "", None) else _lg,
                                     _v.get("hit", 0), _cov, _pct))
                if _parts:
                    lines.append("  🎁 提及按语种: " + " · ".join(_parts))
                    if _min_cov < 8:
                        lines.append("     ↳ ⚠️ 有分桶 n<8：只作方向性观察；"
                                     "「近半/远半」的差先看**语种构成**，再判是否整体下滑")
        elif q.get("campaign_mention_cov") == 0 and _cmv == 0:
            lines.append("  🎁 正文活动提及率: 无遥测数据"
                         "（窗口内帖子均早于 R759 上线，campaign_mention "
                         "字段不存在——不是 0 提及）")
        # ★★ R928b：**词表覆盖对账也进指标面板**。R864 把对账做进了日报，
        #   但日报只投递到钉钉——而钉钉 token 自 10-10 起失效 ⇒ 这条告警
        #   一直在生成、从未送达。第 14 次词表落后（R928）就是这样发生的：
        #   对账其实**报对了**（输出里就有 "Zero Gas Fees on Binance Wallet
        #   Gacha"），只是没人看见。面板是每轮都会被读的 ⇒ 放在这里才有人看。
        #   ⚠️ 必须放在上面 `if _cmcov > 0 / elif ...` **之外**：对账只依赖
        #   情报文件、与遥测无关。首版把它塞进了「提及按语种」那段里 ⇒
        #   一篇都没发出去的窗口（恰恰最该看对账的时候）它反而不显示
        #   （R918 同族：把不该被门控的读数放进了另一个数据集的门控里）。
        for _al in vocab_reconcile_lines():
            lines.append("  " + _al)
        # R289：FNG 三件套收口——滞回驱动量直方图 + 武装未剥离一致性告警。
        # hook_count 是近窗引入次数（武装条件 ≥2，故 1 = 距武装一步之遥的压力面）；
        # armed 但 market_stripped=False = R101 互补剥离疑似失效（禁令与盘面行
        # 同时在场=自相矛盾指令），生产现况 58/58 全部一致剥离。
        if s["fng_evaluated"]:
            _hist = " · ".join(f"hook={k} ×{v}"
                               for k, v in sorted(s["fng_hook_hist"].items()))
            lines.append(f"  🔥 FNG 锚点压力（{s['fng_evaluated']} 篇）: {_hist}")
        if s["fng_armed_not_stripped"]:
            lines.append(f"  ⚠️ FNG 武装但盘面未剥离 {s['fng_armed_not_stripped']} 篇"
                         f"——R101 互补剥离疑似失效，需排查")
        # R124：开场指纹雷达——共享前缀 ≥3/10 即预警（禁令仍走 main.py 机制，
        # 这里只负责让新指纹在成形期可见，不再依赖人工抽样发现）
        fp = opener_fingerprint(rows)
        if fp["alerts"]:
            detail = "、".join(f"“{p}…”×{c}" for p, c in fp["alerts"].items())
            lines.append(f"  🔭 开场指纹预警（近 {fp['scanned']} 帖开场共享前缀）: {detail}")
        # R600：分析段指纹雷达——开场雷达只看第一段，漏了第 2 段「我猜这波是主力…」
        # 这类分析段开场的复读（R596 实录 47% dashboard 全程没报，靠人工读 preview
        # 才发现）。同口径扫第二正文段开场，把人工发现过程继续产品化。
        bfp = body_fingerprint(rows)
        if bfp["alerts"]:
            bdetail = "、".join(f"“{p}…”×{c}" for p, c in bfp["alerts"].items())
            lines.append(f"  🔭 分析段指纹预警（近 {bfp['scanned']} 帖第二段共享前缀）: {bdetail}")
        # R613：结尾段指纹雷达——第三块盲区。开场雷达扫第一段、分析段雷达扫第二段，
        # 结尾段一直无覆盖，而 R598 已点明「ENDING 是最后一个发整句的池」（模型在
        # 结尾最放松、最易整句抄模板）。实证：全史「庄家这步」×17 做结尾段开头
        # （09-13~09-23，R598 之前的旧帖，已修复），该指纹从诞生到消失全程无任何
        # 雷达报过，靠人工翻 ending_style 才看见。同口径补齐。
        efp = ending_fingerprint(rows)
        if efp["alerts"]:
            edetail = "、".join(f"“{p}…”×{c}" for p, c in efp["alerts"].items())
            lines.append(f"  🔭 结尾段指纹预警（近 {efp['scanned']} 帖结尾共享前缀）: {edetail}")
        # R614：中间段落位置指纹——三个固定位置雷达（首段/第二段/末段）之间的盲区。
        # 生产帖正文 2~7 段（4 段占 168/291 为绝对主体），第 3 段实操段此前无任何覆盖，
        # 而 R592 的「拿稳/插针/回踩」与 R613 的「别急着」都发生在那里（均人工发现）。
        # 按 (段落位置, 前缀) 聚簇，任何中间位置成形即报。只报中间位置——首两段与末段
        # 各有专属雷达与专属标签，重复报会让同一指纹在 dashboard 出现两行。
        mfp = mid_segment_fingerprint(rows)
        for _pos, _al in sorted(mfp["alerts"].items()):
            _md = "、".join(f"“{p}…”×{c}" for p, c in _al.items())
            lines.append(f"  🔭 第{_pos + 1}段指纹预警（近 {mfp['scanned']} 帖该段共享前缀）: {_md}")
    n_pub = sum(s["by_provider"].values())
    if n_pub:
        lines.append(f"- 投递 {n_pub} 篇：分时 {_top(s['by_hour'])} / 来源 {_top(s['by_source'])}")
        # R655：**为什么排序改不动**——把机制说清楚，否则读者会以为
        # R654：**滚动 24h 配额的真实水位**——R653「86% 轮次提前退出」的根因，
        # 也是 R650「时段偏置几乎无法生效」的原因。
        # 机制（main.py:9152）：`sent_24h = count_since(24)` 是**滚动**窗口，
        # `>= MAX_DAILY_POSTS` 即提前 return。⇒ 每篇帖发布时它的"前 24h 已发数"
        # 决定当时还剩多少配额。实测该值在高浏览窗（北京 08–10，R973）中位
        # **11.0/12（92%）** ⇒ **配额在发帖前就已接近饱和**。
        # ⇒ 排序偏置（时段/浏览/活动）只能在"配额还剩几篇"里发挥作用；
        #    窗口长期占满 90%+ 时，**任何排序优化都无从下手**——
        #    真杠杆是**减量提质**或**改配额结构**，不是调排序权重。
        #
        # ⚠️ 刻意**放在 `if runs.get("n")` 之外**：配额水位是**按帖**属性，
        # 若嵌在 run_summary 门控里，纯发布行（无 run_summary）时会整块消失
        # —— 这正是 R643 犯过的错（护栏被不相干数据集门控）。且**只加块、
        # 不动既有行的缩进**（R646教训）。
        if s.get("quota_window_occupancy"):
            _occ = s["quota_window_occupancy"]
            _mx = _occ.get("max") or 12
            _gm = _occ.get("pref_window_median")
            _om = _occ.get("other_median")
            # ★ R918：读不到字段时必须**说明是兜底值**，不能让 12 冒充真实配额
            _qtag = ("" if _occ.get("max_source") == "field"
                     else "（⚠️ 未取到 max_daily_posts，按 12 兜底——别据此判断配额）")
            if _gm is not None and _mx:
                lines.append(
                    f"  🔒 滚动24h 配额水位: 全部已发帖发布时中位 "
                    f"{_occ.get('all_median', 0):.1f}/{_mx}（"
                    f"{_occ['all_median']/_mx*100:.0f}%）"
                    f" · 高浏览窗 {_gm:.1f}（{_gm/_mx*100:.0f}%）"
                    + (f" · 其他 {_om:.1f}" if _om is not None else "")
                    + _qtag)
            if _gm is not None and _mx and _gm / _mx >= 0.8:
                lines.append(
                    f"     ↳ **配额已在发帖前就接近饱和**（高浏览窗 "
                    f"{_gm/_mx*100:.0f}%）⇒ R650 时段偏置等排序优化"
                    f"**基本无从生效**。想提高高浏览窗的量，"
                    f"须走**减量提质**（少发、把配额留给好时段）"
                    f"或调整 `MAX_DAILY_POSTS`，**不是继续调排序权重**")
                # R658：配额是**最直接的杠杆**（候选供给极充足），
                # 而它是**仓库变量 `vars.MAX_DAILY_POSTS`**（不是 secret）
                # ⇒ 必须说清"改哪里"，否则读者只知道变量名却无从下手。
                # ★★ R918：百分比必须**按当前配额现算**。旧文案写死「16 篇 ≈ +33%、
                #   20 篇 ≈ +67%」是 12 篇/天时代的口径；在真实 60 篇配额下，
                #   那两句等于**建议把产量砍到 1/4 并称其为"增产"**（同 R843：
                #   没有出处的数字会反过来指导错误决策）。
                _p4 = 4.0 / _mx * 100
                _p8 = 8.0 / _mx * 100
                lines.append(
                    f"       · 调参位置：仓库 **Settings → Secrets and variables"
                    f" → Actions → Variables → `MAX_DAILY_POSTS`**"
                    f"（当前 {_mx}；0 = 不限）")
                lines.append(
                    f"       · 候选供给**远不是约束**（每天候选中位 517 vs 配额 "
                    f"{_mx}）⇒ 提高配额**线性增产**：在当前 {_mx} 的基础上 "
                    f"+4 篇 ≈ **+{_p4:.0f}%**、+8 篇 ≈ **+{_p8:.0f}%**"
                    f"（浏览贡献口径）")
                lines.append(
                    f"       · ⚠️ 代价：发帖频率提升 33%~67%，**币安账号权重风控"
                    f"需自行评估**；项目侧已有保护（达上限即静默保权重）")
            # R655：**为什么排序改不动**——把机制说清楚，否则读者会以为
            # "配额满"是偶发。实为滚动窗口的**严格对角自锁**：
            # 每篇帖的窗口退出时刻 = 它 24h 前的发帖时刻 ⇒
            # "夜间发帖 → 夜间释放 → 夜间再发帖"自我复制，
            # **释放时刻的历史分布 = 发帖时刻的历史分布（24/24 全对角）**。
            #
            # ⚠️ 刻意**放在水位阈值判断之外**：自锁是**结构性的**
            # （时间不可逆 ⇒ 任何水位下都成立），若嵌在
            # `if _gm/_mx >= 0.8` 里，低水位样本就看不到机制说明。
            # 门槛只该管"**现在**要不要收紧配额"这个动作，
            # 不该管"机制是什么"这段解释。R643 同款教训的另一面。
            _ls = _occ.get("last_slot_share")
            _lp = _occ.get("last_slot_pref")
            _sr = _occ.get("slot_release_pref_share")
            if _ls is not None and _lp is not None:
                lines.append(
                    f"     ↳ 施力点实测: {_ls:.0f}% 的帖是**抢最后一个空位**"
                    f"，其中仅 {_lp:.0f}% 落在高浏览窗"
                    + (f"；配额槽的释放时刻也只有 {_sr:.0f}% 落在高浏览窗"
                       if _sr is not None else ""))
            if _sr is not None and _sr < 30:
                lines.append(
                    f"       **机制（不可用排序打破）**：滚动 24h 窗口下，"
                    f"槽位释放时刻 = 24h 前的发帖时刻 ⇒ 夜间发帖的槽"
                    f"**恰好在夜间释放**，被低浏览时段立即接走，形成自锁。"
                    f"时间不可逆 ⇒ 排序只能改'发哪一篇'，"
                    f"改不了'什么时候有空位'")
            # R660：★ `apply_hour_preference_boost` 是**零影响的无效实现**。
            # 它给**所有**候选减同一个常数（`impact_score -= 2`），
            # 而排序键是 `(-impact_score, age_hours)`
            # ⇒ (s_i - 2) - (s_j - 2) = s_i - s_j ⇒ **相对顺序完全不变**
            # ⇒ `sort()` 是空操作，选出的前 N 篇与不加分时**逐条相同**。
            #
            # ⚠️ **口径纠正（R661）**：我首版在这里写"跨度 6~1007 ⇒ 0.2% 效力"，
            # **那是错的**——1007 来自 `PRIORITY_SEED_SCORE=999`（人工置顶种子
            # `priority_seed:bitget-hack` + freshness），**不是自然分布**。
            # 排除种子后自然跨度是 **6~54（跨度 48，n=482）** ⇒ -2 分相对效力
            # **4.2%**，是0.2% 的 **21 倍**。⇒ 我的护栏把无效程度夸大了 21 倍
            # （R641「用对口径」的同类错误，我自己犯的）。
            # ⇒ **结论不变**：主因是上面的数学恒等式（均匀减分不改变排序），
            #    量级只是次要理由。**理由要准，不能因为结论对就放过错的数。**
            #
            # 它有完整注释、遥测字段与测试，**看起来已实现**——
            # 这比 bug 更隐蔽：代码在跑、字段在落、测试在过，行为却零变化。
            # ⇒ 必须常驻告警，否则后人看到"R650 已实现"就以为问题解决了。
            _tp2 = _time_pref_penalty_from_main()
            _tp2s = f"{_tp2:g}" if isinstance(_tp2, (int, float)) else "**未知**"
            lines.append(
                f"       ⚠️ **R650 的时段偏置是无效实现**（R660 实测）："
                f"它给所有候选减**同一个常数**（-{_tp2s}），"
                f"而排序键 `(-impact_score, age)` ⇒ 相对顺序不变 ⇒ **sort 是空操作**。"
                f"生产 impact_score 自然跨度 6~54（已排除人工置顶种子 999），"
                    f"-{_tp2s} 分仅**4.2%**效力（量级是次要理由，主因是上面的数学恒等式）"
                f"（R622 量纲对齐）。**'时段偏置已实现'是假的**——"
                f"要真把配额推向高窗，须改**跨轮次的配额分配**，不是同批排序")
        # R652：平台维度。**这是"流量从哪来"的唯一可见面**。
        # 生产实测 312 篇**全是纯 binance**——而代码支持 binance / okx_draft /
        # telegram 三种组合（`PUBLISH_PLATFORMS`，secret 已正确注入 workflow）。
        # 报表此前完全不显示这个维度 ⇒ 无法回答"副平台开着还是关着"。
        # 注意 `platforms` 只记**真实送达**，所以副平台缺席 = 真没发出去，
        # 不是"发了没记账"。
        if s["by_platform"]:
            _plats = " · ".join(f"{k} ×{v}" for k, v in
                                sorted(s["by_platform"].items(), key=lambda x: -x[1]))
            _extra = (f"（{s['multi_platform_posts']} 篇多平台镜像）"
                      if s["multi_platform_posts"] else "")
            lines.append(f"  📡 平台分布: {_plats}{_extra}")
            if set(s["by_platform"]) == {"binance"}:
                lines.append(
                    f"     ↳ 仅 binance 单平台：副平台（okx_draft / telegram）"
                    f"**当前无产出**。开关在仓库变量 `PUBLISH_PLATFORMS`"
                    f"（未设时默认 binance）—— 启用前先确认 secret 与合规要求"
                    f"（OKX 官方无发帖 API，草稿模式需人工粘贴）")
        # R343：分周节奏（自然周序，缺勤日不渲染）——周末/工作日发布分布，配合
        # 时段均浏览回答「哪天发」；无投递周维数据时整行静默（零噪音）
        if s.get("by_weekday"):
            _wd = " ".join(f"{_WEEKDAY_NAMES[i]}×{s['by_weekday'][i]}"
                           for i in range(7) if s["by_weekday"].get(i))
            if _wd:
                lines.append(f"  分周: {_wd}")
        lines.append(f"  模型 {_top(s['by_provider'])} / 首标的 {_top(s['by_token'])} / 配图率 "
                     f"{s['images']}/{n_pub}")
        # R222：内容新鲜度漂移监控——生产基线中位 ~1.9h / P75 ~3.1h（109 篇全史
        # 79%<3h、零篇 ≥24h）；中位数抬升即查各源日期解析（fail-open 风险面）
        if s.get("pub_ages"):
            _ag = sorted(s["pub_ages"])
            lines.append(f"  ⏱️ 内容新鲜度: 中位 {_ag[len(_ag)//2]}h · P75 "
                         f"{_ag[min(len(_ag)*3//4, len(_ag)-1)]}h · 最老 {_ag[-1]}h"
                         f"（样本 {len(_ag)} 篇）")
        # R123：全文零挂件帖 = Write2Earn 生命线失守（保底机制被绕过）的直接信号
        if s.get("zero_widget_posts"):
            lines.append(f"  ⚠️ 全文零有效挂件 {s['zero_widget_posts']}/{n_pub} 篇——保底机制被绕过，需排查")
        # R610：稳定币-only 零挂件显性列出（R316/R586 契约的合规结果，非失守）。
        # 与上面告警分开：让"告警消失"可归因到口径修正，而不是让人怀疑观测被关掉。
        if s.get("zero_widget_stablecoin_only"):
            lines.append(f"  ℹ️ 稳定币-only 零挂件 {s['zero_widget_stablecoin_only']} 篇"
                         f"（R316「稳定币不做挂件」契约 + R586 选稿跳过，不计失守）")
        # R670：**挂件额度使用率**分布——零挂件告警的**互补面**。
        # ★ 为什么要这一行：R123 只答"有没有失守"，**不答"额度用满了吗"**。
        #   生产实测 92% 的帖只用 1~2 个（上限 3）——单看零挂件=0 一切正常，
        #   读者**无法判断**这是"源文只提一个币"（正常）还是"漏织"（缺陷）。
        # ⚠️ 已核实的三条结论（R670，避免下轮重复排查）：
        #   ① 超限降格 R367 **已生效**（09-21 后 157 篇 max=3，无超限）
        #   ② 未用满**不是缺陷**——抽样 6 篇零漏挂，源文只提 1~2 个币
        #   ③ 唯一零挂件是 R316 契约（USDC 稳定币不做挂件）⇒ 已单列
        # ⚠️ **分母按「降格上线时刻」分层**（R659/R665 纪律）：
        #   降格前的老稿 `widget_count` 可达 12（**当时逻辑还不存在**），
        #   混进分布 ⇒ 护栏显示"4/8/12 个"⇒ **读者误以为降格没生效**。
        _whn = s.get("widget_hist_new") or {}
        if _whn:
            _nn = sum(_whn.values())
            # R762：**「未用满」= 挂件数 < 上限**（源文常只提 1~2 个币，
            #   未用满是常态非缺陷）。旧代码用 `k <= _WIDGET_CAP`（等于全部）
            #   却把标签写死「≤2 个占」⇒ 有 36 篇用满 3 个时也显示 100%，
            #   **显示与计算不符**（R747 家族：雷达行必须量它自称的东西，
            #   一个恒为 100% 的"使用率"没有任何信息量）。
            _cap = _widget_cap()
            _nnotfull = sum(v for k, v in _whn.items() if k < _cap)
            _nmax = max(_whn)
            _nflag = "✅" if _nmax <= _cap else "❌"
            lines.append(
                f"  📊 挂件额度使用（降格后 {_nn} 篇，**上限 {_cap}**"
                f"← main.py `MAX_TOKENS_PER_POST`）: "
                + " · ".join(f"{k}个 {v}" for k, v in sorted(_whn.items()))
                + f"　⇒ 未用满（<{_cap} 个）占 **{_nnotfull/_nn*100:.0f}%**")
            lines.append(
                f"     ↳ {_nflag} 近窗最大 **{_nmax}** 个"
                + ("" if _nmax <= _cap else "（**超限 ⇒ 降格失效**）")
                + "　·未用满是常态（源文常只提 1~2 个币），抽样验证**零漏挂**"
                f"⇒ **本行是使用率现状，不是缺陷告警**")
        elif s.get("widget_hist"):
            _whall = s.get("widget_hist") or {}
            _wtot = sum(_whall.values())
            _cap2 = _widget_cap()
            _wover = sum(v for k, v in _whall.items() if k > _cap2)
            lines.append(
                f"  ❌ 挂件降格**未生效**：超上限（>{_cap2} 个）"
                f"{_wover}/{_wtot} 篇**持续出现在末次超限之后**"
                f"（时间聚集判据）⇒ 须查 `_cap_cashtag_widgets` 接线: "
                + " · ".join(f"{k}个 {v}" for k, v in sorted(_whall.items())))
        # R125：零标签帖 = #Write2Earn 返佣归因丢失
        if s.get("zero_tag_posts"):
            lines.append(f"  ⚠️ 全文零标签 {s['zero_tag_posts']}/{n_pub} 篇——返佣归因丢失，需排查")
        # R284：活动标签覆盖——情报新鲜却零活动标签 = _inject_campaign_tag 疑似回归
        if s.get("campaign_tag_zero_fresh"):
            lines.append(f"  ⚠️ 情报新鲜但无活动标签 {s['campaign_tag_zero_fresh']}/"
                         f"{s['campaign_tag_evaluated']} 篇——创作激励活动标签未注入，需排查")
        # R291：实际注入的活动标签分布（有显式字段的行才统计）
        if s.get("campaign_tags"):
            _cts = " · ".join(f"{k} ×{v}" for k, v in s["campaign_tags"].most_common(3))
            lines.append(f"  🏷️ 活动标签注入: {_cts}")
        # R612：浏览加权表覆盖审计——R608 到底在给哪些币 ±5，谁被挡在表外。
        # 关键不是"表里有谁"，而是**表外那批高浏览币**：它们的样本量 n 小，
        # 而 n 之所以小恰恰因为"我们发得少"——于是"发得多→n 大→留在表内
        # → 低浏览币被持续重排到后置 → 继续发得少"的自我强化回路。
        # 生产实锤：BNB 中位浏览 247（全场最高之一）因 n=1 被挡在表外，
        # 而中位 36 的 DOGE 因 n=3 差一点进表。数据在，机制在，无人可见。
        _eb = s.get("eng_boost")
        if _eb:
            _mn = _eb["min_n"]
            _fmt2 = lambda items: " · ".join(
                f"{i['token']}(浏览{i['median_views']},n={i['n']},发{i['published']})"
                for i in items) or "无"
            lines.append(f"  ⚖️ 浏览加权表（min_n={_mn}，{len(_eb['in_table'])} 币在表内"
                         f"参与 ±5 排序）: {_fmt2(_eb['in_table'][:8])}")
            if _eb["out_table"]:
                # 反馈回路告警：表外币的浏览中位显著高于表内中位 = 加权方向
                # 与数据背离。给阈值而非主观判断：表外最高浏览 > 表内最低浏览。
                _in_min = min((i["median_views"] for i in _eb["in_table"]),
                              default=None)
                _out_max = max((i["median_views"] for i in _eb["out_table"]),
                               default=None)
                _loop = (_in_min is not None and _out_max is not None
                         and _out_max > _in_min)
                _tag = (" ⚠️ 表外高触达币被min_n 挡在加减分之外"
                        if _loop else "")
                lines.append(f"  🚫 表外（样本不足，加权不生效）: "
                             f"{_fmt2(_eb['out_table'][:8])}{_tag}")
                if _loop:
                    lines.append(f"     ↳ 自我强化回路：低浏览币发得多→n 大→留在表内"
                                 f"→ 被持续重排到后置 → 继续发得少；"
                                 f"高浏览币发得少→n 小→被挡表外 → 永远得不到加分。"
                                 f"需人工决定是否放宽 min_n 或改用其他样本来源")
        # R661：★ **加权有效性审计**（机械判定，不靠人眼扫代码）。
        # R660 血泪：给所有候选减同一常数 = 相对顺序不变 = **零影响**，
        # 而它有完整注释 + 遥测字段 + 单测 + 护栏 ⇒ 看起来已实现。
        # ⇒ 每个改 `impact_score` 的方法都该被判定：
        #   **无条件的加减分 = 全部候选同量平移 = 对排序零影响**。
        # ⚠️ "有条件"只说明**结构上**在区分，不代表条件恒真时仍有效——
        #   故此处只报结构事实，不替读者下"一定有效"的结论（R651）。
        _bx = _boost_effectiveness_from_main()
        if _bx is None:
            lines.append("  ⚠️ 加权有效性审计: **无法判定**"
                         "（AST 解析失败，不等于'全部正常'）")
        elif not _bx:
            lines.append("  ℹ️ 加权有效性审计: 未找到改写 `impact_score` 的方法"
                         "（可能实现已改名或删除——**请核对**）")
        else:
            _flat = [f"{k}{v['amps'][0]}"
                     for k, v in _bx.items()
                     if v["unguarded"] and not v["guarded"]]
            _cond = [k for k, v in _bx.items()
                     if v["guarded"] and not v["unguarded"]]
            _mix = [k for k, v in _bx.items()
                    if v["guarded"] and v["unguarded"]]
            lines.append(
                f"  🔬 加权有效性审计（AST）: {len(_bx)} 个方法改写 "
                f"`impact_score` — 有条件区分 **{len(_cond)}** 个"
                + (f"，**均匀平移（对排序零影响）{len(_flat)}** 个" if _flat else "")
                + (f"，混合 **{len(_mix)}** 个" if _mix else ""))
            if _flat:
                lines.append(
                    f"     ↳ ⚠️ **均匀平移 = 无效**（R660 判据）："
                    f"给全部候选同量加减 ⇒ 相对顺序不变 ⇒ sort 是空操作。"
                    f"涉及：{', '.join(_flat[:4])}"
                    + ("…"if len(_flat) > 4 else ""))
            if _cond:
                lines.append(
                    f"     ↳ 有条件区分（结构上只改部分候选）："
                    f"{', '.join(_cond[:4])}" + ("…"if len(_cond) > 4 else "")
                    + "　—— ⚠️ 结构有效≠实际有效，仍需命中数据佐证")
        # R285：浏览/互动面板——有 join 上的样本才渲染（无 stats 时整块不出现）。
        # 三维均浏览是"哪类帖有流量"的第一手答案：时段/体裁/来源各自的样本量
        # 一并给出，样本 <3 的桶只展示不解读（避免小样本误判）。
        #
        # R628：**分母必须显式**——原文案「59 篇有记录」读起来像"共 59 篇"，
        # 而生产实测 274 篇已发布、内容库只 59 篇（**22%**）。两者混同会让
        # "均浏览 137"被读成全站水平，实际只是**头部 1/5 帖**的水平。
        # 与 R621/R624 同判据：指标的覆盖面往往比指标本身更重要。
        #
        # 采集机制（已核实 content_stats.jsonl）：**每日 04:00Z 一次性快照**、
        # 累积式覆盖历史。所以采集日之前的帖永远没有浏览数据（**不是缺口**），
        # 采集日当天的帖要等次日快照（当天显示偏低）——两者都不是数据缺失，
        # 但**读者无法自行区分"没采到"与"没数据"**，故把分母直接摆出来。
        if s.get("stats_posts"):
            _v = s["stats_views"]
            _lk = s["stats_likes"]
            _cm = s["stats_comments"]
            _fmt = lambda xs: f"{sum(xs)/len(xs):.0f}" if xs else "-"
            _med = lambda xs: f"{statistics.median(xs):.0f}" if xs else "-"
            _den = s.get("delivered_joinable_posts") or 0
            _pct = f"（{s['stats_posts'] / _den * 100:.0f}%）" if _den else ""
            lines.append(f"  📊 内容数据（{s['stats_posts']}"
                         + (f"/{_den} 篇已发布帖有浏览数据{_pct}" if _den else " 篇有记录")
                         + "）: "
                         # R610：浏览同时给均值与中位。R609 已实证「长文+30%」是单篇
                         # 414 离群的假象（中位只 +17%），此后凡报浏览必须两个数并排，
                         # 否则读者（包括下一轮做决策的我）又会被均值单独带走。
                         f"均浏览 {_fmt(_v)} · 浏览中位 {_med(_v)} · "
                         f"均点赞 {_fmt(_lk)} · 均评论 {_fmt(_cm)}"
                         f"（总浏览 {s['stats_views_total']}）"
                         + (f"—— 均值为该 {_pct.strip('（）')} 子集水平、**非全站**"
                            if _den and s["stats_posts"] < _den else ""))
            # R641：归因一律看**日均浏览速率**。上面的均浏览/中位是累积量，
            # 跨帖不可比——唯一快照里 09-27 的帖已累积 5.7 天、10-01 的只有
            # 1.0 天，绝对值排序比的是"活了多久"。所以下面的归因行换速率口径，
            # 并把曝光时长不足/未知的样本数显式摆出来（它们不参与归因）。
            _rt = s.get("stats_rates") or []
            if _rt:
                _sk = s.get("stats_rate_skipped", 0)
                lines.append(f"    日均浏览速率: 中位 {statistics.median(_rt):.0f}/天"
                             f" · 均值 {sum(_rt)/len(_rt):.0f}/天"
                             f"（{len(_rt)} 篇可归因"
                             + (f"，{_sk} 篇因曝光时长未知/为 0 不参与归因" if _sk else "")
                             + "）")
            _hb = _bucket_line(s["stats_by_hourbucket"])
            if _hb:
                lines.append(f"    时段速率中位: {_hb}")
            _gg = _bucket_line(s["stats_by_genre"])
            if _gg:
                lines.append(f"    体裁速率中位: {_gg}")
            _sc = _bucket_line(s["stats_by_source"], top=3)
            if _sc:
                lines.append(f"    来源速率中位: {_sc}")
            # R602：文风维度 × 浏览——把 R521/R288/R130/R592 轮换的开场/人设/结尾/
            # 实操角度各自的真实浏览量摆出来，回答「哪种套路真能带来流量」，让文风
            # 旋钮从「凭最佳实践猜」转向「按 engagement 调」。无样本的维度整行静默。
            #
            # R610：标签从「均浏览」改「浏览中位」——排序键换成中位数后，展示值
            # 与标签必须同口径。否则「内幕爆料腔 151 排在 悬念设问 99 后面」这种
            # 面板会让人以为排序坏了，或反向去信那个已被证伪的均值。
            for _label, _key in (("开场钩子速率中位", "stats_by_hook"),
                                  ("人设速率中位", "stats_by_persona"),
                                  ("结尾套路速率中位", "stats_by_ending"),
                                  ("实操角度速率中位", "stats_by_cta")):
                _bl = _bucket_line(s[_key])
                if _bl:
                    lines.append(f"    {_label}: {_bl}")
            # R642：显著性判据行。上面四行+三行归因**逐条都不可据以调 prompt**
            # ——生产实测七个维度全部过不了置换检验。不写这一行，读者会把
            # 「内幕爆料腔 115 比痛点直击 71 高」当成调prompt 的依据，
            # 而那是纯噪声（R622 同类：拿不成立的差异改已在生效的东西）。
            # 判读纪律见 _bucket_significance 注释。
            _sig_all = {}
            _tested_n = 0
            _notes = []
            for _key in ("stats_by_hourbucket", "stats_by_genre", "stats_by_source",
                         "stats_by_hook", "stats_by_persona", "stats_by_ending",
                         "stats_by_cta"):
                _bk = s.get(_key) or {}
                if not _bk:
                    continue
                _tested_n += 1
                _sg, _note = _bucket_significance(_bk)
                if _note:
                    _notes.append(_note)
                if _sg:
                    _sig_all.setdefault(_key, set()).update(_sg)
            if _tested_n:
                _key2label = {"stats_by_hourbucket": "时段",
                              "stats_by_genre": "体裁",
                              "stats_by_source": "来源",
                              "stats_by_hook": "开场钩子",
                              "stats_by_persona": "人设",
                              "stats_by_ending": "结尾套路",
                              "stats_by_cta": "实操角度"}
                if _sig_all:
                    _names = "、".join(
                        f"{_key2label.get(k, k)}:{'/'.join(sorted(v))}"
                        for k, v in _sig_all.items())
                    lines.append(f"    ✅ 显著高于随机的桶: {_names}"
                                 f"（其余 {_tested_n - len(_sig_all)} 个维度不可区分"
                                 f"——**只据✅项调 prompt**，勿据其余项）")
                else:
                    lines.append(
                        f"    ⚪ 归因差异检验：全部 {_tested_n} 个维度**均不可与随机区分**"
                        f"——上面的排序是噪声，**不可据此调 prompt/配比**。"
                        f"要提高阅读量请先扩样本（继续每日导出 content_stats），"
                        f"或从选题主因（源/币种/事件类型）入手。")
        # R643/R644：可读性护栏。**这是"修复有没有生效"的唯一证据面**
        # ——修复在净化层跑，但若不看发布文本（final_preview），就无人知道
        # 它是否真的消除了病态形态（R612 同源：程序在跑 ≠ 修好了）。
        # cashtag_tight 应随 R643 上线**归零**；不归零说明修复被绕过
        # （例如某条出海口直发 payload 未经 _sanitize_content）。
        #
        # ⚠️ **必须独立于 `stats_posts`（浏览数据）渲染**——首版把它放在
        # `if s.get("stats_posts")` 块内，实测无浏览数据时整块不渲染。
        # 那是错的耦合：可读性与"有没有 CSV 导出"毫无关系，而内容库覆盖率
        # 只有 20%（R628）⇒ 八成情况下这条护栏会静默消失。**指标不该被
        # 另一个不相干数据集的存在与否门控**（R612「沉默不是通过」）。
        # ★★ R780：门条件加全文遥测——新帖挂件多在 200 字预览外 ⇒ preview 口径
        # 的 cashtag_total 恒 0，只按它开门等于 R772 修复的验证面对新帖静默
        # （和它要修的盲区同型：度量只覆盖半条链路）。
        if s.get("cashtag_total") or s.get("cashtag_tight_full_n"):
            _tight = s["cashtag_tight"]
            _tot = s["cashtag_total"]
            # ⚠️ _tot 可能为 0（新帖挂件全在预览外）⇒ 预览分支自己防零，
            #    不能在这里无条件除（R712：Mock/边界态让整行崩掉比不显示更坏）。
            _pct = (_tight / _tot * 100) if _tot else 0.0
            # ★★ R780：preview 口径对新帖恒 0（挂件都在 200 字外）⇒ 优先用
            # 全文遥测 cashtag_tight_full；有遥测的行才算，没有则退回 preview
            # 口径并注明是下界。R772（weave 后补空格）的修没修好，只能靠这个
            # 全文值说话（R647 盲区同族：度量只覆盖半条链路）。
            _ft = s.get("cashtag_tight_full")
            _fn = s.get("cashtag_tight_full_n") or 0
            _fw = s.get("cashtag_tight_widgets") or 0
            if _fn:
                _fp = 100 * _ft / _fn
                if _ft:
                    lines.append(
                        f"  ⚠️ 正文$挂件紧贴中文 {_ft}/{_fn} 篇（{_fp:.0f}%，"
                        f"共 {_fw} 处；全文遥测口径）：这些位置币安**不会**渲染成"
                        f"可点击行情标签（R643/R772 修复后应为 0，非 0 说明有"
                        f"出海口绕过补空格）")
                else:
                    lines.append(
                        f"  ✅ 正文$挂件间距正常（全文遥测 {_fn} 篇全部为独立"
                        f"token，可渲染为可点击行情标签）")
            elif _tight:
                lines.append(
                    f"  ⚠️ 正文$挂件紧贴中文 {_tight}/{_tot}（{_pct:.0f}%，"
                    f"preview 口径=下界）："
                    f"这些位置币安**不会**渲染成可点击行情标签"
                    f"（R643 修复后应为 0，非 0 说明有出海口绕过净化层）")
            else:
                lines.append(
                    f"  ✅ 正文$挂件间距正常（{_tot} 个全部为独立 token，"
                    f"可渲染为可点击行情标签）")
        # R646：标题侧两行——紧贴（R643 靶子）与纯名（R645 靶子）分列。
        # **必须分侧且必须分原因**：标题走独立出海口，混进正文分母会同时
        # 掩盖两侧效果；只报紧贴则会让"修好补空格"掩盖"织入没跑"。
        #
        # R659：★ **按修复上线时刻分层**。此前这里在**旧稿**上算出 69%
        # 并注明"修复后应为 0"⇒ 读起来像"修复无效"，**这是误读**：
        # 修复只对上线后新发的稿生效；而上线后若恰逢**配额满（不发帖）**，
        # 新稿分母为 0 ⇒ 必须说"**暂无新样本**"，而非沿用旧稿违规率
        # （R612：沉默不是通过；R610：判读前先分层）。
        if s.get("title_cashtag_total"):
            _tt = s["title_cashtag_tight"]
            _tn = s["title_cashtag_total"]
            _tpct = _tt / _tn * 100
            _pn = s.get("title_cashtag_total_postfix", 0)
            _pt = s.get("title_cashtag_tight_postfix", 0)
            if _pn:
                # 有新样本 ⇒ 只按新样本判修复效果（旧稿单列，不混入）
                if _pt:
                    lines.append(
                        f"  ⚠️ 标题$挂件紧贴中文（新稿）{_pt}/{_pn}"
                        f"（{_pt/_pn*100:.0f}%）：修复上线后**仍有紧贴**"
                        f"⇒ 净化层可能被绕过")
                else:
                    lines.append(
                        f"  ✅ 标题$挂件间距正常（新稿 {_pn} 个全部独立 token，"
                        f"修复上线后零紧贴）")
                if _tt:
                    lines.append(
                        f"     ↳ 另有**旧稿**紧贴 {_tt}/{_tn}（{_tpct:.0f}%，"
                        f"修复前发布）—— **不计入修复效果判定**")
            else:
                # ★ 无新样本：**保留告警**（R619：告警消失必须可归因，
                # 不能因为"分母是新稿"就把旧稿的问题静音——那正是本条要修的
                # 误读），只**追加**"旧稿/历史残留"的限定语。
                if _tt:
                    lines.append(
                        f"  ⚠️ 标题$挂件紧贴中文 {_tt}/{_tn}（{_tpct:.0f}%）："
                        f"标题是信息流第一触点，此处失效损失最大")
                    lines.append(
                        f"     ↳ **全部来自修复上线前的旧稿**"
                        f"（新稿 0 个，**无法判定修复效果**）"
                        f"—— 告警对旧稿仍成立，修复效果须等配额释放产生新稿再看"
                        f"（配额满时本就不发帖，R654）")
                else:
                    lines.append(
                        f"  ✅ 标题$挂件间距正常（{_tn} 个全部为独立 token）")
        if s.get("article_titles"):
            _na = len(s["article_titles"])
            _pure = s.get("title_pure_ticker", 0)
            # R659：同样按修复上线时刻分层（旧稿纯名不代表修复无效）
            _pn2 = s.get("article_titles_postfix", 0)
            _pp2 = s.get("title_pure_ticker_postfix", 0)
            if _pn2:
                _pure = _pp2
                _na_disp = _pn2
                if _pp2:
                    lines.append(
                        f"  ⚠️ 长文标题含币种纯名（新稿）{_pp2}/{_pn2}"
                        f"（{_pp2/_pn2*100:.0f}%）：修复上线后**仍有纯名**"
                        f"⇒ 织入未跑（R645）")
                else:
                    lines.append(
                        f"  ✅ 长文标题无币种纯名（新稿 {_pn2} 篇，R645 修复后）")
                if s.get("title_pure_ticker", 0) and _pp2 != s.get("title_pure_ticker", 0):
                    lines.append(
                        f"     ↳ 旧稿另有纯名 {s.get('title_pure_ticker', 0)}/{_na}"
                        f"（修复前发布）—— **不计入修复效果判定**")
                _na = _pn2
            elif _pure:
                # ★ 无新样本：**保留告警**（R619 告警消失必须可归因），
                # 只追加"旧稿/历史残留"限定语
                lines.append(
                    f"  ⚠️ 长文标题含币种纯名 {_pure}/{_na}"
                    f"（{_pure/_na*100:.0f}%）：该织入 $ 挂件却写成纯名"
                    f"（如「BTC 86110稳着」）—— 信息流第一触点失去返佣入口")
                lines.append(
                    f"     ↳ **全部来自修复上线前的旧稿**（新稿 0 篇，"
                    f"**无法判定修复效果**）—— 告警对旧稿仍成立，"
                    f"修复效果须等配额释放产生新稿再看（R654）")
                _pure = 0
                lines.append(
                    f"     ↳ 检测池 {len(_pure_ticker_pool())} 币"
                    f"（token_engagement 键 ∪ 高频兜底），"
                    f"**小于织入侧的全交易对池** ⇒ 冷门币纯名为**下界估计**")
            elif s.get("title_with_cashtag"):
                lines.append(
                    f"  ✅ 长文标题$挂件覆盖 {s['title_with_cashtag']}/{_na}"
                    f"（{s['title_with_cashtag']/_na*100:.0f}%，无币种纯名遗漏）")
        _lp = s.get("layout_paragraphs") or []
        if _lp:
            _zero = sum(1 for x in _lp if x == 0)
            _zero_pct = _zero / len(_lp) * 100
            _flag = ("⚠️ " if _zero else "")
            lines.append(
                f"  {_flag}正文分段: 中位 {statistics.median(_lp):.0f} 个空行"
                f"· 无分段 {_zero}/{len(_lp)} 篇（{_zero_pct:.0f}%）"
                f"（final_preview 截断至 200 字，为下界估计）")
        # R672：**最长段落汉字数**（短讯）。
        # ★ 与上一行"分段"**互补**：那一行答"有没有分段"，
        #   这一行答"每段有多长"—— R671 实测**段数已达标**（中位 3~4 段）
        #   真正的差距在这里（段均 36、p90 61；人工范文 26）。
        # ⚠️ 手机端一屏读不完 60 字 ⇒ >60 是**可读性红线**（R644 同源）。
        # ⚠️ **只统计短讯**（长文按 500~800 字设计，小标题段落天然更长）。
        # ⚠️ **不基于 final_preview**：它只存前 200 字 ⇒ 尾部不可见（R647）。
        _pmn = s.get("para_max_n") or 0
        if _pmn:
            _pavg = s["para_max_sum"] / _pmn
            _p60 = s.get("para_max_over60") or 0
            _p80 = s.get("para_max_over80") or 0
            _pflag = ("✅ " if _p60 / _pmn <= 0.05
                      else ("⚠️ " if _p60 / _pmn <= 0.15 else "❌ "))
            lines.append(
                f"  {_pflag}最长段落 {_pmn} 篇：均 {_pavg:.0f} 汉字"
                f"· >60 字 { _p60}（{_p60/_pmn*100:.0f}%）"
                f"· >80 字 {_p80}（{_p80/_pmn*100:.0f}%）"
                f"　（prompt 卡「每段 ≤35 汉字」；**读全文**统计，"
                f"非 final_preview 下界）")
        # R672b：**复读指纹**（prompt 早就有预防，但**一直没度量**
        #   ⇒ 无法验证预防是否奏效）。这里补上消费面。
        # ⚠️ 判读口径（纪律 9）：**持续状态不降级**——若比例仍高，
        #   说明 prompt 预防**无效**，得改机制而不是只改文案。
        _fp_n = s.get("fp_n") or 0
        _fp_n4 = s.get("fp_n4") or 0
        if _fp_n and _fp_n4:
            _r3 = s["fp_p3_yes"] / _fp_n
            _r4 = s["fp_p4_yes"] / _fp_n4
            def _fpf(r):
                return ("✅ " if r <= 0.15
                        else ("⚠️ " if r <= 0.30 else "❌ "))
            lines.append(
                f"  第3段以「别急着」起手：{_fpf(_r3)}"
                f"{s['fp_p3_yes']}/{_fp_n}（{_r3*100:.0f}%）；"
                f"第4段以「你觉得」起手：{_fpf(_r4)}"
                f"{s['fp_p4_yes']}/{_fp_n4}（{_r4*100:.0f}%）"
                f"　（prompt 已预防；**若仍高说明预防无效**，"
                f"需改机制）")
        # R286：长文标题眼钩基线（有长文标题才渲染）+ 禁用领词告警
        if s.get("article_titles"):
            _n = len(s["article_titles"])
            _avg = sum(len(t) for t in s["article_titles"]) / _n
            _hooks = " · ".join(f"{k} {v}/{_n}"
                                for k, v in s["title_hooks"].most_common())
            lines.append(f"  📐 长文标题（{_n} 篇 · 均长 {_avg:.0f} 字）: {_hooks}")
        if s.get("title_leadin_hits"):
            _hits = s["title_leadin_hits"]
            _pref = "、".join(sorted({h[1][:2] for h in _hits}))
            _dates = sorted({h[0] for h in _hits if h[0]})
            _date_note = f"，日期 {'/'.join(_dates)}" if _dates else ""
            # R296 起 TITLE 指令已列全禁令；只有 R296 后的新命中才提示复查
            if _dates and all(d < _TITLE_BAN_DEPLOYED for d in _dates):
                _guard = ("历史残留（命中日均早于 R296 标题禁令），预防侧已闭环"
                          "——勿再当开放缺口追")
            else:
                _guard = "含 R296 后命中，标题禁令预防侧需复查"
            lines.append(f"  ⚠️ 长文标题命中禁用领词 {len(_hits)}/"
                         f"{len(s['article_titles'])} 篇（{_pref}…{_date_note}）——{_guard}")
        # R130：结尾套路分布（验证 ShuffleBag 轮换均匀性；旧 schema 无字段则不渲染）
        if s["by_ending"]:
            ending_str = " · ".join(f"{k} ×{v}" for k, v in s["by_ending"].most_common(5))
            lines.append(f"  结尾套路分布: {ending_str}")
        # R647：结尾站队提问覆盖率——prompt 明令的红线，此前零观测。
        # 只在有标记的回执上渲染（分母=字段存在的条数），历史行不混入。
        if s["ending_q_marked"]:
            _eq = s["ending_q_yes"]
            _em = s["ending_q_marked"]
            _ep = _eq / _em * 100
            _eflag = "✅ " if _ep >= 80 else ("⚠️ " if _ep >= 50 else "❌ ")
            lines.append(
                f"  {_eflag}结尾站队提问 {_eq}/{_em}（{_ep:.0f}%）："
                f"prompt 要求结尾给一句与本文事件直接相关的问题"
                f"（旧回执无此字段，不计入分母）")
            # R663：★ **自报合规必须有旁证**——用 `final_tail` 独立重算一遍。
            # ★ 为什么必须：`final_preview` 只存**前 200 字**而提问在结尾
            # ⇒ `ending_question=True` 这个布尔值**此前无任何数据能验证**
            # （R647 立的坑的第二层：加了字段，但仍不可见）。
            # R663 落地：**异常优先留存**——main.py 只在"判据与末 120 字
            # 不一致"时落 `tail_conflict`（R647 守卫禁止全量存尾段：
            # 323 篇 × 120 字 = **+60%** 膨胀 ⇒ 守卫是对的，我改了方案）。
            # ⇒ 因此这里的语义是**异常数**，**不是**复核率：
            #    字段缺失（None）= "判据一致、无异常"，**不是失明**。
            _tcn = s.get("tail_conflict_n") or 0
            if _tcn:
                lines.append(
                    f"     ↳ ⚠️ **{_tcn} 条判据与结尾原文不一致**"
                    f"（`tail_conflict` 已留末 120 字原文供核对）")
                for _ts, _flg, _txt in (s.get("tail_conflict_samples") or [])[:3]:
                    lines.append(
                        f"       ↳ {_ts} 字段={_flg}｜原文尾: "
                        f"{_txt[-60:].replace(chr(10), ' ')}")
                lines.append(
                    f"       ↳ 冲突**多半不是字段造假**——而是提问落在"
                    f"倒数第 3-4 行（分段帖常见），末 120 字没覆盖到"
                    f"⇒ 判读以**原文为准**（自报字段不可独信，R612）")
            else:
                lines.append(
                    f"     ↳ ✅ **无自一致性异常**（R663 异常优先留存："
                    f"判据与结尾原文不一致时才留原文，当前 {s['ending_q_marked']} "
                    f"条均一致）—— 注：`final_preview` 只有前 200 字，"
                    f"**看不到结尾**，故此项是「未发现异常」而非「已全面验证」")
        # R668：序号式 AI 腔护栏（★ 与 R649 同级，缩进 8）。
        # ★ 生产基线：长文 23/27（**85%**）以「一、」开头，
        #   **14 篇是完全相同的一句「一、发生了什么」**⇒ 模板化。
        #   根因在 prompt 本身：长文第 3 条原文就要求"小标题分 3~4 段
        #   （**如「一、发生了什么」「二、资金在赌什么」**）"⇒ 模型是照做的。
        # ⚠️ **只报形态、不报因果**：浏览量样本 59 篇且「长文」与「重大事件」**混淆**
        #   （R651：显著≠可行动）⇒ 本行**不声称**影响流量。
        _ordn = s.get("ordinal_n") or 0
        if _ordn:
            _ordy = s.get("ordinal_yes") or 0
            _ordp = _ordy / _ordn * 100
            _oflag = "✅ " if _ordp <= 20 else ("⚠️ " if _ordp <= 50 else "❌ ")
            lines.append(
                f"  {_oflag}长文序号式小标题 {_ordy}/{_ordn}（{_ordp:.0f}%）："
                f"以「一、」序号起手的比例"
                f"（prompt 已禁序号起手与空转标题，改用**自带信息**的实义小标题）")
            # ★ 收敛度比占比更能说明问题：同一句话重复出现 = 模板化
            _ocnt = collections.Counter(s.get("ordinal_first_lines") or [])
            _otop = _ocnt.most_common(1)[0] if _ocnt else (None, 0)
            if _otop[0] and _otop[1] >= 3:
                lines.append(
                    f"     ↳ ⚠️ **同一句开头重复 {_otop[1]} 次**：「{_otop[0]}」"
                    f"（基线：「一、发生了什么」×14）"
                    f"⇒ 换成任何一篇新闻都成立，等于没写")
            lines.append(
                f"     （⚠️ 不可据此断言对浏览量的影响：n=59 且**长文与重大事件混淆**"
                f"，R651「显著≠可行动」。本行只度量**形态**，不度量**效果**）")
        # R649：内容红线合规度。**这三项此前既无代码防线、又无发布后观测**
        # （quality 门只管长度/TITLE/中文量）⇒ 违反与否在任何字段里都看不到。
        # 定位为**度量**不是门：词表启发式必有反例，而长文单通道拒稿= 大概率丢稿
        # （R331）。已知残余误报 1/312（"反面教材引用"模式，词表无解）。
        for _lab, _n, _d in (("破折号≤1", "dash_ok_n", "dash_ok_d"),
                             ("禁喊单", "hype_ok_n", "hype_ok_d"),
                             ("禁操纵归因断言", "consp_ok_n", "consp_ok_d")):
            _dn = s.get(_d) or 0
            if not _dn:
                continue
            _nn = s.get(_n) or 0
            _pp = _nn / _dn * 100
            _fl = ("✅ " if _pp >= 99 else ("⚠️ " if _pp >= 95 else "❌ "))
            lines.append(
                f"  {_fl}{_lab} 合规 {_nn}/{_dn}（{_pp:.1f}%）"
                f"（prompt 红线，词表度量非门；残余误报已知）")
        if s["by_trade_cta_style"]:
            cta_str = " · ".join(f"{k} ×{v}" for k, v in s["by_trade_cta_style"].most_common(5))
            lines.append(f"  实操角度分布: {cta_str}")
        # R288：人设分布 + 近期集中度告警（R287 跨运行预热后的效果监测面）
        if s["by_persona"]:
            persona_str = " · ".join(f"{k} ×{v}" for k, v in s["by_persona"].most_common())
            lines.append(f"  🎭 人设分布: {persona_str}")
            _win = s["persona_seq"][-12:]
            if len(_win) >= 6:
                _top_p, _cnt_p = collections.Counter(_win).most_common(1)[0]
                if _cnt_p * 2 >= len(_win):
                    lines.append(f"  ⚠️ 近 {len(_win)} 帖人设集中: {_top_p} {_cnt_p}/{len(_win)}"
                                 f"——R287 跨运行预热后仍扎堆需排查")
        # R288：热度分分布（门槛校准基线；≥30 = 单币限流高影响放行档）
        if s["impact_scores"]:
            _imps = sorted(s["impact_scores"])
            _med = _imps[len(_imps) // 2]
            _p90 = _imps[int(len(_imps) * 0.9)]
            # ★ R763：门槛只认生产常量（AST 取，不写死）——R731 家族。
            _bypass = _bypass_impact_from_main()
            if _bypass is None:
                lines.append(f"  🔥 热度分: 中位 {_med} · P90 {_p90} · "
                             f"放行档门槛 **?**（main.py 常量解析失败 ⇒ 本列"
                             f"不可信，勿据它判断放行率；修好 main.py 路径即恢复）")
            else:
                _hi = sum(1 for i in _imps if i >= _bypass)
                lines.append(f"  🔥 热度分: 中位 {_med} · P90 {_p90} · "
                             f"≥{_bypass} 放行档 {_hi}/{len(_imps)} 篇")
        # R292：篇幅分布——prompt 宣称"140~200 字"（短讯，R294 对齐后）/500~800（长文）而
        # 质量门实际只卡 60~1200，两者差 20 倍；按体裁分桶报中位/P90/区间命中率，
        # 回答"模型到底写多长"（有字段的行才统计，旧 schema 行不渲染）
        for _genre, _lo, _hi_b in (("短讯", 140, 200), ("长文", 500, 800)):
            _vals = sorted(s["cjk_by_genre"].get(_genre, []))
            if _vals:
                _m = _vals[len(_vals) // 2]
                _p = _vals[int(len(_vals) * 0.9)]
                _in = sum(1 for v in _vals if _lo <= v <= _hi_b)
                lines.append(f"  📏 {_genre}篇幅（{len(_vals)} 篇）: 中位 {_m} 字 · "
                             f"P90 {_p} · {_lo}~{_hi_b} 区间内 {_in}/{len(_vals)}")
        # R293：首段钩子覆盖率（prompt"首两行定生死"条款的度量面；与标题眼钩
        # 同口径，零钩子率=信息流前两行没有点开理由）
        if s["opener_evaluated"]:
            _n = s["opener_evaluated"]
            _hk = " · ".join(f"{k} {v}/{_n}"
                             for k, v in s["opener_hooks"].most_common())
            lines.append(f"  🪝 首段钩子（{_n} 篇）: {_hk}")
        if s["image_tiers"]:
            lines.append(f"  配图层级 {dict(s['image_tiers'])}")
            # R651：**配图层级与新闻源完全混淆，不可当因果读**。
            # 生产实测 312篇：U.Today 贡献 123 篇（39%）但**原图率 0%**，
            #其余源都在 83~96%。于是 `raw=62/天 vs chart=42/天`（p=0.0090）
            # **看起来像配图效应，其实是源效应**——没有任何一个源内部同时有
            # raw 与 chart 的可比样本（交叉表：U.Today 只有 chart=42，
            # CryptoSlate/Decrypt/BlockTempo 的 chart 样本各只有 1 条）。
            # 且 `raw` 已是 `_prefer` 最高优先级（`["raw", ...]`），
            # **不可配置**——它由"该新闻有没有原图"决定。
            # ⇒ 想提浏览量该动的是**源选择**（U.Today 占比），不是配图参数。
            # ⚠️ 分母口径（R611）：必须只在**已发布帖**里数，不能扫全部 rows。
            # rows 含 llm_rejected / run_summary / provider_probe 等非发布记录，
            # 混进来会让分母虚高（实测 180 vs 真实 123）。
            _ut_raw = 0
            _ut_tot = 0
            for _r in rows:
                if not _is_delivered(_r):
                    continue
                if "U.Today" not in str(_r.get("source") or ""):
                    continue
                _ut_tot += 1
                if _r.get("image_tier") == "raw":
                    _ut_raw += 1
            if _ut_tot:
                lines.append(
                    f"     ↳ ⚠️ **不可当因果读**：U.Today {_ut_tot} 篇原图率 "
                    f"{_ut_raw}/{_ut_tot}（{_ut_raw/_ut_tot*100:.0f}%），"
                    f"其余源 83~96% ⇒ raw/chart 差异与源完全混淆；"
                    f"且 raw 已是最高优先级、**不可配置**。"
                    f"要提浏览量应调**源选择**而非配图参数")
        # R173：过期情报注入可见化（有字段的帖才进分母，历史行不混入）
        # R673：原图获得率 —— 回答「自绘占比高是**源文没图**还是**拉取失败**」
        #   （两者处置完全相反，单看 `image_tiers` 无法回答）。
        # ⚠️⚠️ **不主张"原图浏览更高"**—— R673 我曾据p=0.0009 改过优先级，
        #   那是**未控制源**的边际分布：U.Today 原图率**0%**（122 篇全自绘），
        #   其余 8 源 **83~100%** ⇒ **完全混淆**（R651 已判定，见上一段）。
        # ⇒ 本行只报**获得率**这个事实，**不给因果建议**。
        _hrin = s.get("hri_n") or 0
        if _hrin:
            _hriy = s.get("hri_yes") or 0
            lines.append(
                f"  📷 源文自带图 {_hriy}/{_hrin} = {_hriy/_hrin*100:.0f}%"
                f"　⇒ 未自带图的 {_hrin-_hriy} 篇**只能自绘**（**不是缺陷**，无图可拉）"
                f"　·⚠️ **不可据此断言原图更抓眼**（源混淆，见上）")
        n_intel_marked = s["intel_degraded_posts"] + s["intel_fresh_posts"]
        if n_intel_marked:
            flag = " ⚠️" if s["intel_degraded_posts"] else ""
            age_note = ""
            ages = s.get("intel_age_hours") or []
            if ages:
                age_note = f"（陈旧均值 {round(sum(ages)/len(ages), 1)}h / 最长 {round(max(ages), 1)}h）"
            lines.append(
                f"  💡 情报注入{flag}: 新鲜 {s['intel_fresh_posts']} / "
                f"降级(过期) {s['intel_degraded_posts']}{age_note}"
                f"（共 {n_intel_marked} 篇带标记）")
    # R175：退避跳过独立于投递块（可能 0 篇投递时仍有退避轮次）
    if s.get("intel_cooldown_skips"):
        lines.append(
            f"  ⏭️ 情报刷新被失败退避跳过 {s['intel_cooldown_skips']} 轮"
            f"（2h 冷却期内沿用旧情报）")
    # R199：最近成功刷新时刻——对照 12h 过期窗，判断饱和轮是否在喂陈旧情报
    if s.get("last_intel_refresh_ts"):
        lines.append(f"  🔄 最近情报刷新: {str(s['last_intel_refresh_ts'])[:19]}")
    # R333：R127 写侧的 stale_date_refs 此前零出口——有残留时必须可见
    if s.get("stale_date_refs_refreshes"):
        lines.append(
            f"  ⚠️ 情报 guidance 残留过期日期: {s['stale_date_refs_refreshes']} 次刷新命中"
            f"（共 {s['stale_date_refs_hits']} 处，单次最多 {s['stale_date_refs_max']}）"
            f"——模型未完全遵守剔除指令")
    n_rej = sum(s["reject_by_stage"].values())
    if n_rej:
        lines.append(f"- 拦截 {n_rej} 次：阶段 {_top(s['reject_by_stage'])} / 模型 {_top(s['reject_by_provider'])}")
        if s["reject_reasons"]:
            lines.append(f"  高频原因 {_top(s['reject_reasons'], 5)}")
        _perm_live, _perm_retired = _format_permanent_failures(
            s.get("permanent_failures"), s.get("permanent_failures_last"),
            s.get("provider_last_success"))
        # R616：活警与退役簇分两行。退役簇**不删**（安全面：曾发生过永久失败这件事
        # 是事实），但降为ℹ️ 且不再挂"需人工处置"——那会把人引去改一个早已
        # 自愈的配置，浪费的注意力比噪音更贵。
        if _perm_live:
            lines.append(f"  💀 永久失败(24h冷却): {_perm_live}"
                         f"（需人工处置：余额耗尽→充值 / 模型下架→改配置）")
        if _perm_retired:
            lines.append(f"  ℹ️ 永久失败退役簇: {_perm_retired}"
                         f"（无需处置）")
        if s.get("reject_previews"):
            lines.append("  拒稿快照（最近）:")
            for item in s["reject_previews"][-3:]:
                lines.append(
                    f"    [{item.get('stage')}/{item.get('provider')}] "
                    f"finish={item.get('finish_reason') or '?'} "
                    f"{item.get('preview', '')}")
    # R620：通道质量产出——按通过率排序（**不按调用量**）。
    # 排序指标选错是这行的全部理由：openrouter 全史 109 次调用看着"很常用"，
    # 通过率却只有 8%；stepfun-flash 只有 31 次，通过率 55%。按量排会让人
    # 把主力通道当废物，按通过率排才能看出"谁在真的产出"。
    _pq = s.get("provider_quality") or {}
    if _pq:
        _qrows = []
        for _p, _q in _pq.items():
            _tot = _q["ok"] + _q["rej"] + _q["fail"]
            if _tot <= 0:
                continue
            _qrows.append((_p, _q["ok"], _q["rej"], _q["fail"], _tot,
                           _q["ok"] / _tot))
        if _qrows:
            _qrows.sort(key=lambda t: -t[5])
            lines.append(
                "- 通道质量产出（按通过率排序，非调用量）: ")
            for _p, _ok, _rj, _fl, _tot, _rate in _qrows:
                # 低通过率且样本足= 真信号；样本小则标注"样本少"避免过度解读
                _tag = ""
                if _tot < 5:
                    _tag = "（样本少，勿过度解读）"
                elif _rate < 0.25:
                    _tag = " ⚠️ 大量调用但几乎不产出，考虑降权或换默认模型"
                lines.append(
                    f"    {_p}:通过率 {_rate * 100:.0f}% "
                    f"（成功 {_ok} / 拒 {_rj} / 失败 {_fl}，共 {_tot} 次）{_tag}")
    if s["latency_by_provider"]:
        lines.append(f"- 平均延迟(s) {dict(sorted(s['latency_by_provider'].items()))}")
        _disp = _provider_dispatch_order(
            s.get("by_provider"), s.get("reject_by_provider"), s["latency_by_provider"],
            pinned=_priority_pinned_from_main())
        if _disp:
            _segs = [
                f"{p} 发{pub}/拒{rej}" + (f"·{lat}s" if lat is not None else "·延迟?")
                for p, pub, rej, lat in _disp
            ]
            _pinned_now = [p for p, _, _, _ in _disp
                           if p in set(_priority_pinned_from_main())]
            _prio_note = ("置顶优先——用户配置 priority 的通道无视延迟先试，其后按延迟序"
                          if _pinned_now else "按延迟序")
            lines.append(f"- 通道位次（failover 调用顺序，靠前先试；{_prio_note}；"
                         "链尾源只在前序全挂才上场·份额小≠闲置）: " + " › ".join(_segs))
    # R623：池内通道的实际覆盖——**「有key」不等于「会上场」**。
    #
    # 这条补的是 R617 探针的 L4 缺口：探针验的是"默认模型名还活着吗"（端点/
    # 目录可达性），但**完全没有回答"这条通道实际会不会被排序选中"**。生产
    # 实测两者可以彻底脱节：池内 12 站里8 站近30 天零遥测，而它们并非故障、
    # 非熔断、key 也在 workflow 里注入了——只是 `STEPFUN_PRIORITY` 把stepfun
    # 系抬到免费池之上，且 stepfun 系次席成功，于是后位通道永不上场。
    #
    # 为什么必须显式渲染：前面所有通道行都是**「有数据的那些通道」**的画像，
    # 缺失的通道在面板上根本不出现——「全绿」与「7/12 通道从未验证」读起来一样。
    # 呼应 R612「程序在用≠ 人在看」：池在代码里定义了不等于链会用到。
    _pool = _provider_pool_from_main()
    _att = s.get("provider_attempts") or {}
    if _pool:
        _seen = [k for k in _pool if _att.get("Preset-" + k)]
        _never = [k for k in _pool if not _att.get("Preset-" + k)]
        # 分母必须显式：只显"从未被尝试 N 条"会被读成"还有几条在用"之外的孤立
        # 事实，而读者真正要问的是占比——池里到底有多少是未经验证的。
        lines.append(f"- 池内通道覆盖: 有遥测 {len(_seen)}/{len(_pool)}"
                     + (f"（已验证: {' · '.join(_seen)}）" if _seen else ""))
        if _never:
            # ⚠️ 的判据是**窗口内零尝试**——这类通道的正确性从未被任何生产数据
            # 检验，前序通道一挂就会顶上去裸奔（R618 纪律：从未被尝试不是安全信号）。
            #
            # 措辞纪律（R620反面）：这里**只陈述遥测能证实的事实**。
            # 此前草稿写了"key 已注入 workflow 且非熔断状态"——这两句metrics.jsonl
            # 都无法证实（key 在不在 workflow 里、断路器状态如何，都在别处），
            # 而报表写下一句自己证实不了的话，读者会当成已核实的结论。
            # **"是不是没配 key / 有没有被熔断"是处置动作的前提，须由人去对账**
            # （`gh secret list` + campaign_intel 的 _llm_breaker）。
            # R630：**按处置动作分组**——原文案把 8 条一律说成"请对账是否缺key /
            # 被熔断"，而它们的处置动作**完全不同**，混在一行等于没给判据。
            # 生产实测（R623 上线后）：
            #   google          → key 有效、探针已核实目录通过（50 个模型），
            #                       纯排序问题（上轮通道健康时永不上场）
            #   zai/aihubmix/…  → 缺 secret（探针报"未设X"），处置= 补配
            # 而探针结论就在同一个 summarize 里（runs.provider_probe），
            # **已有数据不用，等于把已知事实重新丢给人工对账**。
            # **不在探针名单里⛺若等于 key 有效**——探针对
            # 未登记 AUTH_MODE 的站走「无认证直接请求」，
            # 而部分站的 /models 公开可达 ⇒ 「目录核实通过」
            # 与「主流程拿不到 key」同时成立（生产实测：
            # xkiro / aihubmix / inferera 均未配 secret，但目录可查、
            # 因此不在 unknown_sites 里。如果直接对照两张名单，
            # 会把它们误归为「排序问题」。
            #
            # 所以分组只能作为「已知漏洞的列举」：
            #   第一组 = 探针已定论「缺 key」（处置确定）
            #   第二组 = 探针未报缺 key，**待人工对账**（
            #             可能是「缺 key 但目录公开可查」，
            #             也可能是「key 有效但排序不到」）
            _pp = runs.get("provider_probe") or {}
            _unk = {x.strip() for x in str(_pp.get("unknown_sites") or "").split(",")
                    if x.strip()}
            _needkey, _needcheck = [], []
            for _k in _never:
                (_needkey if _k in _unk else _needcheck).append(_k)
            if _needkey:
                lines.append(f"  ⚠️ 缺 key（探针已定性）{len(_needkey)}/{len(_pool)}: "
                             f"{' · '.join(_needkey)}"
                             f"（处置 = 补配 secret，补配后才有资格被验证）")
            if _needcheck:
                lines.append(f"  ⚠️ 零尝试待对账 {len(_needcheck)}/{len(_pool)}: "
                             f"{' · '.join(_needcheck)}"
                             f"（探针未报缺 key 不等于 key 有效："
                             f"部分站 /models 公开可查，目录核实通过"
                             f"与「主流程拿不到 key」可同时成立；"
                             f"请用 `gh secret list` 对账）")
            lines.append(f"  ⚠️ 从未被尝试合计 {len(_never)}/{len(_pool)}"
                         "：正确性未被生产数据验证，"
                         "前序通道故障时属盲区"
                         "（处置前先看上两行分组）")
    elif _pool == [] and (s.get("provider_attempts") or s.get("by_provider")
                          or s.get("reject_by_provider")):
        # 空池只有一种成因：main.py 解析失败（语法错误 / 找不到 extra_keys）。
        # 此时**必须响亮报失明**——静默跳过这行等于让"代码损坏"伪装成"全绿"，
        # 而 R617 探针的判据是"语法错误要响亮失败，空池会让全通过"（同型）。
        #
        # 守卫用 provider_attempts / reject_by_provider，**不能用 by_provider**：
        # 后者只统计投递成功，纯拒稿轮次下它是空 Counter，于是"有通道活动但没
        # 成功"这个最需要报失明的场景反而静默了——生产实测拒稿占拒单遥测的主体
        # （quality/numbers/transport 全走llm_rejected），一旦某轮全是拒稿，
        # 空池就会被吞掉。这与 R617「沉默不是通过」同型，是**覆盖不到的一种形态**。
        lines.append("  ⚠️ 池内通道覆盖未知（AST 解析 main.py 的 extra_keys 失败）"
                     "——面板对'哪些通道从未被尝试'已失明，不要读作全部覆盖")
    if s["tokens_by_provider"]:
        lines.append(f"- token 消耗 {dict(sorted(s['tokens_by_provider'].items()))}")
    if s["errors"]:
        # R624：错误串全史计数补新鲜度分级。
        #
        # 为什么必须分级（生产实测四类几乎全是陈迹）：
        #   404 僵尸名 20 次，末次 09-08（24 天前）—— R263 早已闭环
        #   超时23 次，末次 09-21（11 天前）
        #   空内容     24 次，末次 09-22（10 天前）
        #   b.ai 余额  11 次，末次 09-29（3.2 天前）—— **仍活**
        # 原渲染把它们并排成 `错误串 [(404, 20), (超时, 23), ...]`，四个数字
        # 读起来像"当前系统有 78 个问题"，而**陈迹与活警同貌**。
        #
        # 分级判据沿用 R613/R614 的**按根因性质分级**（不是一刀切降级）：
        #   - 陈迹（末次 > 24h）→ ℹ️，**不删数据**（安全面告警：发生过是事实，
        #     消失即"看不到就以为没发生"），只是不再占用告警视觉预算；
        #   - 活警（≤24h）→ ⚠️ 保留；
        #   - **未知（无 ts / 解析失败）→ 按活警处理，不降级**。判据同_fresh：
        #     把未知态报成陈迹会藏起一个可能正在发生的问题。
        _e_now = s.get("ts_max")
        _e_last = s.get("error_last") or {}
        _live, _stale, _unknown = [], [], []
        for _k, _v in _top(s["errors"], 5):
            _t = _e_last.get(_k)
            _h = None
            if _t and _e_now:
                try:
                    _a = datetime.fromisoformat(str(_t).replace("Z", "+00:00"))
                    _b = datetime.fromisoformat(str(_e_now).replace("Z", "+00:00"))
                    if _a.tzinfo is None:
                        _a = _a.replace(tzinfo=timezone.utc)
                    if _b.tzinfo is None:
                        _b = _b.replace(tzinfo=timezone.utc)
                    _h = max(0.0, (_b - _a).total_seconds() / 3600.0)
                except (TypeError, ValueError):
                    _h = None
            if _h is None:
                _unknown.append((_k, _v, _t))
            elif _h <= 24:
                _live.append((_k, _v, _h))
            else:
                _stale.append((_k, _v, _h))
        if _live:
            lines.append("- 错误串·活警（末次≤24h，仍在发生）: "
                         + " · ".join(f"{k} ×{v}（{h:.0f}h 前）" for k, v, h in _live))
        if _unknown:
            lines.append(f"- 错误串·活跃度未知（无时间戳，按活警处理）: "
                         + " · ".join(f"{k} ×{v}" for k, v, _t in _unknown))
        if _stale:
            # 陈迹**只降级不消失**（R614）：注入/模型下架这类安全面告警，消失即
            # "看不到就以为没发生"。措辞带末次时刻让读者自行判断是否真绝迹。
            lines.append("- ℹ️ 错误串·陈迹（全史累计，末次 >24h，无新发生）: "
                         + " · ".join(f"{k} ×{v}（末次 {h:.0f}h 前）"
                                      for k, v, h in _stale))
    return "\n".join(lines)


def filter_days(rows, days):
    """R109：时间窗过滤（--days N）——遥测按 ~85 行/天积累，全量口径会日益
    稀释近期信号（成功率/漏斗混入数天前的防御前历史）。保留 ts 在最近 N 天的行；
    无 ts 的行丢弃（严格"近期视图"语义——生产行恒有 ts，缺 ts 只出现在手搓夹具）。
    days 非正数或解析失败返回 None（不过滤，由调用方保持全量）。"""
    if days is None:
        return None
    try:
        days = float(days)
    except (TypeError, ValueError):
        return None
    if days <= 0:
        return None
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    kept = []
    for r in rows:
        raw = r.get("ts")
        if not isinstance(raw, str):
            continue
        # R8：不能拿 ISO 串直接比大小。`append_metrics` 写的是 +00:00，但历史/手写行
        # 可能是 Z 结尾（'Z' > '+'，字典序恒大于任何 +00:00 行）或别的偏移量——
        # 前者会让陈旧行永远被判"在窗口内"。按真实时间解析，解析失败的行丢弃
        # （与"缺 ts 即丢弃"的严格近期视图语义一致）。
        try:
            ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if ts >= cutoff:
            kept.append(r)
    return kept


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    days = None
    if "--days" in argv:
        i = argv.index("--days")
        if i + 1 < len(argv):
            days = argv[i + 1]
        else:
            print("--days 需要一个数字参数，例: --days 2", file=sys.stderr)
            return 2
    paths = [a for a in argv if not a.startswith("-")
             and a != str(days)]
    path = paths[0] if paths else DEFAULT_PATH
    if not os.path.exists(path):
        print(f"遥测文件尚不存在: {path}（有过投递/拦截后自动产生）", file=sys.stderr)
        return 2
    try:
        rows, bad = load_rows(path)
    except OSError as e:
        # 目录/权限等打不开的情况：给人话，不抛 traceback（定时任务日志里全是堆栈最烦人）
        print(f"无法读取遥测文件 {path}: {e}", file=sys.stderr)
        return 2
    if bad:
        print(f"跳过坏行 {bad} 行（不影响其余统计）", file=sys.stderr)
    filtered = filter_days(rows, days)
    if filtered is not None:
        rows = filtered
        print(f"时间窗过滤: 仅统计最近 {days} 天（{len(rows)} 行）", file=sys.stderr)
    s = summarize(rows)
    if as_json:
        doc = dict(s)
        doc["funnel"] = funnel(rows)
        doc["quality_scan"] = quality_scan(rows)
        print(json.dumps(doc, ensure_ascii=False, indent=2, default=str))
    else:
        print(render_text(s, rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
