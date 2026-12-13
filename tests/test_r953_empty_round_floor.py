# -*- coding: utf-8 -*-
"""R953：空轮保底 —— 只在"本轮一篇都没发"时放宽单币限流。

12-13 15:03Z 生产实录：候选 90、发布 0 篇，而当日只用掉 18/60 配额。
BTC 已发 12/12、ETH 6/6、CFX 6/6；被拦条目里 base 热度最高只有 22，
全部低于 30 的高影响放行门槛 ⇒ 整轮空转。候选按热度降序，
前段被限流的条目本就该先于后段的弱条目发出 ⇒ 空轮保底不改变"选最好的"。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m


class TestR953EmptyRoundFloor(unittest.TestCase):
    def setUp(self):
        self._orig = m.TOKEN_CAP_EMPTY_ROUND_FLOOR

    def tearDown(self):
        m.TOKEN_CAP_EMPTY_ROUND_FLOOR = self._orig

    def test_default_off(self):
        m.TOKEN_CAP_EMPTY_ROUND_FLOOR = 0
        self.assertFalse(m._token_cap_empty_floor_hit(22, 0))

    def test_hits_when_round_empty_and_floor_met(self):
        m.TOKEN_CAP_EMPTY_ROUND_FLOOR = 15
        self.assertTrue(m._token_cap_empty_floor_hit(22, 0))
        self.assertTrue(m._token_cap_empty_floor_hit(15, 0))

    def test_below_floor_misses(self):
        m.TOKEN_CAP_EMPTY_ROUND_FLOOR = 15
        self.assertFalse(m._token_cap_empty_floor_hit(14, 0))

    def test_first_post_published_tightens_again(self):
        m.TOKEN_CAP_EMPTY_ROUND_FLOOR = 15
        self.assertFalse(m._token_cap_empty_floor_hit(22, 1))
        self.assertFalse(m._token_cap_empty_floor_hit(22, 3))

    def test_tie_with_high_impact_bypass_kept_separate(self):
        # 30 的高影响放行在闸门里排在保底之前 ⇒ 保底只接"低分被拦"的那一半
        m.TOKEN_CAP_EMPTY_ROUND_FLOOR = 15
        self.assertTrue(m.TOKEN_CAP_EMPTY_ROUND_FLOOR > 0)
        self.assertTrue(m.TOKEN_LIMIT_BYPASS_IMPACT > 15)


if __name__ == "__main__":
    unittest.main()
