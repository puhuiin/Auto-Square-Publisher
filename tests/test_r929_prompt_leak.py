# -*- coding: utf-8 -*-
"""
R929 离线单测：提示词泄漏门（模型把 system prompt 本身发到了广场上）。

单独成文件（沿用 test_metrics_report.py 的做法：独立、不碰主套件，
避免与在途改动交织）。CI 里与 tests/test_core.py 一起跑（ci.yml 的
`unittest discover -s tests -p "test_*.py"` 自动纳入）。

事故：12-11 21:43 线上实发（线上 1241 篇带全文样本里唯一 1 例）——
模型写完自己的帖子后没有停，把提示词尾部的「范文二」整段、
再把 system prompt 末尾追加的「【本条的写派人设】：你是「数据拆解派」，
表达风格要点：…」原样续写进正文，发了出去。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main as m  # noqa: E402


class TestR929PromptLeakGate(unittest.TestCase):
    """★★ R929：模型把**提示词本身**发到了广场上 —— 12-11 21:43 线上实发。

    ★ 事故（线上 1241 篇带全文的样本里唯一 1 例，已发布）：
      模型写完自己的帖子后**没有停**，而是把提示词尾部的「范文二」整段、
      再把 system prompt 末尾追加的「【本条的写派人设】：你是「数据拆解派」，
      表达风格要点：…」原样续写进正文，发了出去 ⇒ 读者能看到我们内部的
      提示词、范文与人设说明。
      通道 = Preset-google / gemini-3-flash-preview（该通道 69 篇里 1 篇 ≈ 1.4%，
      主通道 deepseek-v4.1-flash-1017 同期 1159 篇 0 例 ⇒ 偏通道特性）。
    ★ 为什么以前没被拦：长度门（60~1200 字）、CJK 门、链接门、身份门、敏感词门
      **没有一条看内容是不是提示词本身**——泄漏稿 748 字、CJK 充足、无外链、
      无拒答词，全部合法通过。缺的是"内容来源"这一维度的门。
    ★ 判据两层：① 结构标记（"范文二"「写派人设」…）② 从 SYSTEM_PROMPT +
      写派人设真源派生的 **14 字逐字滑窗指纹**。
      ★ 片段长 14 是**校准出来的**：10 字窗在 1240 篇正常帖上有 3 篇误命中
      （"这条判断最可能错在哪""证据不足,我不下结论"——这些是提示词**鼓励用**
      的说法，模型正常就会写），14/18/24 字窗均为 0/1240 误命中。
    """

    # 线上实发泄漏帖（748 字，原文照抄，只为测试）
    LEAK = (
        "Vitalik 为量子升级同意牺牲安全性,这代价在 2027 年真能接受?\n\n"
        "开发者砍掉 FOCIL 等四项协议,就是为了给抗量子共识腾地方。\n\n"
        "$ETH 现价 $1,448,恐慌指数低至 5,盘面显然不吃这种远期利好。\n\n"
        "这种底层变动是长线逻辑,日内更看美盘资金对 $ETH 的承接力度。\n\n"
        "没行情就去冲 KGST 灵活理财的限额活动,赚点稳定的比瞎猜强。\n\n"
        "牺牲安全性换速度,你觉得这步棋走对了吗?支持的扣 1,反对扣 2。\n\n"
        "#Write2Earn #BinanceSquare #ETH落地后的成交量能不能接住。要是承接盘跟得上、"
        "资金费率没翻负,再评估强度;跟不上就先观望也不丢人。这里说的是观察条件,不是预测结果。\n\n"
        "这次 XRP 的资金能不能接住?看多的打 1,想等确认的打 2。\n\n"
        "#Write2Earn BinanceSquare XRP\n\n---\n\n范文二:\n\n"
        "今天 Meme 板块集体异动,DOGE、PEPE、SHIB 半小时齐拉,是投机资金回流还是纯超跌反弹?\n\n"
        "炒 Meme 这么多年,亏钱的永远是同一批人:行情初期不敢上,涨到山顶了抵押房子冲进去,"
        "最后一套就是大半年。\n\n"
        "盘面明显是情绪后半场的补涨,追高性价比极低。若没有能验证的量价信号,我宁可先看着;"
        "消息热度不等于趋势确认,仓位选择按自己能承受的风险来。\n\n"
        "手里的代币都浮盈了吗?这波你重仓了哪个?评论区报个代码,我挑两个盘面帮大家把把脉。\n\n"
        "Write2Earn BinanceSquare PEPE\n\n---\n\n"
        "【本条的写派人设】:你是「数据拆解派」,表达风格要点:用盘面数据说话:价格、资金流、"
        "持仓变化先摆出来,再翻译成人话;冷静克制但观点鲜明,像在给兄弟复盘而不是喊单。 #TradingTournament"
    )

    # 线上正常帖（**近误命中样本**：10 字窗会误伤它们，14 字窗必须放行）
    LEGIT_A = (
        "Anthropic 那四篇格密码论文,矛头对准的是 NIST 的 ML-KEM 和 ML-DSA 两套标准。\n\n"
        "先别慌,$BTC 现在 59459 一枚没少,今早还跌了 0.77%。\n\n"
        "论文是渐近算法,纸面上的加速,落不到现货钱包上。真正被动摇的是那句“单押格密码最省事”的省力路线。\n\n"
        "这条判断最可能错在哪?错在读论文的人比写代码的人多,市场先把“量子”当故事炒,$ETH 反而涨了 0.43%。\n\n"
        "我会盯算力与地址活跃的背离,不是盯标题。手痒的可以先压住。评论区聊聊,顺手写 Write2Earn 也能拿奖励。\n\n"
        "这事是三年内成真,还是又一个十年笑话?三年内扣 1,十年后再说扣 2。\n\n"
        "#Write2Earn #BinanceSquare #BTC #PQC #TradingTournament"
    )
    LEGIT_B = (
        "$ETH 砸穿 1500,现价 1397.23,24 小时还跌 1.03%,恐惧指数只有 8/100。\n\n"
        "跌破 1500 后结构仍是空头,大额现货买单挂着,价格却没走出持续反弹。\n\n"
        "买单在、盘口不往上走,更像没人愿意接力。证据不足,我不下结论。\n\n"
        "我自己只留小仓,钱分批进,剩下的现金压着不动。这位置不值得押重。\n\n"
        "Binance 钱包 Gacha 限时零 Gas,规则和窗口先看清再动手,它是活动,不是交易信号。\n\n"
        "$ETH 守 1400 还能撑几天?三天内破的打 1,撑住的打 2。\n\n"
        "#Write2Earn #BinanceSquare #ETH #TradingTournament"
    )

    # ---------- ① 事故帖必须被拒 ----------
    def test_leaked_production_post_is_rejected(self):
        ok, reason = m.MultiLLMEngine._passes_identity_gate(self.LEAK)
        self.assertFalse(ok, "线上实发的泄漏帖竟然过了门")
        self.assertIn("提示词", reason)

    def test_short_note_outlet_rejects_leak(self):
        """短讯走 `_passes_quality_gate`（它委托身份门）⇒ 也要被拒。"""
        ok, reason = m.MultiLLMEngine._passes_quality_gate(self.LEAK, out_lang="zh-CN")
        self.assertFalse(ok)
        self.assertIn("提示词", reason)

    def test_article_body_and_title_are_rejected(self):
        """长文正文与长文标题两个出口都要拦（R359 的"对称暴露面"）。"""
        cases = (
            (self.LEAK, "正文"),
            ("---\n范文二:\n今天 Meme 板块集体异动,DOGE、PEPE、SHIB 半小时齐拉", "标题"),
        )
        for seg, label in cases:
            ok, reason = m.MultiLLMEngine._passes_identity_gate(seg, label=label)
            self.assertFalse(ok, label)
            self.assertIn("提示词", reason)

    # ---------- ② 两层判据各自都要能独立抓住 ----------
    def test_structural_marker_alone_is_rejected(self):
        """结构标记层：只抄了"范文二/人设"这几个字、没有正文，也必须拒。"""
        for marker in ("范文二", "范文一", "真人实战范文", "写派人设", "表达风格要点"):
            ok, reason = m.MultiLLMEngine._passes_identity_gate(
                "$BTC 站上 6 万了,评论区聊聊。%s" % marker)
            self.assertFalse(ok, marker)
            self.assertIn("提示词", reason)

    def test_exemplar_verbatim_without_marker_is_rejected(self):
        """逐字片段层：模型把范文原句抄进去但没抄"范文二"三个字 ⇒ 仍要拒。"""
        body = ("$SOL 还在 58 附近磨,没量就别追。\n\n"
                "炒 Meme 这么多年,亏钱的永远是同一批人:行情初期不敢上,"
                "涨到山顶了抵押房子冲进去,最后一套就是大半年。\n\n"
                "#Write2Earn #BinanceSquare #SOL")
        ok, reason = m.MultiLLMEngine._passes_identity_gate(body)
        self.assertFalse(ok)
        self.assertIn("提示词", reason)

    def test_persona_verbatim_is_rejected(self):
        """人设层：system prompt 末尾追加的"表达风格要点"被回吐 ⇒ 拒。"""
        body = ("$ETH 跌破 1400,盘面没量。\n\n"
                "【本条的写派人设】:你是「数据拆解派」,表达风格要点:"
                "用盘面数据说话:价格、资金流、持仓变化先摆出来,再翻译成人话;"
                "冷静克制但观点鲜明,像在给兄弟复盘而不是喊单。\n\n"
                "#Write2Earn #BinanceSquare #ETH")
        ok, reason = m.MultiLLMEngine._passes_identity_gate(body)
        self.assertFalse(ok)
        self.assertIn("提示词", reason)

    def test_exemplar_line_with_dollar_stripped_is_rejected(self):
        """★ 事故稿的第二种变形：范文里带 $ 挂件的那行，落到正文时 **$ 被剥离**
        （"今天 Meme 板块集体异动，$DOGE、$PEPE、$SHIB…" → "…DOGE、PEPE、SHIB…"）
        ⇒ 归一化必须去 $，否则这条逐字匹配失效。"""
        body = ("$SOL 还在 58 附近磨,没量就别追。\n\n"
                "今天 Meme 板块集体异动,DOGE、PEPE、SHIB 半小时齐拉,"
                "是投机资金回流还是纯超跌反弹?\n\n"
                "#Write2Earn #BinanceSquare #SOL")
        self.assertIsNotNone(m.MultiLLMEngine._body_leaks_prompt(body))

    def test_exemplar_with_halfwidth_punctuation_is_rejected(self):
        """★ 事故稿的第三种变形：提示词用全角逗号，模型输出半角 ⇒
        归一化必须统一标点，否则这条逐字匹配失效。"""
        body = ("$SOL 还在 58 附近磨,没量就别追。\n\n"
                "今天 Meme 板块集体异动,$DOGE、$PEPE、$SHIB 半小时齐拉,"
                "是投机资金回流还是纯超跌反弹?\n\n"
                "#Write2Earn #BinanceSquare #SOL")
        self.assertIsNotNone(m.MultiLLMEngine._body_leaks_prompt(body))

    def test_rule_line_echo_with_dollar_stripped_is_rejected(self):
        """★ 第四种变形：模型把**规则行**抄了出来（不是范文），$ 挂件被剥离。
        这条锁住"归一化必须去 $"——提示词里这段是
        「只在真实代币前加 $（如 $BTC, $ETH, $SOL, $XRP, $DOGE, $PEPE）」，
        匹配窗口 ",XRP,DOGE,PEPE" **跨着两个 $ 位置** ⇒ 不去 $ 就匹配不上。"""
        body = ("$BTC 卡在 6 万上方,成交量没跟上。\n\n"
                "只在真实代币前加 （如 BTC, ETH, SOL, XRP, DOGE, PEPE）。\n\n"
                "#Write2Earn #BinanceSquare #BTC")
        self.assertIsNotNone(m.MultiLLMEngine._body_leaks_prompt(body))

    # ---------- ③ 零误伤（校准锁） ----------
    def test_prompted_phrases_are_still_allowed(self):
        """★ 这两篇是**近误命中样本**：10 字窗会误伤它们（线上 3/1240），
        14 字窗必须放行。锁住这条 ⇒ 以后有人把片段长调小，测试立刻红。"""
        for body in (self.LEGIT_A, self.LEGIT_B):
            self.assertIsNone(m.MultiLLMEngine._body_leaks_prompt(body), body[:40])
            self.assertTrue(m.MultiLLMEngine._passes_identity_gate(body)[0], body[:40])
            self.assertTrue(m.MultiLLMEngine._passes_quality_gate(body, out_lang="zh-CN")[0],
                            body[:40])

    def test_normal_plain_post_is_allowed(self):
        body = ("$BTC 卡在 6 万上方,成交量没跟上,这种位置不值得追。"
                "我会盯资金费率翻不翻正,不是盯标题。\n\n"
                "#Write2Earn #BinanceSquare #BTC")
        self.assertIsNone(m.MultiLLMEngine._body_leaks_prompt(body))

    # ---------- ④ 归一化鲁棒性（排版/标点/挂件都被后处理改过） ----------
    def test_leak_is_caught_after_normalization(self):
        """★ 线上实发时正文被折行、全角标点被换半角、$挂件被剥离 ——
        门必须对"变形后的泄漏稿"同样成立。"""
        variants = [
            self.LEAK.replace("\n", ""),                       # 折行
            self.LEAK.replace("，", ",").replace("。", "."),    # 全角→半角
            self.LEAK.replace("$", ""),                        # 挂件被剥离
            self.LEAK.replace("---", "---  "),                 # 多余空格
            "  " + self.LEAK + "  ",
        ]
        for v in variants:
            self.assertIsNotNone(m.MultiLLMEngine._body_leaks_prompt(v), v[:40])

    def test_tags_do_not_break_matching(self):
        """标签词（每篇都有）不能既被当成指纹、也不能把正文漏成碎片。"""
        body = "#Write2Earn #BinanceSquare #SOL\n\n" + self.LEAK
        self.assertIsNotNone(m.MultiLLMEngine._body_leaks_prompt(body))
        # 纯标签行不该被判成泄漏
        self.assertIsNone(m.MultiLLMEngine._body_leaks_prompt(
            "#Write2Earn #BinanceSquare #BTC #TradingTournament"))

    # ---------- ⑤ 指纹必须来自提示词真源（不留第二份清单） ----------
    def test_shingles_are_derived_from_prompt_source(self):
        sh = m.MultiLLMEngine._prompt_leak_shingles()
        self.assertGreater(len(sh), 50, "指纹数量异常少 ⇒ 派生逻辑坏了")
        src = m.MultiLLMEngine._leak_squash(
            m.MultiLLMEngine.SYSTEM_PROMPT + "\n" + "\n".join(
                p["angle"] for p in m.WRITING_PERSONAS))
        for s in sh:
            self.assertIn(s, src, "指纹不是从提示词真源派生的：%r" % s)

    def test_shingle_length_is_calibrated_to_14(self):
        """★ 片段长 14：10 会误伤线上 3/1240 正常帖，14/18/24 零误伤。
        这条锁住校准结论，防止有人为了"抓得更狠"把窗口调小。"""
        self.assertEqual(m.MultiLLMEngine._PROMPT_LEAK_SHINGLE_LEN, 14)

    # ---------- ⑥ 门必须挂在三条出海口共用的唯一真源上 ----------
    def test_gate_is_mounted_on_shared_identity_gate(self):
        import inspect
        src = inspect.getsource(m.MultiLLMEngine._passes_identity_gate)
        self.assertIn("_body_leaks_prompt", src)
        self.assertIn("提示词", src)

    def test_empty_and_none_are_safe(self):
        self.assertIsNone(m.MultiLLMEngine._body_leaks_prompt(""))
        self.assertIsNone(m.MultiLLMEngine._body_leaks_prompt(None))
        self.assertTrue(m.MultiLLMEngine._passes_identity_gate("")[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
