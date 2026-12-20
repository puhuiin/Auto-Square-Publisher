#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""★★ R814：活动提及判据词表（**全仓唯一一份实现**）。

为什么拆出独立模块：`main.py`（发布时计算 `campaign_mention` 遥测）与
`scripts/metrics_report.py`（日报⑥雷达）原先各有一份判据——报表侧只能读发布时
写死的标记，于是每次词表升级（R774/R787/R801/R805）都会让雷达被**旧行**压低约
24h：R805 生产实证，真实提及率 ~90%，面板却报 70%（3 篇 False 是 R805 部署前
的旧标记，用新词表复算全部命中）。`$cashtag`/活动提及是返佣生命线雷达，
不能被词表升级拖累一天。

口径只有一份实现（R731 纪律）：两侧都 `from campaign_vocab import ...`。
本模块**零副作用**（只 import re），可被脚本/测试/主模块安全 import。
"""
import re

# 判据词表：正文（去标签后）出现任一形态即算「提及当期活动」。
# 形态全部来自生产实测（注释里的日期是实证出处），不 Provisions 未观测变体。
CAMPAIGN_MENTION_RE = re.compile(
    r"锦标赛|竞赛|競賽|錦標賽|交易大賽|交易大赛|交易賽事|交易赛事"
    r"|交易赛|交易賽|大赛|大賽|contest|tournament"
    # R774：英文战役提法形态——实测英文帖不提 tournament/contest 这些词，
    # 而是用**产品名/奖励机制**指代活动（tail_conflict 留存的结尾原文实录：
    # "prize pools are still live for active traders"、"new zero-fee RWUSD
    # trading pairs are live to practice on"、"Trading Tournament Season 6 FF
    # for practice rewards"）⇒ 旧正则下英文帖 mention 恒为 False（R766/R768
    # 同族：判据只覆盖一种语种的真实形态）。
    # ⚠️ 精度取舍（已知）："154,000 USDD total reward pool" 这类**非本期活动**
    # 的奖励池会误报——该字段是趋势度量不是门，误报率 ~1/12 可接受；
    # 若未来要当门用，须改为「奖励池 + 币安/官方语境」的双条件。
    r"|write\s*2\s*earn|write to earn|prize pool|reward pool"
    r"|zero[- ]fee|season [0-9]|S[0-9](?:/S[0-9])?"
    r"|bStocks|TraFi|P2P anniversary|LoL (?:worlds|championship)"
    r"|trading (?:tournament|championship|competition|event|race)"
    # ★★ R787：**中文写法的 Write2Earn**（写2赚/寫2賺）——R774 补英文形态时
    #   漏了中文形态（R615/R611 同族：一侧修了另一侧没对齐，只不过这次是
    #   「英中两侧」而非「两个分支」）。生产实证（R784 全文遥测首篇复盘）：
    #   10-19 04:24 帖正文「想边看边练手的，去**写2赚**评论区互动拿奖励就行」
    #   ——通篇在讲当期活动机制，campaign_mention 却判 False（该帖无锦标赛/
    #   竞赛字样，唯一的活动指代就是写2赚）。中文帖占产出 ~70%，这个漏检
    #   让「正文活动提及率」对一类真实提及系统性低估。
    r"|写\s*2\s*[赚賺]|寫\s*2\s*[赚賺]"
    # ★★ R805：新话术「Community Voice / 评论互动领奖励」——R774/R787/R801 同族
    #   第四次（判据词表总是落后模型的新提法）。生产实证（10-20 中文窗口）：
    #   3 篇 campaign_mention=False 的帖正文其实都提了活动——
    #     「去廣場評論互動領獎勵比瞎操作穩」
    #     「參加 Community Voice 評論互動拿獎勵」
    #     「去币安广场 Community Voice 投个票,领点奖励」
    #   ⇒ 中文提及率被系统性低估，日报把「中文 100%」报成 zh-TW 1/3。
    #   精度取舍同 R774：这是趋势度量不是门，个别误报可接受。
    r"|community\s*voice"
    r"|评论互动|評論互動"
    r"|(?:广场|廣場)[^。！？\n]{0,16}(?:投[^。！？\n]{0,3}票|评论|評論|互动|互動)"
    r"[^。！？\n]{0,16}(?:奖励|獎勵)"
    # ★★ R828：**第 5 次词表补漏**——英文帖用 `trading challenge` 指代当期活动。
    #   生产实证（10-20 19:43 英文夜窗，全文遥测）：正文原句
    #   「If you're trading alts this week, join **Binance Square's current trading
    #   challenge** for a shot at bonus rewards while you wait for confirmation.」
    #   ——这是标准的活动导流句，但旧词表只有 tournament/championship/competition/
    #   event/race，没有 challenge ⇒ 判 False，把一篇**真提了活动**的帖算进"真漏"，
    #   直接把英文夜窗真漏率从 9/23 抬到 10/23。
    #   ⚠️ 判据要窄：裸 `challenge` 会误伤「price challenge/technical challenge」
    #   这类行情措辞，故只收 `trading challenge` 与 `challenge` 紧邻活动语境的形态。
    r"|trading\s+challenge"
    r"|challenge[^.!?\n]{0,24}(?:reward|prize|bonus|earn)"
    r"|(?:join|enter|take part in)[^.!?\n]{0,20}challenge"
    # ★★ R830：**第 6 次词表补漏**——当期活动的**入口名**换了一茬：Season 7/8
    #   之外还多了四个模型真在用的入口，而旧词表只认 tournament/season/challenge。
    #   生产实证（近 40 篇我们自己的帖，正则实测频次）：`Binance Pick` ×4、
    #   `Qafila 2026` ×2、`RWUSD`（以"练手场地"出现）、`$FF vouchers`。
    #   注：`Alpha DNA 交易竞赛` 已被 `交易竞赛`/`競賽` 兜住，故不收裸 `Alpha DNA`。
    #   ⚠️ 一律**窄形态**（产品全名/固定专名），不收裸 pick / 裸 reward / 裸 ff。
    r"|binance\s+pick|qafila|word\s*of\s*the\s*day|rwusd|ff\s*voucher"
    # ★★ R831：**第 7 次补漏，这次是拼写错误**——R774 写进去的是 `TraFi`（少一个 d），
    #   而模型真在写的是 `TradFi USDS-Margined 永续合约`（把 TradFi 当练手场地），
    #   `trafi` 匹配不到 `TradFi` ⇒ 又是一条静默假阴性。
    #   生产实证（10-23 前后 40 篇，正则实测）：`TradFi USDS-Margined` ×1、
    #   `Binance Starter Carnival` / `新手嘉年华`（新一期的活动入口名）。
    #   ⚠️ 保留 `TraFi` 不删（历史帖/别处可能真写过这个拼法），两种都收。
    r"|trad?fi|starter\s+carnival|新手嘉年华|新手嘉年華"
    # ★★ R841：**第 8 次补漏**——当期活动名换成「**万圣节南瓜狂欢 / Halloween**」，
    #   而词表里既没有「万圣节/萬聖節/Halloween」，也没有中文分支实际在用的
    #   「**交易活动/交易活動**」（旧表只有「交易赛/交易賽/大赛」，那是**上一期**的写法）。
    #   证据（用户 10-27 粘贴的**已发布**正文，逐条探针）：7/19 漏——
    #     「想去参加币安**万圣节交易活动**」→ 漏 ｜ 「**萬聖節**活動剩不到一週」→ 漏
    #     「**Halloween** trading carnival lets you practice」→ 漏
    #     「顺便去**万圣节交易活动**练手」→ 漏
    #   而「万圣节交易**赛**」命中（靠旧表的「交易赛」兜住）⇒ 漏的正是**新活动名与新措辞**。
    #   ⚠️ 精度取舍同 R774/R805：这是**趋势度量不是门**；「交易活动」可能出现在
    #   「交易活动频繁」这类泛化语境里（误报面已知、可接受）。不收裸「活动」——
    #   太泛（「市场活动」「链上活动」都会命中）。
    r"|万圣节|萬聖節|halloween|交易活动|交易活動"
    # ★★ R842：**第 9 次补漏**——当期活动名是「**$AXIS Alpha 交易竞赛**」（Binance
    #   Alpha 系列的代币交易竞赛），模型在正文里写成 `AXIS Alpha comp/contest/
    #   competition/竞赛`，而旧表只认 `trading (tournament|championship|competition|
    #   event|race)`——「**Alpha + 活动名词**」这一层完全没覆盖（`trading comp`
    #   也漏，`comp` 不是 `competition`）。
    #   ★ 证据①（**实测词频**，AXIS 情报窗口 10-26T13:20~10-27T01:40 的 29 篇
    #     我们自己的已发布帖）：`AXIS Alpha`（专名）**19/29** ｜ `Alpha…contest` 7 ｜
    #     中文`竞赛` 5 ｜ `Alpha…comp` 3 ｜ `Alpha…competition` 2 ｜
    #     裸 `tournament` / 裸 `carnival` **0 篇**（⇒ 不为没观测到的形态加词）。
    #   ★ 证据②（**来源**已查清，不是模型编的）：intel 历史逐版扫描
    #     （`/commits?path=campaign_intel.json` + 逐版取 blob），只有两版出现过
    #     AXIS，其中 10-26T13:45 那版 strategy_guidance 原文是
    #     「今日最紧迫的为今日截止的 **$AXIS Alpha交易竞赛**」，同版
    #     `incentivized_tokens` 含 `$AXIS`——而 AXIS 帖的时间跨
    #     （10-26T13:25 → 10-27T00:31）与之**完全对齐**。
    #   ⇒ 后果：旧表把 **4 篇真提了活动的帖**判成「真漏」，把 10-26 夜窗真漏率
    #     从真值 **8/22(36%)** 虚高成 **12/22(55%)**，直接触发判定① 的相对红线
    #     （虚报 +22pp）——**差点按一个假数回滚**。
    #   ⚠️ 精度取舍（三条都是实测反例换来的）：
    #     ① **不收裸 `alpha`**——alpha=超额收益，是行情高频词；必须与活动名词紧邻。
    #     ② **不收裸 `comp`**（`comp` 从不在表里，本轮也不加）。
    #     ③ ⚠️⚠️ **更正一处随口断言（本轮自己先写错、被测试咬住）**：R842 初稿注释写
    #        「不收裸 `contest/competition`」——**是错的**：`contest|tournament` 从
    #        R774 起就在表里（裸词，见上文第一段），`competition` 只在 `trading `
    #        后才算。后果是一条**既有**误报面：`#QNT TradingContest` 这类**畸形
    #        标签**（标签内混空格），`strip_tags` 只吃掉 `#QNT`、把 `TradingContest`
    #        留在正文 ⇒ 命中裸 `contest` ⇒ **保底标签替正文背了提及率**（R291 同族）。
    #        这不是 R842 引入的，修它要动 `strip_tags`（＝动口径），须单开一轮并先
    #        写预注册判据；本轮只在测试里**锁住现状**（见
    #        `TestR842AlphaVocab::test_known_pre_existing_false_positive_face`）。
    r"|axis\s+alpha"
    r"|alpha\s+(?:trading\s+)?(?:comp|contest|competition|tournament|race|event|carnival)"
    r"|alpha\s*[（(]?\s*(?:交易)?(?:竞赛|競賽|活动|活動)"
    # ★★ R849：**第 10 次补漏**——当期活动的**奖励计划叫法**（`USD1` / `WLFI`）没进表。
    #   取证（10-30 英文夜窗）：**11 篇被判"未提及"的帖里有 6 篇正文明写着**
    #     `…USD1 holder rewards.  Are you holding $BTC through this…`
    #     `…USD1 WLFI pool  …` / `…rewards entry. Official route only…`
    #   而 `usd1`/`wlfi` **不在表里** ⇒ 真漏率被虚报成 11/13 = 85%（真值 **5/13 = 38%**，
    #   与基线 15/45 = 33% 同一水平）⇒ **又一次"词表停在上一期措辞"**（R841/R842 同族）。
    #   ⚠️ **窄形态**（延续 R830/R842 纪律）：`usd1`/`wlfi` **只有在与奖励/活动类名词
    #     相邻时**才算——否则 "$WLFI 现价" 这种**单纯行情提及**会被误判成活动提及
    #     （那是主题标的，不是活动入口，正是 R842 注释里说过的陷阱）。
    r"|(?:usd1|wlfi)[^.!?\n]{0,40}(?:reward|rewards|holder|bonus|prize|yield|pool|campaign|活动|奖励|奖池)"
    r"|(?:reward|rewards|holder|bonus|prize|yield|pool|campaign|活动|奖励|奖池)[^.!?\n]{0,40}(?:usd1|wlfi)"
    # ⚠️ `hold` **不能**放进上面两张通用表：实测会误中「I hold some USD1 in my wallet」✗
    #   ⇒ 改成**方向特定**的形态（生产原句是「the **USD1 hold** campaign」）：
    #   `usd1` **后面紧跟** hold/holding 才算，「hold USD1」这种持仓叙述不算 ✓。
    r"|usd1\s+hold(?:ing)?"
    r"|\busd1\s+wlfi\b|\bwlfi\s+usd1\b"
    # ★★ R860：**第 11 次补漏**——当期活动名又换代，词表停在上一版。
    #   取证（2026-11-06 只读诊断，一句话即可复现）：
    #     `mention_in_text("Join the Spot Taker Program before Nov 9.")` ⇒ **False**
    #   表里有 Tournament / Halloween / bStocks / TradFi，却**没有 Spot Taker / Pumpkin**。
    #   ⇒ 写得没错的帖被判「未提及」：11-06 英文夜窗 **10/10 全是假漏**
    #     （那 10 篇正文里明写着 `Spot Taker Program` / `Spot Taker`）。
    # ⚠️ **本轮影响面比前几次大**：R850 的守卫式重试「触发 A」用的就是这个判据
    #   ⇒ 假阴性会**对已经提了活动的帖反复重试**（白烧 LLM 调用、还可能把好稿改坏）。
    #   （这也是"检测器过期 → 反馈环按假信号动作"的又一例：R842 注释里
    #    "$AXIS 差点按假数回滚" 是同一个教训的上一集。）
    # ⚠️ 窄形态（延续 R830/R842/R849 纪律）：只收**活动专名/入口名**。
    #   · 收 `spot taker`（=当期入口名 `Spot Taker Program`）；
    #   · 收 `pumpkin`（=`Halloween Pumpkin Frenzy`，专名、无泛化歧义）；
    #   · **不收裸 `predict`**：它同时是行情高频动词（"analysts predict…"），
    #     而本正则 IGNORECASE ⇒ 收进去等于每年误报一片（宁漏不误报）。
    r"|spot\s+taker|pumpkin"
    # ★★ R863：**第 12 次补漏** —— 活动又换代（实测 R861 上线后 11-12/13 的"真漏"里
    #   **18/21 篇明写着 `Lite Loan`**，而 `mention_in_text("...Lite Loan 50% fee discount...")`
    #   ⇒ **False** ✗ ⇒ 那条"① 升 21pp ⇒ 回滚"的判定是**假象**，真漏约 3/41 ≈ 7%）。
    #   ⚠️ **这条已经第 12 次了** ⇒ 根因是"活动按周换代、词表靠人记" ✗
    #   ⇒ 后续应加一条**自动对账**（拿 `campaign_intel` 的活动名去查词表覆盖率），别等判据报警。
    #   本轮收录的**当期入口/产品名**（窄形态，延续纪律）：
    #     `lite loan`（借贷优惠活动）｜`usds-margined` / `usds-m`（永续合约）｜
    #     `megadrop`（空投活动）｜`binance academy`（学院 Quiz 活动）｜
    #     `stocks (trading )?(competition|contest)`（Stocks 竞赛）
    #   ⚠️ 不收裸 `stocks`（=股票，行情高频词）、不收裸 `collect`（=collect fees）。
    r"|lite\s+loan|(?:usds|usdⓈ)[\s-]?m(?:argined)?"
    r"|megadrop|binance\s+academy"
    r"|stocks\s+(?:trading\s+)?(?:competition|contest)"
    # ★★ R874：**第 13 次补漏** —— 当期活动换成「Button Game / Black Friday /
    #   Community Appreciation Campaign + HYPEUSDC·TRXUSDC 新永续 + PREDICT 新币」。
    #   取证（2026-11-21 只读诊断，两处互证）：
    #     ① 情报原文：11-16T15:06Z 版 strategy_guidance 点名「HYPEUSDC、TRXUSDC
    #       永续合约及 PREDICT 新币…Binance Community Appreciation Campaign、
    #       Button Game」；11-17T07:24Z 版点名「HYPE、TRX 期货合约及临近
    #       Black Friday 节点的系列活动」（active_tags 含 #BlackFriday）。
    #     ② 已发布正文：11-15~18 英文夜窗被判「真漏」的 14 篇里 **12 篇明写这些
    #       入口**（"Binance Button Game or stock trading comp"、"new PREDICT
    #       listing"、"Official perps for HYPEUSDC and TRXUSDC are live"、
    #       "Black Friday promos"、"The HYPE futures launch"）。
    #   ⇒ 后果：① 真漏率被虚报成 14/63 = 22.2%（真值 **2/63 = 3.2%**），
    #     直接把判定⑨（R861 减权，此前 3 对窗全通过 + R867 统计检验过）与
    #     判定⑩（R865 套话重写）双双报成「回滚」——**又一次差点按假数回滚**
    #     （R842/R863 同族，这是第三集）。
    #   ⚠️ 窄形态（延续 R830/R842/R849/R860 纪律）：
    #     · 只收活动专名（button game / black friday / community appreciation）；
    #     · `comp` 仍**不收裸词**（R842 决策不变），只收 `trading comp`；
    #     · `predict` 仍**不收裸词**（行情高频动词），只收 `predict listing(s)`；
    #     · HYPE/TRX 是行情高频标的 ⇒ 必须与「新上线/官方 + 合约类名词」或
    #       「futures/perps + campaign/competition/rules/launch」同现才算。
    #   误报面实测：无活动可用的已发布帖 35 篇里 **0 命中**；全量命中上下文
    #   逐条人工核过，均为真实活动导流句。
    r"|button\s+game|black\s+friday|community\s+appreciation"
    # ★★ R928：**第 14 次补漏**——当期活动是「Zero Gas Fees on Binance Wallet Gacha」
    #   +「Monad 上线 / Season 14 现货联赛」。证据（12-06 线上件，近 60 篇有全文的
    #   已发布帖）：正文活动提及 **40/60 = 67%**，而 20 篇"未提及"里 **13 篇其实提了活动**
    #   ⇒ 真实提及率约 **88%**，被词表低估了 21 个百分点。逐条原句：
    #     「顺手把 **Binance Wallet 零 Gas Gacha** 的规则看一眼」
    #     「想验证自己判断和手速，**Binance Wallet 那个零 Gas Gacha** 限时还开着」
    #     「去研究下 **Monad** 新币上线和 240 万奖池的**现货联赛**玩法」
    #     「先去看 **Zero Gas Fees** 那档限时活动，零成本参与比乱开单强」
    #   ★ 来源已核实：当期情报 strategy_guidance 原文即
    #     「Limited Time 的 **Zero Gas Fees on Binance Wallet Gacha**」+「**Monad** 上线」，
    #     帖子写法忠实于情报 ⇒ 是词表落后，不是模型跑偏。
    #   ★ 为什么 R864 的对账没挡住：对账**报对了**
    #     （`uncovered_activity_terms` 输出里就有 "Zero Gas Fees on Binance Wallet Gacha"），
    #     但它只写进**日报**，而日报投递到钉钉——钉钉 token 自 10-10 起失效
    #     ⇒ 这条告警一直在生成、从未送达。R928b 把它同时放进指标面板。
    #   ⚠️ 窄形态（延续 R830/R842/R849 纪律）：
    #     · `Gacha` 是活动专名（币安抽奖活动的固定名），行情语境不出现 ⇒ 可收；
    #     · `零 Gas / Zero Gas` 必须与「活动/窗口/参与/Gacha/Fees」相邻——
    #       「零 Gas 费用」本身可能是行情/技术描述；
    #     · `联赛` 单独太泛（体育/电竞），只收「现货联赛 / 交易联赛 / 现貨聯賽」；
    #     · `Monad` 是链名，行情帖会讲它 ⇒ 只收「Monad + 上线/联赛/奖池/活动」同现。
    r"|gacha"
    r"|(?:zero|零)\s*gas\s*(?:fees)?[^.!?\n]{0,16}(?:活动|窗口|参与|gacha|fees|event|wallet|钱包)"
    r"|(?:活动|窗口|参与|钱包|wallet)[^.!?\n]{0,16}(?:zero|零)\s*gas"
    r"|现货联赛|现貨聯賽|交易联赛|交易聯賽|spot\s+(?:trading\s+)?league"
    r"|monad[^.!?\n]{0,24}(?:上线|上線|联赛|聯賽|奖池|獎池|活动|活動|listing|launch|league|pool)"
    r"|trading\s+comp\b"
    r"|predict\s+(?:listings?|token|coin|新币)"
    r"|hypeusdc|trxusdc"
    r"|(?:new|official)[^.!?\n]{0,20}(?:hype|trx)[^.!?\n]{0,24}"
    r"(?:perps|perpetuals|futures|listings?|pairs|competition|campaign)"
    r"|(?:hype|trx)\s+(?:futures|perps|perpetuals)\s+(?:campaign|competition|rules|launch)"
    # ★★ R976：**第 15 次补漏** —— 当期活动是「年末入金 / 买币瓜分 20,000 USDC」+
    #   「Year-End Exclusive」+「BALLER SQUAD / Binance Treats / 圣诞奖励」。
    #   取证（12-18~12-19 已发帖：43 篇 campaign_mention=False 里 **21 篇正文真写着活动**）：
    #     「年末那档充值或买币瓜分 20,000 USDC 代币券的活动还在跑」
    #     「年終瓜分 2 萬 USDC 憑證那檔」｜「年末入金領 USDC 券那檔還在跑」
    #     「順手解個 Binance Treats 合約任務」｜「去 BALLER SQUAD 预测下走势,顺便拿点圣诞奖励」
    #     「順手拿幣安年終零費活動獎勵」
    #   ⇒ 中文提及率被词表压低（12-18 只有 13/36=36%），不是模型真漏。
    #   ⚠️ 窄形态（延续 R830/R842/R849/R860/R874/R928 纪律）：
    #     · `年末/年底/年终/年終` 必须与活动语境词同现（≤20 字内）——
    #       单看「年底行情」「年底前」会误伤；
    #     · `USDC` 后接「券/瓜分/奖池/抵用券」等才算（USDC 是行情高频词）；
    #     · `圣诞/聖誕/christmas` 要接奖励/活动类词；
    #     · `Year-End Exclusive / Binance Exclusive / BALLER SQUAD / Binance Treats` 是活动专名。
    r"|year[- ]?end\s+exclusive|binance\s+exclusive|baller\s+squad|binance\s+treats"
    r"|(?:年末|年底|年终|年終)[^。！？\n]{0,20}"
    r"(?:活动|活動|充值|入金|买币|買幣|存款|瓜分|券|獎池|奖池|獎勵|奖励|清单|清單|usdc)"
    r"|usdc[^。！？\n]{0,10}(?:瓜分|券池|券|獎池|奖池|代幣券|代币券|抵用券|憑證)"
    r"|(?:圣诞|聖誕|christmas)[^。！？\n]{0,8}(?:奖励|獎勵|活动|活動|预测|預測|抽獎|抽奖)",
    re.IGNORECASE)

# 标签形态：注入的 #TradingTournament / #Write2Earn 含 contest/tournament 字样，
# 不先去标签再判会让「活动提及」每帖恒真（把保底标签当活动提及，R291 同族）。
_TAG_RE = re.compile(r"#[^\s#]+")


def strip_tags(text: str) -> str:
    """去掉 #标签 再判正文（判据语义的一部分，两边必须同一份）。"""
    return _TAG_RE.sub(" ", str(text or ""))


def mention_in_text(text) -> "bool | None":
    """正文是否提及当期活动。

    返回 None = 空文本/非字符串（「未知」不是 False，遥测纪律 12）。
    两边调用点必须一致：main.py 发布时写遥测、metrics_report 面板重算。
    """
    if not isinstance(text, str) or not text.strip():
        return None
    return bool(CAMPAIGN_MENTION_RE.search(strip_tags(text)))


# ★★★ R864：**词表覆盖对账** —— 治"活动按周换代、词表靠人记"这个**第 12 次**故障的根。
#   事故回顾：词表过期一次，就同时制造三类假信号 ——
#     ① 判据① 的假"回滚"（R863）｜ R850 的**假重试**（对已提活动的帖反复重写）｜
#     ⑨ 的假"回滚"（差点把有效的减权回滚掉，11-14 那次）✗
#   做法：从**当期情报正文**（`campaign_intel.strategy_guidance`）里切出"像活动名"的片段，
#     逐个丢进 `mention_in_text` ⇒ **一个都没命中的片段就是词表缺口** ⇒ 日报里报一行。
#   ⚠️ 这是**启发式**（切段 + 活动类关键词），不是NLP ⇒ 只用来"提示人工看一眼"，**不当门**：
#     它报出来的东西可能是行情词（如"新USDⓈ-Margined合约"里的"合约"）⇒ 读的人自行判断 ✓。
_ACTIVITY_HINT = re.compile(
    r"活动|活動|竞赛|競賽|大赛|大賽|赛事|賽事|任务|任務|空投|奖励|獎勵|奖池|獎池|"
    r"合约|合約|标的|標的|计划|計劃|补贴|補貼|优惠|優惠|返佣|"
    r"contest|competition|tournament|event|programme|program|campaign|reward|loan|"
    r"megadrop|airdrop|challenge|quiz|carnival",
    re.IGNORECASE,
)
_SPLIT = re.compile(r"[、，,。；;：:/\|（）()\[\]【】\n]+")

# ★★★ R874b：**对账的结构性盲区**（第 13 次故障为什么没被 R864 报出来）。
#   实证：11-16 那版 guidance 里明写 Button Game / HYPEUSDC / PREDICT，
#   而 `uncovered_activity_terms` 返回 **[]** ✗。逐段复盘原因：
#     · 「同时结合Binance Community Appreciation Campaign」长 40 字符
#       ⇒ 被 2~24 的长度上限**整段丢弃**；
#     · 「Button Game等 ongoing 活动设计互动向内容」长 28 ⇒ 同样被丢弃；
#     · 含「当前」的段被 _META 剔掉（合理），但新专名恰好长在这些段里。
#   ⇒ 段级启发式抓不到「长段里的新专名」，而这正是活动换代的主要形态。
#   补法（仍是启发式、仍**不当门**）：另抽**拉丁字母专名短语**逐个过词表。
#   噪声控制（实测校准）：只收「≥2 个词」或「全大写且 ≥5 字符」的短语
#   ⇒ HYPEUSDC(8)/TRXUSDC(7)/PREDICT(7) 收，裸 HYPE(4)/TRX(3) 不收；
#   全由通用词组成的短语（BinanceSquare / ongoing / Write2Earn）不收。
_LATIN_PHRASE = re.compile(
    r"[A-Za-z][A-Za-z0-9\u24c8&.\-]*(?:[ \t]+[A-Za-z][A-Za-z0-9\u24c8&.\-]*)*")
_GENERIC_LATIN = frozenset("""
    binance binancesquare square ongoing write2earn write earn usdt usdc usd usds
    btc eth bnb sol spot futures future perps perpetual perpetuals trading trade
    campaign program programme event contest competition tournament reward rewards
    new live the a an and or for of to in on plus also join check official free
    quiz loan lite megadrop academy stocks stock
    limited time
""".split())


def _uncovered_latin_names(guidance) -> "list":
    """R874b：情报里**词表命中不了的拉丁专名**（长段也能抓到）。"""
    out, seen = [], set()
    for mt in _LATIN_PHRASE.finditer(guidance):
        s = mt.group(0).strip(" .-&")
        if not (3 <= len(s) <= 48) or s in seen:
            continue
        words = s.split()
        # 噪声控制：单词短语必须是全大写专名（HYPEUSDC/PREDICT），
        # 否则 BinanceSquare / Affiliate / ongoing 这类会刷屏。
        if len(words) == 1 and not (s.isupper() and len(s) >= 5):
            continue
        if all(w.lower().strip("&.-") in _GENERIC_LATIN for w in words):
            continue
        if mention_in_text(s) is True:
            continue
        seen.add(s)
        out.append(s)
    return out


def uncovered_activity_terms(guidance) -> "list":
    """★ R864：返回**情报里像活动名、但词表命中不了**的片段（供日报"对账"一行）。

    · 空/非字符串 ⇒ `[]`（未知不是缺口 ✓）；
    · 只报**含活动类关键词**且长度 2~24 的片段（切段过长短都不可靠）；
    · ⚠️ **已知局限（别当完整解）**：判定是"**整段**是否命中" ⇒ 若段内夹着词表已有的通用词
      （如「参加 FooBar 交易竞赛」里的"竞赛"）⇒ 整段命中 ⇒ **段内的新专名抓不到** ✗。
      它可靠覆盖的是"**整段一个都不命中**"那一类（`Lite Loan 五折优惠` / `新USDⓈ-Margined合约`
      正是这一类 ✓）。要更细需按 token 切分 + 停用词表，属下一轮的事 ✓。
    · 排序去重，最多 8 条（够人看，不刷屏）。
    """
    if not isinstance(guidance, str) or not guidance.strip():
        return []
    # 元话语（"当前无临近截止的高优先级活动"/"建议优先…"）不是活动名 ⇒ 先剔掉，减噪
    _META = re.compile(r"当前|當前|今日|本周|建议|建議|优先|優先|注意|暂时|暫時|无临近|無臨近"
                       # ★ R928c：**写给机器人的工作指令**也不是活动名。生产实证
                       #   （12-06 情报）对账报了 5 个"未命中"，**全是**这类：
                       #     「突出活动窗口」「产品更新和合规返佣说明做热点解析」
                       #     「互动拿奖励」「不暗示参加活动会带来交易收益」「Limited Time」
                       #   假候选会淹没真信号——人一旦习惯"每天 5 个"，真活动名
                       #   出现时也会被忽略。只收有实证的指令词，不凭空扩。
                       r"|突出|说明|解析|不暗示|拿奖励|領獎勵|拿奖励|limited\s*time")
    seen, out = set(), []
    for seg in _SPLIT.split(guidance):
        s = (seg or "").strip(" 　.·-—_*#")
        if not (2 <= len(s) <= 24):
            continue
        if _META.search(s):
            continue
        if not _ACTIVITY_HINT.search(s):
            continue
        if mention_in_text(s) is True:
            continue
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
    # R874b：段级抓不到的「长段里的新专名」由拉丁专名通道补（去重后同样 capped）
    for s in _uncovered_latin_names(guidance):
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out[:8]
