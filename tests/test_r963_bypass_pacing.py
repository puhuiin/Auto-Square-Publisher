# -*- coding: utf-8 -*-
"""R963：高影响绕过的节奏窗口（`_bypass_hits`）。

R961 只关住了**空轮保底**那扇门。热度 ≥ `TOKEN_LIMIT_BYPASS_IMPACT`(30) 的绕过
仍是"无限通行证"：12-13 全天 8 次绕过、零节奏约束，且不占 `_floor_hits`
⇒ BTC 因此穿档 3.2×（当日 16 篇 / 档位 5）。同币 2h 内 ≥3 篇的窗口 8 天里有 95 个、
≥4 篇 32 个（最高 6 篇/2h）。

修复：绕过也按窗口计数（slack 1 / 120min），**独立 key**（`_bypass_hits`）与保底
互不占用；被窗口挡下的候选继续走空轮保底（门槛 15、另有自己的窗口），两条都满
才按原样拒绝并留独立日志 + 计数（`token_limit_bypass_denied`）。
种子不参与窗口（人工置顶是强制放行），但仍记进窗口。
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m

NOW = datetime(2026, 12, 13, 23, 30, tzinfo=timezone.utc)


def _ago(mins):
    return (NOW - timedelta(minutes=mins)).isoformat()


class TestR963BypassPacing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "campaign_intel.json")
        self._orig = (m.CAMPAIGN_INTEL_FILE, m._BYPASS_HITS_KEY,
                      m.TOKEN_CAP_BYPASS_WINDOW_MIN)
        m.CAMPAIGN_INTEL_FILE = self.path
        m._BYPASS_HITS_KEY = "_bypass_hits"
        m.TOKEN_CAP_BYPASS_WINDOW_MIN = 120
        self._dry = os.environ.get("DRY_RUN")
        os.environ.pop("DRY_RUN", None)

    def tearDown(self):
        (m.CAMPAIGN_INTEL_FILE, m._BYPASS_HITS_KEY,
         m.TOKEN_CAP_BYPASS_WINDOW_MIN) = self._orig
        if self._dry is not None:
            os.environ["DRY_RUN"] = self._dry

    def _write(self, blob):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(blob, f)

    def _read(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)

    def test_keys_are_independent(self):
        # 绕过记的账不能被保底窗口读到，反之亦然（否则两把闸互相吃掉额度）
        self._write({"_floor_hits": {"BTC": [_ago(5)]}})
        self.assertEqual(m._bypass_hits_recent(["BTC"], now=NOW), 0)
        self.assertEqual(m._floor_hits_recent(["BTC"], now=NOW), 1)
        m._bypass_hits_record(["BTC"], now=NOW)
        blob = self._read()
        self.assertEqual(len(blob["_bypass_hits"]["BTC"]), 1)
        self.assertEqual(len(blob["_floor_hits"]["BTC"]), 1, "保底那笔不能被改写")
        self.assertEqual(m._bypass_hits_recent(["BTC"], now=NOW), 1)
        self.assertEqual(m._floor_hits_recent(["BTC"], now=NOW), 1)

    def test_bypass_window_is_its_own(self):
        # 绕过窗口 60 分钟 vs 保底窗口 120：90 分钟前的那笔只有保底看得见
        m.TOKEN_CAP_BYPASS_WINDOW_MIN = 60
        self._write({"_bypass_hits": {"BTC": [_ago(90)]},
                     "_floor_hits": {"BTC": [_ago(90)]}})
        self.assertEqual(m._bypass_hits_recent(["BTC"], now=NOW), 0)
        self.assertEqual(m._floor_hits_recent(["BTC"], now=NOW), 1)

    def test_prune_applies_to_bypass_key_too(self):
        self._write({"_bypass_hits": {"BTC": [_ago(30), _ago(121)]}})
        self.assertEqual(m._bypass_hits_recent(["BTC"], now=NOW), 1)
        m._bypass_hits_record(["BTC"], now=NOW)
        self.assertEqual(len(self._read()["_bypass_hits"]["BTC"]), 2)  # 121 分钟那笔出窗

    def test_record_uppercases_and_keeps_other_keys(self):
        self._write({"_feed_health": {"x": 1}})
        m._bypass_hits_record(["btc", "xrp"], now=NOW)
        blob = self._read()
        self.assertEqual(sorted(blob["_bypass_hits"]), ["BTC", "XRP"])
        self.assertIn("_feed_health", blob)

    def test_recent_takes_max_and_defaults_zero(self):
        self._write({"_bypass_hits": {"BTC": [_ago(1)], "XRP": [_ago(1), _ago(2)]}})
        self.assertEqual(m._bypass_hits_recent(["BTC", "XRP"], now=NOW), 2)
        self._write({})
        self.assertEqual(m._bypass_hits_recent(["BTC"], now=NOW), 0)
        self.assertEqual(m._bypass_hits_recent([], now=NOW), 0)

    def test_dry_run_does_not_write(self):
        self._write({})
        os.environ["DRY_RUN"] = "true"
        m._bypass_hits_record(["BTC"], now=NOW)
        self.assertEqual(self._read(), {})

    def test_defaults(self):
        self.assertEqual(m._env_int("TOKEN_CAP_BYPASS_SLACK", 1), 1)
        self.assertEqual(m._env_int("TOKEN_CAP_BYPASS_WINDOW_MIN", 120), 120)
        src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        self.assertIn('_env_int("TOKEN_CAP_BYPASS_SLACK", 1)', src)
        self.assertIn('_env_int("TOKEN_CAP_BYPASS_WINDOW_MIN", 120)', src)
        self.assertIn('_BYPASS_HITS_KEY = "_bypass_hits"', src)

    def test_gate_is_window_gated_and_seed_exempt(self):
        # 顺序 + 种子豁免 + 目标窗豁免 + 延后落盘记录：闸门内联在大函数里，只能从源码核对
        src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        i_check = src.index("_bypass_hits = _bypass_hits_recent(capped)")
        i_gate = src.index("if base_impact >= TOKEN_LIMIT_BYPASS_IMPACT and (")
        i_pending = src.index("_pending_bypass_capped = list(capped)")
        i_record = src.index("_bypass_hits_record(_pending_bypass_capped)")
        i_floor = src.index("elif _token_cap_empty_floor_hit(")
        i_exempt = src.index("if (TOKEN_CAP_BYPASS_SLACK > 0 and not _is_seed")
        self.assertLess(i_exempt, i_check)            # 先判豁免条件再读窗口
        self.assertLess(i_check, i_gate)              # 读窗口在放行判定之前
        self.assertLess(i_gate, i_floor)              # 绕过仍先于保底
        self.assertLess(i_gate, i_pending)            # 放行先标记待记账
        self.assertLess(i_pending, i_record)          # 真正发布成功后才记账

    def test_seed_does_not_consume_the_window(self):
        # 种子不记账：否则人工置顶会顺手吞掉同一轮里真实的高影响事件
        src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        i_gate = src.index("if base_impact >= TOKEN_LIMIT_BYPASS_IMPACT and (")
        i_rec = src.index("_pending_bypass_capped = list(capped)")
        i_seed = src.rindex("if not _is_seed:", 0, i_rec)
        self.assertGreater(i_seed, i_gate)
        self.assertLess(i_seed, i_rec)

    def test_target_window_is_exempt(self):
        # 窗内是 S1 的爆发容量（6 轮 × 2 篇 = 12），再叠节奏闸会把它打成个位数
        src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        self.assertIn("and not _in_zh_target_window())", src)

    def test_denial_leaves_a_log_and_a_counter(self):
        # 静默降级必须留日志：绕过被窗口挡下 ≠ 热度不够，日志里必须分得出来
        src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        self.assertIn("高影响放行被节奏窗口挡下", src)
        self.assertIn("token_limit_bypass_denied = 0", src)
        self.assertIn('"token_limit_bypass_denied"', src)


if __name__ == "__main__":
    unittest.main()