# -*- coding: utf-8 -*-
"""R977：`_count_since` 的高浏览窗内核与 `_in_low_hour_pref_window` 统一（08–10）。

旧实现（R662）在 `_count_since` 里硬编码 `6 <= bj_hour < 12`；
R706 把窗口收窄到 09-12、R973 改到 08-10 都没同步到这里 ⇒
`LOW_HOUR_CAP` 外层闸门用 08-10、内层 low_hour_sent 却按 6-12 数（R643 同族）。
"""
import inspect
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m


class TestR977WindowKernel(unittest.TestCase):
    def test_no_hardcoded_6_12_window_left_in_main(self):
        src = inspect.getsource(m)
        self.assertNotIn("6 <= bj_hour < 12", src,
                         "_count_since 不应再有 6-12 硬编码窗口")

    def test_kernel_calls_single_window_impl(self):
        src = inspect.getsource(m.CacheManager._count_since)
        self.assertIn("_in_low_hour_pref_window(ts)", src)

    def test_count_matches_in_low_hour_pref_window(self):
        # 对 24 个北京小时逐个验证：count_since_in_window(True) 只认 08–10
        import json
        import tempfile
        now = datetime.now(timezone.utc)
        items = []
        for bj in range(24):
            # 放在 1 小时前附近（24h 窗口内）
            t = now - timedelta(hours=1)
            # 造一个 sent_at 其北京小时 == bj：用 UTC 小时 = (bj-8)%24 且不越窗
            ts = t.replace(tzinfo=None)
            # 用当天或前一天的 12:00 之类锚不好控制；直接用 now 的日期拼
            base = now.replace(minute=0, second=0, microsecond=0)
            # 取一个在窗口内的时间：现在 - 1h 减到目标小时
            h_utc = (bj - 8) % 24
            cand = base.replace(hour=h_utc)
            if cand > now:
                cand -= timedelta(days=1)
            items.append({"id": str(bj), "title": "t", "source": "s",
                          "sent_at": cand.isoformat()})
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as f:
            json.dump({"sent_ids": items}, f)
            path = f.name
        try:
            mgr = m.CacheManager(path)
            pref = mgr.count_since_in_window(24, True)
            low = mgr.count_since_in_window(24, False)
            self.assertEqual(pref + low, mgr.count_since(24))
            self.assertEqual(pref, 2, "只有北京 8、9 点算高浏览窗（R973/R977）")
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
