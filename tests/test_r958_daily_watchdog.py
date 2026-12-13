# -*- coding: utf-8 -*-
"""R958：日报停止运行要能被人知道。

12-13 的实测：日报 cron 是 `23 8 * * *`（UTC），当天 08:23Z 到 18:07Z 近 10 小时
**一次都没投递**（当天只有 00:16Z 那条）；更早 10 天的实际落点从 17:16 漂到
20:36 / 23:31 / 01:40 / 00:16 —— 声明的时刻早就不作数。

而日报此前完全没人看着：调度看门狗只测发帖心跳；它的唯一推送通道（钉钉）token
已死（300005，R952），Issue 兜底也只在**它跑起来**时才刷新 ⇒ 不跑就没更新、
没更新就没信号（缺席即隐形）。
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import importlib
wd = importlib.import_module("scripts.schedule_watchdog")

MAX_AGE = 26 * 60


def _runs(hours_ago, status="completed", event="schedule"):
    now = datetime.now(timezone.utc)
    return [{"status": status, "event": event,
             "createdAt": (now - timedelta(hours=hours_ago)).isoformat()}]


class TestR958DailyWatchdog(unittest.TestCase):
    def test_fresh_daily_run_silent(self):
        self.assertEqual(
            wd.evaluate_daily(_runs(2), datetime.now(timezone.utc), MAX_AGE), "")

    def test_within_grace_silent(self):
        # 25h < 26h：GitHub 调度漂移可达 8~10h，宽限期不能被漂移打成假火警
        self.assertEqual(
            wd.evaluate_daily(_runs(25), datetime.now(timezone.utc), MAX_AGE), "")

    def test_stale_daily_run_alerts_with_age(self):
        msg = wd.evaluate_daily(_runs(30), datetime.now(timezone.utc), MAX_AGE,
                                repair="gh workflow run daily_report.yml")
        self.assertIn("30.0 小时没有成功运行", msg)
        self.assertIn("26h", msg)
        # 必须带修复命令——运维看到报警要能直接照做
        self.assertIn("gh workflow run daily_report.yml", msg)
        self.assertIn("完全静默", msg)

    def test_no_history_silent(self):
        # 新建/下线过的 workflow 没有运行记录，不该喊
        self.assertEqual(wd.evaluate_daily([], datetime.now(timezone.utc), MAX_AGE), "")

    def test_newest_completed_wins_and_inprogress_ignored(self):
        now = datetime.now(timezone.utc)
        runs = [
            {"status": "in_progress", "createdAt": now.isoformat()},
            {"status": "completed",
             "createdAt": (now - timedelta(hours=3)).isoformat()},
            {"status": "completed",
             "createdAt": (now - timedelta(hours=40)).isoformat()},
        ]
        self.assertEqual(wd.evaluate_daily(runs, now, MAX_AGE), "")

    def test_manual_dispatch_counts_as_refresh(self):
        # 钉钉/调度坏掉时人工 dispatch 是合法修复 ⇒ 不能被当成"没跑"
        self.assertEqual(
            wd.evaluate_daily(_runs(1, event="workflow_dispatch"),
                              datetime.now(timezone.utc), MAX_AGE), "")

    def test_targets_wired_with_repair_command(self):
        names = {t[0]: t for t in wd.DAILY_WATCH_TARGETS}
        self.assertIn("daily_report.yml", names)
        _wf, _max_age, _repair = names["daily_report.yml"]
        self.assertGreaterEqual(_max_age, 24 * 60, "阈值短于一天会天天假火警")
        self.assertIn("daily_report.yml", _repair)


if __name__ == "__main__":
    unittest.main()