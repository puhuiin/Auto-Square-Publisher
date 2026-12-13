# -*- coding: utf-8 -*-
"""R946：同故事简/繁双 feed 必须判重（生产 12-13 08:04/08:23 各发一篇）。

生产/CI 未装 opencc 时走内置表，而表只覆盖约 120 字，bigram Jaccard 只有 0.53
⇒ 低于 0.65 漏判。修复两手：① opencc 进 requirements（完整归一）；
② 内置表补实录里缺的字（缺字即降级泄漏）。
"""
import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m

# 生产实录的 7 对同故事简/繁标题（简, 繁）
DUP_PAIRS = [
    ("分析:比特币暴跌引发韩国抄底热潮,泡菜溢价一度升至4.81%",
     "分析:比特幣暴跌引發韓國抄底熱潮,泡菜溢價一度升至4.81%"),
    ("摩根大通:比特币价格跌破 6 万美元,低于约 8.6 万美元的估算挖矿成本,矿企抛售压力加剧",
     "摩根大通:比特幣跌破 6 萬美元,低於約 8.6 萬美元的估算挖礦成本,礦企拋售壓力加劇"),
    ("美股强势反弹,比特币为何掉队?12 月加息前的跨资产市场复盘",
     "美股強勢反彈,比特幣為何掉隊?12 月加息前的跨資產市場覆盤"),
    ("留出 15% 卖币退路之后,比特币财库的高溢价还能撑多久?",
     "留出 15% 賣幣退路之後,比特幣財庫的高溢價還能撐多久?"),
    ("美股开启 23/5 交易,详解代币化股票的十大新机遇",
     "美股開啟 23/5 交易,詳解代幣化股票的十大新機遇"),
    ("加密早报:英伟达将黄仁勋年基本薪资降至 1 美元,加密货币进入退休账户",
     "加密早報:英偉達將黃仁勳年基本薪資降至 1 美元,加密貨幣進入退休賬戶"),
    ("抗量子官宣与美联储降息,我为何看好比特币 27 年的剧本",
     "抗量子官宣與美聯儲降息,我為何看好比特幣 27 年的劇本"),
]
# 降级路径（内置表）明确覆盖的 3 对；其余 4 对依赖 opencc
FALLBACK_COVERED = (0, 3, 6)


class TestR946CrossScriptDedup(unittest.TestCase):
    def _force_fallback(self):
        m._S2T_DEDUP_TRIED = True
        m._S2T_DEDUP_CONV = None

    def test_fallback_table_covers_recorded_misses(self):
        self._force_fallback()
        for i in FALLBACK_COVERED:
            cn, tw = DUP_PAIRS[i]
            self.assertIsNotNone(m.NewsFetcher._find_near_duplicate(tw, [cn]),
                                 "内置表漏字导致漏判: %s" % cn[:24])

    @unittest.skipUnless(importlib.util.find_spec("opencc"), "opencc 未安装")
    def test_opencc_covers_all_recorded_pairs(self):
        m._S2T_DEDUP_TRIED = False
        for cn, tw in DUP_PAIRS:
            self.assertIsNotNone(m.NewsFetcher._find_near_duplicate(tw, [cn]), cn[:24])

    @unittest.skipUnless(importlib.util.find_spec("opencc"), "opencc 未安装")
    def test_direction_reversed_still_matches(self):
        m._S2T_DEDUP_TRIED = False
        cn, tw = DUP_PAIRS[0]
        self.assertIsNotNone(m.NewsFetcher._find_near_duplicate(cn, [tw]))

    def test_opposite_direction_is_not_a_duplicate(self):
        self._force_fallback()
        self.assertIsNone(m.NewsFetcher._find_near_duplicate("比特幣跌破10萬美元", ["比特币突破10万美元"]))

    @unittest.skipUnless(importlib.util.find_spec("opencc"), "opencc 未安装")
    def test_opposite_direction_is_not_a_duplicate_with_opencc(self):
        m._S2T_DEDUP_TRIED = False
        self.assertIsNone(m.NewsFetcher._find_near_duplicate("比特幣跌破10萬美元", ["比特币突破10万美元"]))

    def test_requirements_declares_opencc(self):
        with open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8") as f:
            req = f.read()
        self.assertIn("opencc-python-reimplemented", req)


if __name__ == "__main__":
    unittest.main()
