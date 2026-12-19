# -*- coding: utf-8 -*-
"""R956：空轮保底要有自己的天花板（slack）——R961 把度量换成窗口内保底篇数。

R953 上线后 1.7 小时的生产实录（口径=run_summary/binance_published 的 24h 滑窗）：
保底 4 次全部是 BTC ⇒ BTC 24h 从 12（档位上限）冲到 16，
15:44 / 16:04 / 16:24 / 16:43 / 17:04 连续 5 篇同一主角；
同期 24h 总量 52/55，ETH/SOL/XRP/CFX 已各自触顶。

⇒ 保底只认"热度 ≥ 空轮保底"，不认自己已溢出多少；空轮一旦只剩 BTC 候选，
每轮都会再发一篇 BTC。R956 给它加 slack。

★★ R961：slack 的度量从「24h 已发 − 档位（溢出）」换成「同一代币在 2h 内已保底篇数」。
理由：档位是活的（R960 把 BTC 12→5），溢出恒为 10 > slack 2 ⇒ 保底被结构性关死，
19:58/20:03/20:08 连续三轮 80 候选 0 发布，而被拦热度是 19/19/15。
⇒ 纯函数第三个参数现在是 `hits`（None=调用方没算 ⇒ 不约束）。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m


class TestR956FloorSlack(unittest.TestCase):
    def setUp(self):
        self._orig_floor = m.TOKEN_CAP_EMPTY_ROUND_FLOOR
        self._orig_slack = m.TOKEN_CAP_FLOOR_SLACK

    def tearDown(self):
        m.TOKEN_CAP_EMPTY_ROUND_FLOOR = self._orig_floor
        m.TOKEN_CAP_FLOOR_SLACK = self._orig_slack

    def test_default_off_keeps_r953_behavior(self):
        # 未设仓库变量 ⇒ slack=0 ⇒ 溢出多少都照旧放行（零影响、可删变量回滚）
        m.TOKEN_CAP_EMPTY_ROUND_FLOOR = 15
        m.TOKEN_CAP_FLOOR_SLACK = 0
        self.assertTrue(m._token_cap_empty_floor_hit(22, 0, 99))

    def test_hits_below_slack_allowed(self):
        m.TOKEN_CAP_EMPTY_ROUND_FLOOR = 15
        m.TOKEN_CAP_FLOOR_SLACK = 2
        self.assertTrue(m._token_cap_empty_floor_hit(19, 0, 0))   # 窗口内还没保底过
        self.assertTrue(m._token_cap_empty_floor_hit(19, 0, 1))   # 用了 1 篇，还剩 1

    def test_hits_at_or_beyond_slack_denied(self):
        # slack=2 ⇒ 窗口内最多 2 篇，第 3 次起拒绝
        m.TOKEN_CAP_EMPTY_ROUND_FLOOR = 15
        m.TOKEN_CAP_FLOOR_SLACK = 2
        self.assertFalse(m._token_cap_empty_floor_hit(19, 0, 2))
        self.assertFalse(m._token_cap_empty_floor_hit(31, 0, 9))  # 高分也救不了保底通道

    def test_slack_never_relaxes_other_conditions(self):
        # slack 只管溢出，不动"开关""空轮""热度"三个原条件
        m.TOKEN_CAP_EMPTY_ROUND_FLOOR = 15
        m.TOKEN_CAP_FLOOR_SLACK = 2
        self.assertFalse(m._token_cap_empty_floor_hit(14, 0, 0))   # 热度不达标
        self.assertFalse(m._token_cap_empty_floor_hit(22, 1, 0))   # 已发出第一篇
        m.TOKEN_CAP_EMPTY_ROUND_FLOOR = 0
        self.assertFalse(m._token_cap_empty_floor_hit(22, 0, 0))   # 保底关闭

    def test_none_hits_means_caller_did_not_compute(self):
        # 旧调用路径/未算 hits ⇒ 不做约束（不能因为传不进来就一律拒）
        m.TOKEN_CAP_EMPTY_ROUND_FLOOR = 15
        m.TOKEN_CAP_FLOOR_SLACK = 2
        self.assertTrue(m._token_cap_empty_floor_hit(22, 0, None))

    def test_high_impact_bypass_is_not_slack_gated(self):
        # 30 分高影响放行排在保底**之前**，不受**保底** slack 管（真事件仍该破例）——
        # R963 起它有**自己的**窗口（`_bypass_hits`），但仍先于保底判定。
        # 顺序只能从源码核对：纯函数看不到调用方的 if/elif 次序。
        src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        i_bypass = src.index("if base_impact >= TOKEN_LIMIT_BYPASS_IMPACT and (")
        i_floor = src.index("elif _token_cap_empty_floor_hit(")
        self.assertLess(i_bypass, i_floor)
        # 保底分支必须先把窗口内保底次数算出来再传进去（否则 slack 永远不生效）
        i_calc = src.index("_floor_hits = _floor_hits_recent(")
        self.assertLess(i_calc, i_floor)
        self.assertGreater(i_floor, i_bypass)

    def test_wiring_present_and_denial_leaves_a_log(self):
        # 静默降级必须留日志：拒绝分支要有独立计数器 + 日志文案 + 遥测键
        src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        self.assertIn("token_limit_floor_denied", src)
        self.assertIn("空轮保底额度用尽", src)
        self.assertIn('"token_limit_floor_denied"', src)
        # R961/R964：放行时必须标记并在发布成功后记进窗口，否则下一轮读到的永远是 0
        self.assertIn("_floor_hits_record(", src)
        self.assertIn("_floor_hits_recent(capped)", src)


if __name__ == "__main__":
    unittest.main()