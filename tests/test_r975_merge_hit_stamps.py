# -*- coding: utf-8 -*-
"""R975：`_floor_hits` / `_bypass_hits` 的合并必须并集，不能"取较长 list"。

生产实录（12-20 origin campaign_intel.json）：`_floor_hits` 里 BTC 还是 12-13 的两条、
SOL 12-14、USDC 12-17 —— 当天 **11 次保底放行**，state 里一条 12-20 的都没有。
根因：main 写前按窗口 prune ⇒ 本地列表比远端旧列表短 ⇒ 通用 `merge_state` 的
`len(va) >= len(vb)` 规则选远端 ⇒ **新时间戳永远写不进去** ⇒ `_floor_hits_recent` 恒 0
⇒ R961/R963 的节奏窗口从未生效（denied 计数至今全 0）。
"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import git_state_merge as gsm


class TestR975HitStampsMerge(unittest.TestCase):
    def test_union_dedupes_and_uppercases(self):
        out = gsm._merge_hit_stamps(
            {"BTC": ["2026-12-13T20:43:41+00:00"]},
            {"btc": ["2026-12-20T00:05:00+00:00", "2026-12-13T20:43:41+00:00"]})
        self.assertEqual(out["BTC"], ["2026-12-13T20:43:41+00:00",
                                      "2026-12-20T00:05:00+00:00"])

    def test_keeps_latest_eight_sorted(self):
        a = {"BTC": ["%02d" % i for i in range(10)]}
        b = {"BTC": ["20"]}
        self.assertEqual(gsm._merge_hit_stamps(a, b)["BTC"],
                         ["03", "04", "05", "06", "07", "08", "09", "20"])

    def test_tolerates_garbage(self):
        out = gsm._merge_hit_stamps({"BTC": "not-a-list", "ETH": ["x"]}, None)
        self.assertEqual(out, {"ETH": ["x"]})

    def test_merge_intel_keeps_new_local_stamp(self):
        """端到端：远端旧列表更长、本地按窗口剪枝后只剩一条 → 新的那条必须活下来"""
        remote = {"last_updated": "2026-12-19T10:00:00+00:00",
                  "_floor_hits": {"BTC": ["2026-12-13T20:43:41+00:00",
                                          "2026-12-13T21:43:39+00:00"]}}
        local = {"last_updated": "2026-12-20T00:05:00+00:00",
                 "_floor_hits": {"BTC": ["2026-12-20T00:05:00+00:00"]}}
        with tempfile.TemporaryDirectory() as d:
            snap = os.path.join(d, "snap")
            os.makedirs(snap)
            rp = os.path.join(d, "campaign_intel.json")
            lp = os.path.join(snap, "campaign_intel.json")
            with open(rp, "w", encoding="utf-8") as f:
                json.dump(remote, f)
            with open(lp, "w", encoding="utf-8") as f:
                json.dump(local, f)
            self.assertTrue(gsm.merge_intel(lp, rp))
            merged = json.load(open(rp, encoding="utf-8"))
        self.assertIn("2026-12-20T00:05:00+00:00", merged["_floor_hits"]["BTC"],
                      "新时间戳必须并入（旧值不能被 len 规则复活掉）")

    def test_merge_intel_same_for_bypass_hits(self):
        remote = {"last_updated": "2026-12-19T10:00:00+00:00",
                  "_bypass_hits": {"BTC": ["2026-12-19T11:44:13+00:00"]}}
        local = {"last_updated": "2026-12-20T06:58:00+00:00",
                 "_bypass_hits": {"BTC": ["2026-12-20T06:58:46+00:00"]}}
        with tempfile.TemporaryDirectory() as d:
            snap = os.path.join(d, "snap")
            os.makedirs(snap)
            rp = os.path.join(d, "campaign_intel.json")
            lp = os.path.join(snap, "campaign_intel.json")
            with open(rp, "w", encoding="utf-8") as f:
                json.dump(remote, f)
            with open(lp, "w", encoding="utf-8") as f:
                json.dump(local, f)
            gsm.merge_intel(lp, rp)
            merged = json.load(open(rp, encoding="utf-8"))
        got = merged["_bypass_hits"]["BTC"]
        self.assertIn("2026-12-20T06:58:46+00:00", got)
        self.assertIn("2026-12-19T11:44:13+00:00", got)


if __name__ == "__main__":
    unittest.main()
