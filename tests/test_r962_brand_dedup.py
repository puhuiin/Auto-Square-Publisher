# -*- coding: utf-8 -*-
"""R962：品牌实体判重通道（通道 ④）。

触发（12-13 21:04 / 21:24）：**同一件事连发两篇**——Trezor 用户向假客服透露助记词
损失 2.82 亿，源 A（Odaily）标题带 BTC/LTC 与更多数字，源 B（金色财经 RSSHub）标题
短一截且**没写任何币种**。三条常规通道全漏：
  · CJK 二元组 Jaccard 0.60（阈值 0.65，长标题多出"1459枚/205万枚"把并集撑大）；
  · 实体 Jaccard 0.33；ASCII 词 0.43；
  · 金额桶其实**完全相同**（8.5），但 `_fingerprint_match` 要求 `tok_a & tok_b`
    非空，而 B 的币种集为空 ⇒ 整条通道对"非代币项目名"恒失效。
同型事故：Hylo 一个闪电贷漏洞 12-12 一天发 6 篇。

修复：`_title_brands` = 实体集 − 虚词 − `$` 符号串，新增通道 ④ =
`_fingerprint_match(amt, amt, brand, brand)` —— 金额护栏原样复用。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m

P = m.NewsFetcher

TREZOR_LONG = ("损失2.82亿美元,Trezor用户向假客服透露助记词后被盗1459枚BTC与205万枚LTC")
TREZOR_SHORT = "Trezor用户因向假客服透露助记词损失2.82亿美元"
HYLO_EN = "Attacker nets about $5.19 million from Solana’s Hylo Protocol exploit"
HYLO_CN = "攻击者净获利约519万美元,Hylo遭攻击致Earn Pool损失986.37万美元"
DORY_EN = "Blockaid Estimates Dory Exploit on Arbitrum at Roughly $2.31 Million"
DORY_CN = "Arbitrum生态项目Dory遭攻击,损失约231万美元"


class TestR962BrandChannel(unittest.TestCase):
    def test_trezor_pair_now_caught(self):
        self.assertIsNotNone(P._find_near_duplicate(TREZOR_SHORT, [TREZOR_LONG]))

    def test_hylo_cross_lang_caught(self):
        self.assertIsNotNone(P._find_near_duplicate(HYLO_EN, [HYLO_CN]))

    def test_dory_cross_lang_caught(self):
        self.assertIsNotNone(P._find_near_duplicate(DORY_CN, [DORY_EN]))

    def test_different_brand_same_amount_not_caught(self):
        # 金额桶相同（8.5 级别）但品牌不同 ⇒ 不是同一件事
        other = "以太坊现货 ETF 昨日总净流出 300.18 万美元"
        self.assertIsNone(P._find_near_duplicate(TREZOR_SHORT, [other]))

    def test_stopword_only_not_caught(self):
        a = "Solana’s $52 capitulation could signal a broader shift"
        b = "Bitcoin ETF assets plunge 21% to $56B amid a million sellers"
        self.assertIsNone(P._find_near_duplicate(b, [a]))

    def test_dollar_symbol_is_not_a_brand(self):
        a = "Solana Treasury Giant Moves $38.65 Million"
        b = "Bitcoin’s quantum threat could expose a $30 billion problem"
        self.assertIsNone(P._find_near_duplicate(b, [a]))

    def test_brands_drops_stopwords_and_symbols(self):
        b = P._title_brands(TREZOR_LONG)
        self.assertIn("trezor", b)
        for junk in ("$", "$5", "the", "after", "million"):
            self.assertNotIn(junk, b, f"{junk} 不该算品牌")

    def test_index_carries_brand_slot(self):
        entry = P._dedup_entry(TREZOR_SHORT)
        self.assertEqual(len(entry), 6)
        self.assertIn("trezor", entry[5])

    def test_legacy_five_tuple_index_still_works(self):
        # 旧 5 元组索引（缺品牌位）不能崩，且通道 ④ 自然不触发 ⇒ Trezor 对判不重
        legacy = P._dedup_entry(TREZOR_LONG)[:5]
        self.assertEqual(len(legacy), 5)
        self.assertIsNone(P._match_dedup_index(TREZOR_SHORT, [legacy],
                                               m.DUP_SIMILARITY_THRESHOLD))

    def test_kill_switch_restores_r961_behavior(self):
        orig = m.DEDUP_BRAND_CHANNEL
        try:
            m.DEDUP_BRAND_CHANNEL = 0
            self.assertIsNone(P._find_near_duplicate(TREZOR_SHORT, [TREZOR_LONG]))
        finally:
            m.DEDUP_BRAND_CHANNEL = orig

    def test_kill_switch_defaults_on(self):
        self.assertEqual(m.DEDUP_BRAND_CHANNEL, 1)
        self.assertEqual(m._env_int("DEDUP_BRAND_CHANNEL", 1), 1)

    def test_diag_names_the_brand_that_caught_it(self):
        s = P._dup_diag(TREZOR_SHORT, TREZOR_LONG)
        self.assertTrue(s.startswith("品牌trezor/"), s)

    def test_no_duplicate_of_self_on_empty_index(self):
        self.assertIsNone(P._find_near_duplicate(TREZOR_SHORT, []))


if __name__ == "__main__":
    unittest.main()
