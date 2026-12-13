# -*- coding: utf-8 -*-
"""R959：日报只有一条日 cron，丢了就整天没有快照。

实测（GH 运行历史）：11-27 起的 17 天里，**12-01 / 12-10 两天整日无任何运行**，
其余天的落点也从声明的 08:23Z 漂到 17:16 / 20:36 / 23:31 / 01:40 / 00:16
——GitHub 调度投递会静默丢点，且它不跑就没有任何信号（R958 之前连看门狗都没有）。

本轮：① 加第二条冗余 cron（14:23Z）兜住丢点；② 两条都成功时用哨兵挡住第二份。
哨兵以 GitHub 运行历史为真相源（同 R61 看门狗"不依赖落盘状态"的约束），
查询失败一律照发（宁多勿漏）。
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import importlib.util

_spec = importlib.util.spec_from_file_location(
    "daily_report", os.path.join(ROOT, "scripts", "daily_report.py"))
dr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dr)

WORKFLOW = os.path.join(ROOT, ".github", "workflows", "daily_report.yml")


def _run(created, status="completed", conclusion="success"):
    return {"createdAt": created, "status": status, "conclusion": conclusion}


class TestR959ReportOncePerDay(unittest.TestCase):
    NOW = datetime(2026, 12, 14, 15, 0, 0, tzinfo=timezone.utc)

    def test_success_earlier_today_counts(self):
        runs = [_run("2026-12-14T08:30:00Z")]
        self.assertEqual(dr._runs_today(runs, self.NOW), 1)

    def test_other_day_does_not_count(self):
        runs = [_run("2026-12-13T23:59:00Z"), _run("2026-12-12T08:30:00Z")]
        self.assertEqual(dr._runs_today(runs, self.NOW), 0)

    def test_in_progress_self_not_counted(self):
        runs = [_run("2026-12-14T14:59:00Z", status="in_progress", conclusion=None)]
        self.assertEqual(dr._runs_today(runs, self.NOW), 0)

    def test_failed_run_does_not_block_retry(self):
        # 失败的一轮没送出报告 ⇒ 冗余槽必须照发
        runs = [_run("2026-12-14T08:30:00Z", conclusion="failure")]
        self.assertEqual(dr._runs_today(runs, self.NOW), 0)

    def test_empty_and_none_safe(self):
        self.assertEqual(dr._runs_today([], self.NOW), 0)
        self.assertEqual(dr._runs_today(None, self.NOW), 0)

    def test_utc_day_boundary(self):
        # 昨天 23:59Z 与今天 00:01Z：UTC 口径下分属两天（用本地时区会误判）
        runs = [_run("2026-12-14T00:01:00Z")]
        self.assertEqual(dr._runs_today(runs, datetime(2026, 12, 14, 12, 0,
                                                       tzinfo=timezone.utc)), 1)
        self.assertEqual(dr._runs_today([_run("2026-12-13T23:59:00Z")],
                                        datetime(2026, 12, 14, 0, 30,
                                                 tzinfo=timezone.utc)), 0)

    def test_workflow_has_two_slots_and_actions_read(self):
        wf = open(WORKFLOW, encoding="utf-8").read()
        self.assertIn("23 8 * * *", wf)
        self.assertIn("23 14 * * *", wf)
        # 显式 permissions 会关掉默认权限；不补 actions:read 时 gh run list 403，
        # 哨兵将永远走"查询失败⇒照发"，去重静默失效
        self.assertIn("actions: read", wf)

    def test_force_flag_exists(self):
        src = open(os.path.join(ROOT, "scripts", "daily_report.py"),
                   encoding="utf-8").read()
        self.assertIn("--force", src)
        self.assertIn("_already_sent_today", src)

    def test_subprocess_imported(self):
        # 生产实测踩到：哨兵第一版没 import subprocess ⇒ 每次 NameError，被
        # except 吞成"查询失败⇒照发"，去重静默全失效（run 起来只多一行日志）。
        src = open(os.path.join(ROOT, "scripts", "daily_report.py"),
                   encoding="utf-8").read()
        self.assertIn("import subprocess", src)


if __name__ == "__main__":
    unittest.main()