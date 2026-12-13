# -*- coding: utf-8 -*-
"""R945：浏览加权基线的 as_of 必须能被运行时看见。

读侧只按 min_n 过滤、不看 as_of，日志原先只有「N 币有基线」；文件是手工导出件，
停更时陈旧数据静默驱动排序（R818 只补了日报侧）。这里锁元数据读取的边界行为。
"""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m


def _write(payload):
    fd, p = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        if isinstance(payload, str):
            f.write(payload)
        else:
            json.dump(payload, f)
    return p


class TestR945EngagementFreshness(unittest.TestCase):
    def test_reads_as_of_and_age(self):
        old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=10, hours=2)
        p = _write({"as_of": old.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z", "tokens": {}})
        try:
            as_of, age_h = m.NewsFetcher._load_token_engagement_meta(p)
        finally:
            os.unlink(p)
        self.assertTrue(as_of)
        self.assertAlmostEqual(age_h, 242.0, delta=1.0)

    def test_non_utc_offset_is_converted(self):
        # 同一时刻写成 +08:00 墙钟；不换算的话年龄会被凭空少算 8 小时
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        local = now.astimezone(dt.timezone(dt.timedelta(hours=8)))
        p = _write({"as_of": local.isoformat(), "tokens": {}})
        try:
            _, age_h = m.NewsFetcher._load_token_engagement_meta(p)
        finally:
            os.unlink(p)
        self.assertAlmostEqual(age_h, 0.0, delta=0.2)

    def test_missing_file_is_none(self):
        self.assertEqual(
            m.NewsFetcher._load_token_engagement_meta("/no/such/file.json"), (None, None))

    def test_missing_or_bad_as_of_is_none(self):
        for payload in ({"tokens": {}}, {"as_of": ""}, {"as_of": "not-a-date"}, "[]"):
            p = _write(payload)
            try:
                self.assertEqual(
                    m.NewsFetcher._load_token_engagement_meta(p), (None, None), payload)
            finally:
                os.unlink(p)

    def test_future_as_of_clamps_to_zero(self):
        fut = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=5)
        p = _write({"as_of": fut.isoformat(), "tokens": {}})
        try:
            _, age_h = m.NewsFetcher._load_token_engagement_meta(p)
        finally:
            os.unlink(p)
        self.assertEqual(age_h, 0.0)

    def test_run_log_line_carries_as_of(self):
        import inspect
        src = inspect.getsource(m)
        self.assertIn("_load_token_engagement_meta()", src)
        self.assertIn("币有基线{_eng_age_txt}", src)


if __name__ == "__main__":
    unittest.main()
