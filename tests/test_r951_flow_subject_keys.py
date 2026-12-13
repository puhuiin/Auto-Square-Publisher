# -*- coding: utf-8 -*-
"""R951：资金流键要分主角 —— ETF 与「持币者/交易所流入」不能再互相吃掉。

12-13 13:43Z 生产实录：`BTC+ETF净流入` 在 8h 内一次吃掉三篇，历史是
「Bitcoin Selling Pressure Eases? Short Term Holder Inflows Drop 77%」（持币者流入），
候选是「How a Bitcoin ETF can record an inflow…」（ETF 机制稿）与
「ETFs snap six-week outflow streak with $571M inflow」——主角不同却被同一键收编。
修法：只有标题带 ETF 上下文才进 ETF 键，裸 inflow/outflow 落到「资金流入/流出」键。
"""
import datetime
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m

STH_HIST = "Bitcoin Selling Pressure Eases? Short Term Holder Inflows Drop 77%"
ETF_MECHANICS = "How a Bitcoin ETF can record an inflow without a new market"
ETF_FLOW = "Bitcoin ETFs snap six-week outflow streak with $571 million inflow"
ETF_FLOW_2 = "Spot Bitcoin ETF sees record $1.2 billion net inflow in one day"
EXCH_INFLOW = "交易所 BTC 净流入升至 5 万枚,抛压升温"
EXCH_INFLOW_2 = "BTC 净流入交易所量创月内新高"
ETF_CN = "美国 BTC 现货 ETF 单日净流入 3.2 亿美元"


class TestR951FlowSubjectKeys(unittest.TestCase):
    def setUp(self):
        m.SymbolValidator._valid_symbols_cache = {"BTC", "ETH"}
        m._S2T_DEDUP_TRIED = True
        m._S2T_DEDUP_CONV = None

    @staticmethod
    def _ago(hours):
        return (datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(hours=hours)).isoformat()

    def _idx(self, title, tokens):
        c = m.CacheManager.__new__(m.CacheManager)
        c.cached_items = [{"title": title, "tokens": tokens, "sent_at": self._ago(1)}]
        return c.recent_story_keys(8)

    # —— 键本身
    def test_etf_title_gets_etf_key(self):
        self.assertEqual(m.NewsFetcher()._story_action_keys(ETF_FLOW),
                         frozenset({"ETF净流入"}))

    def test_bare_inflow_gets_generic_key(self):
        self.assertEqual(m.NewsFetcher()._story_action_keys(STH_HIST),
                         frozenset({"资金净流入"}))

    def test_chinese_etf_alias_counts_as_context(self):
        self.assertEqual(m.NewsFetcher()._story_action_keys(ETF_CN),
                         frozenset({"ETF净流入"}))

    def test_specific_action_untouched(self):
        self.assertEqual(
            m.NewsFetcher()._story_action_keys("Nearly 8,000 BTC in Shorts Liquidated"),
            frozenset({"爆仓"}))

    # —— 生产那一对：必须放行
    def test_etf_mechanics_not_eaten_by_holder_inflow(self):
        idx = self._idx(STH_HIST, ["BTC"])
        self.assertIsNone(m.NewsFetcher()._story_repeat_hit(
            {"title": ETF_MECHANICS}, idx))

    def test_etf_flow_not_eaten_by_holder_inflow(self):
        idx = self._idx(STH_HIST, ["BTC"])
        self.assertIsNone(m.NewsFetcher()._story_repeat_hit(
            {"title": ETF_FLOW}, idx))

    # —— 真同一主角仍要拦
    def test_etf_flow_vs_etf_flow_blocked(self):
        idx = self._idx(ETF_FLOW_2, ["BTC"])
        self.assertEqual(m.NewsFetcher()._story_repeat_hit({"title": ETF_FLOW}, idx),
                         ETF_FLOW_2)

    def test_bare_inflow_vs_bare_inflow_blocked(self):
        idx = self._idx(EXCH_INFLOW_2, ["BTC"])
        self.assertEqual(
            m.NewsFetcher()._story_repeat_hit({"title": EXCH_INFLOW}, idx),
            EXCH_INFLOW_2)


if __name__ == "__main__":
    unittest.main()
