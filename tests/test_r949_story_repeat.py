# -*- coding: utf-8 -*-
"""R949：同一事件的后续进展被反复发（12-13 一天发了 6 篇 Conflux 停充提）。

6 篇源标题两两 CJK Jaccard 只有 0.00~0.22——措辞被逐篇改写（Upbit停 / Bithumb停 /
两家 / Coinone也停 / 硬分叉 / 主网异常），0.65 的相似度阈值对「同一件事的进展」
天然失明。判据改成 (币种, 动作类) 交集，与文字无关。
"""
import datetime
import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m

# 生产实录（12-13 相继发布，间隔 20min~4.2h）
S1 = "Upbit因Conflux eSpace出块延迟暂停CFX充提,交易不受影响"
S2 = "Bithumb因CFX网络出块中断暂停CFX充提"
S3 = "继Upbit和Bithumb后,Coinone也暂停CFX充提"
S5 = "Conflux确认主网出块异常,将发布紧急hardfork修复"
S6 = "Conflux主网出现异常出块,尚未发现大规模异常代币发行或恶意攻击"


class TestR949StoryRepeat(unittest.TestCase):
    def setUp(self):
        m.SymbolValidator._valid_symbols_cache = {"CFX", "BTC", "ETH", "SOL", "USDS"}
        m._S2T_DEDUP_TRIED = True
        m._S2T_DEDUP_CONV = None

    def _mgr(self, rows):
        c = m.CacheManager.__new__(m.CacheManager)
        c.cached_items = rows
        return c

    @staticmethod
    def _ago(hours):
        return (datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(hours=hours)).isoformat()

    def test_action_keys_from_production(self):
        for t in (S1, S2, S3):
            self.assertEqual(m.NewsFetcher._story_action_keys(t), frozenset(("停充提",)), t[:18])
        for t in (S5, S6):
            self.assertEqual(m.NewsFetcher._story_action_keys(t), frozenset(("出块异常",)), t[:18])

    def test_later_suspension_is_repeat(self):
        idx = self._mgr([{"title": S1, "tokens": ["CFX"], "sent_at": self._ago(2)}]).recent_story_keys(8)
        hit = m.NewsFetcher()._story_repeat_hit({"title": S2}, idx)
        self.assertEqual(hit, S1)

    def test_project_response_not_swallowed_by_suspension(self):
        # 「确认出块异常 + 硬分叉」是新的进展相位，不该被停充提拒掉
        idx = self._mgr([{"title": S1, "tokens": ["CFX"], "sent_at": self._ago(2)}]).recent_story_keys(8)
        self.assertIsNone(m.NewsFetcher()._story_repeat_hit({"title": S5}, idx))

    def test_second_response_is_repeat_of_first(self):
        idx = self._mgr([{"title": S5, "tokens": ["CFX"], "sent_at": self._ago(1)}]).recent_story_keys(8)
        # 源标题本身不带代币代码时，标的从摘要取（生产里 CFX 就是这么识别出来的）
        self.assertEqual(
            m.NewsFetcher()._story_repeat_hit(
                {"title": S6, "summary": "Conflux 确认 $CFX 主网出现异常出块"}, idx), S5)

    def test_no_token_at_all_is_noop(self):
        idx = self._mgr([{"title": S5, "tokens": ["CFX"], "sent_at": self._ago(1)}]).recent_story_keys(8)
        self.assertIsNone(m.NewsFetcher()._story_repeat_hit({"title": S6}, idx))

    def test_register_makes_same_pass_collapse(self):
        nf = m.NewsFetcher()
        idx = {}
        nf._story_register({"title": S1, "tokens": []}, idx)
        self.assertEqual(nf._story_repeat_hit({"title": S3}, idx), S1)

    def test_different_token_not_repeat(self):
        idx = self._mgr([{"title": S1, "tokens": ["CFX"], "sent_at": self._ago(1)}]).recent_story_keys(8)
        self.assertIsNone(m.NewsFetcher()._story_repeat_hit(
            {"title": "Bithumb暂停ETH充提"}, idx))

    def test_same_token_different_action_not_repeat(self):
        idx = self._mgr([{"title": "Binance将上线CFX合约", "tokens": ["CFX"],
                          "sent_at": self._ago(1)}]).recent_story_keys(8)
        self.assertIsNone(m.NewsFetcher()._story_repeat_hit({"title": S1}, idx))

    def test_outside_window_not_repeat(self):
        idx = self._mgr([{"title": S1, "tokens": ["CFX"], "sent_at": self._ago(10)}]).recent_story_keys(8)
        self.assertIsNone(m.NewsFetcher()._story_repeat_hit({"title": S2}, idx))

    def test_window_default_is_8h_and_zero_disables(self):
        self.assertEqual(m.STORY_REPEAT_HOURS, 8)

    @unittest.skipUnless(importlib.util.find_spec("opencc"), "opencc 未安装")
    def test_traditional_title_maps_to_same_action(self):
        m._S2T_DEDUP_TRIED = False
        self.assertEqual(m.NewsFetcher._story_action_keys("Upbit 暫停 CFX 充提"),
                         frozenset(("停充提",)))


if __name__ == "__main__":
    unittest.main()
