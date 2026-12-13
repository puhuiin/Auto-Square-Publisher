# -*- coding: utf-8 -*-
"""R961：空轮保底的节奏窗口（`_floor_hits`）。

R956 的 slack 按「24h 已发 − 逐币档位」判溢出，把**活的档位**写进了分母。
R960 把 BTC 的低档上限压到 5 之后，BTC 已发 15 篇 ⇒ 溢出恒为 10 > slack 2
⇒ 保底在主角币上被结构性关死：19:58 / 20:03 / 20:08 **连续三轮**、每轮 80 候选、
发布 0，被拦热度 19 / 19 / 15，而 24h 总量只有 52/60（配额还有余量）。

⇒ 度量换成「同一代币在窗口内已保底几篇」：这才是 R956 原本想管的东西
（1.7h 内四次全 BTC），且与档位解耦。状态存 intel 的 `_floor_hits`（`_` 键会被
情报刷新保留），只留窗口内的戳、每币至多 8 个。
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

NOW = datetime(2026, 12, 13, 20, 30, tzinfo=timezone.utc)


def _ago(mins):
    return (NOW - timedelta(minutes=mins)).isoformat()


class TestR961FloorHits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "campaign_intel.json")
        self._orig = (m.CAMPAIGN_INTEL_FILE, m._FLOOR_HITS_KEY,
                      m.TOKEN_CAP_FLOOR_WINDOW_MIN)
        m.CAMPAIGN_INTEL_FILE = self.path
        m._FLOOR_HITS_KEY = "_floor_hits"
        m.TOKEN_CAP_FLOOR_WINDOW_MIN = 120
        self._dry = os.environ.get("DRY_RUN")
        os.environ.pop("DRY_RUN", None)

    def tearDown(self):
        (m.CAMPAIGN_INTEL_FILE, m._FLOOR_HITS_KEY,
         m.TOKEN_CAP_FLOOR_WINDOW_MIN) = self._orig
        if self._dry is not None:
            os.environ["DRY_RUN"] = self._dry

    def _write(self, blob):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(blob, f)

    def _read(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)

    def test_prune_drops_outside_window(self):
        pruned = m._floor_hits_prune({"btc": [_ago(30), _ago(121)]}, now=NOW)
        self.assertEqual(pruned, {"BTC": [_ago(30)]})

    def test_prune_tolerates_garbage(self):
        pruned = m._floor_hits_prune(
            {"btc": ["nope", _ago(5)], "eth": "not-a-list", "xrp": [_ago(1)]}, now=NOW)
        self.assertEqual(sorted(pruned), ["BTC", "XRP"])

    def test_prune_bounds_per_token(self):
        pruned = m._floor_hits_prune({"btc": [_ago(i) for i in range(12)]}, now=NOW)
        self.assertEqual(len(pruned["BTC"]), 8)

    def test_record_appends_for_all_tokens(self):
        self._write({"_feed_health": {"x": 1}})
        m._floor_hits_record(["btc", "XRP"], now=NOW)
        blob = self._read()
        self.assertEqual(sorted(blob["_floor_hits"]), ["BTC", "XRP"])
        self.assertIn("_feed_health", blob, "其他 _ 键不能被吃掉")

    def test_record_prunes_on_write(self):
        self._write({"_floor_hits": {"BTC": [_ago(200)]}})
        m._floor_hits_record(["BTC"], now=NOW)
        self.assertEqual(len(self._read()["_floor_hits"]["BTC"]), 1)

    def test_recent_counts_only_inside_window(self):
        self._write({"_floor_hits": {"BTC": [_ago(10), _ago(60), _ago(300)]}})
        self.assertEqual(m._floor_hits_recent(["BTC"], now=NOW), 2)

    def test_recent_takes_max_across_tokens(self):
        self._write({"_floor_hits": {"BTC": [_ago(1)], "XRP": [_ago(1), _ago(2)]}})
        self.assertEqual(m._floor_hits_recent(["BTC", "XRP"], now=NOW), 2)

    def test_recent_missing_key_is_zero(self):
        self._write({"active_tags": []})
        self.assertEqual(m._floor_hits_recent(["BTC"], now=NOW), 0)
        self.assertEqual(m._floor_hits_recent([], now=NOW), 0)

    def test_record_noop_on_empty(self):
        self._write({})
        m._floor_hits_record([], now=NOW)
        self.assertEqual(self._read(), {})

    def test_dry_run_does_not_write(self):
        self._write({})
        os.environ["DRY_RUN"] = "true"
        m._floor_hits_record(["BTC"], now=NOW)
        self.assertEqual(self._read(), {})

    def test_default_window_is_two_hours(self):
        self.assertEqual(m._env_int("TOKEN_CAP_FLOOR_WINDOW_MIN", 120), 120)
        src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        self.assertIn('_env_int("TOKEN_CAP_FLOOR_WINDOW_MIN", 120)', src)


if __name__ == "__main__":
    unittest.main()
