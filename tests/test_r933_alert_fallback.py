# -*- coding: utf-8 -*-
"""R933：日报与主 Notifier 的 GitHub Issue 兜底接线测试。"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _daily_report():
    spec = importlib.util.spec_from_file_location(
        "daily_report_r933", os.path.join(ROOT, "scripts", "daily_report.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestR933DailyReportIssueFallback(unittest.TestCase):
    def setUp(self):
        self.dr = _daily_report()
        self.tmp = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False,
                                               encoding="utf-8")
        self.tmp.write(json.dumps({"outcome": "run_summary", "sent_24h": 3,
                                   "max_daily_posts": 60, "candidates": 10,
                                   "published": 1}) + "\n")
        self.tmp.close()
        self.old_argv = sys.argv
        self.old_env = dict(os.environ)

    def tearDown(self):
        sys.argv = self.old_argv
        os.environ.clear()
        os.environ.update(self.old_env)
        os.unlink(self.tmp.name)

    def _run(self, *args):
        # ★ R959：这些用例测的是**发送行为**，与"今天是否已报过"无关；哨兵按墙上
        #   时钟会直接跳过（生产每天都有成功运行）⇒ 一律 --force。
        sys.argv = ["daily_report.py", "--metrics", self.tmp.name, "--force", *args]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            self.dr.main()
        return buf.getvalue()

    def test_missing_webhook_uses_issue_fallback(self):
        os.environ.pop("DINGTALK_WEBHOOK_URL", None)
        os.environ.pop("WEBHOOK_URL", None)
        with patch.object(self.dr.github_issue_alert, "upsert_from_env", return_value=True) as up:
            out = self._run()
        up.assert_called_once()
        self.assertIn("GitHub Issue 兜底已送达", out)
        self.assertIn("::warning::", out)

    def test_issue_api_exception_does_not_break_report(self):
        os.environ.pop("DINGTALK_WEBHOOK_URL", None)
        os.environ.pop("WEBHOOK_URL", None)
        with patch.object(self.dr.github_issue_alert, "upsert_from_env",
                          side_effect=OSError("boom")):
            out = self._run()
        self.assertIn("GitHub Issue 兜底告警失败: OSError", out)
        self.assertIn("::warning::", out)

    def test_all_external_channels_failed_uses_issue_once(self):
        os.environ["DINGTALK_WEBHOOK_URL"] = "https://main.invalid/hook"
        os.environ["WEBHOOK_URL"] = "https://fallback.invalid/hook"
        with patch.object(self.dr, "send_dingtalk", side_effect=RuntimeError("bad")), \
             patch.object(self.dr.github_issue_alert, "upsert_from_env", return_value=True) as up:
            out = self._run()
        up.assert_called_once()
        self.assertIn("主通道与兜底通道均失败", out)
        self.assertIn("GitHub Issue 兜底已送达", out)

    def test_success_closes_issue_without_creating(self):
        os.environ["DINGTALK_WEBHOOK_URL"] = "https://main.invalid/hook"
        with patch.object(self.dr, "send_dingtalk", return_value='{"errcode":0}'), \
             patch.object(self.dr.github_issue_alert, "upsert_from_env") as up, \
             patch.object(self.dr.github_issue_alert, "close_from_env") as close:
            self._run()
        up.assert_not_called()
        close.assert_called_once()

    def test_dry_run_has_no_issue_side_effect(self):
        os.environ.pop("DINGTALK_WEBHOOK_URL", None)
        os.environ.pop("WEBHOOK_URL", None)
        with patch.object(self.dr.github_issue_alert, "upsert_from_env") as up, \
             patch.object(self.dr.github_issue_alert, "close_from_env") as close:
            self._run("--dry-run")
        up.assert_not_called()
        close.assert_not_called()


class TestR933WorkflowContract(unittest.TestCase):
    def test_both_workflows_have_issue_write_and_token(self):
        for name in ("auto_post.yml", "daily_report.yml"):
            text = open(os.path.join(ROOT, ".github", "workflows", name),
                        encoding="utf-8").read()
            self.assertIn("issues: write", text, name)
            self.assertIn("GH_TOKEN: ${{ github.token }}", text, name)

    def test_daily_report_does_not_skip_issue_fallback_when_no_dingtalk(self):
        text = open(os.path.join(ROOT, ".github", "workflows", "daily_report.yml"),
                    encoding="utf-8").read()
        self.assertNotIn('if [ -z "$DINGTALK_WEBHOOK_URL" ]', text)
        self.assertIn("python scripts/daily_report.py --hours 24", text)


class TestR933NotifierIssueFallback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import main as m
        cls.m = m

    def setUp(self):
        self.m.Notifier._alert_seen_in_process.clear()
        self.m.Notifier._dropped_error_titles.clear()

    def test_no_channel_issue_success_counts_as_delivered(self):
        with patch.object(self.m.Notifier, "_alert_in_cooldown", return_value=False), \
             patch.object(self.m.Notifier, "_alert_seen_this_run", return_value=False), \
             patch.object(self.m.Notifier, "_any_channel_configured", return_value=False), \
             patch.object(self.m.Notifier, "_issue_fallback", return_value=True) as issue, \
             patch.object(self.m.Notifier, "_alert_mark") as mark, \
             patch.object(self.m, "append_metrics") as metric:
            self.m.Notifier.send_notification("t", "m", is_error=True)
        issue.assert_called_once()
        mark.assert_called_once_with("t")
        self.assertEqual(metric.call_args.args[0]["outcome"], "alert_delivered_github_issue")
        self.assertEqual(self.m.Notifier._dropped_error_titles, [])

    def test_no_channel_issue_failure_still_records_dropped(self):
        with patch.object(self.m.Notifier, "_alert_in_cooldown", return_value=False), \
             patch.object(self.m.Notifier, "_alert_seen_this_run", return_value=False), \
             patch.object(self.m.Notifier, "_any_channel_configured", return_value=False), \
             patch.object(self.m.Notifier, "_issue_fallback", return_value=False), \
             patch.object(self.m, "append_metrics") as metric:
            self.m.Notifier.send_notification("t", "m", is_error=True)
        self.assertEqual(metric.call_args.args[0]["outcome"], "alert_dropped_no_channel")
        self.assertEqual(self.m.Notifier._dropped_error_titles, ["t"])

    def test_issue_api_exception_does_not_break_notifier(self):
        with patch.object(self.m.Notifier, "_alert_in_cooldown", return_value=False), \
             patch.object(self.m.Notifier, "_alert_seen_this_run", return_value=False), \
             patch.object(self.m.Notifier, "_any_channel_configured", return_value=False), \
             patch.object(self.m._github_issue_alert, "upsert_from_env",
                          side_effect=OSError("boom")), \
             patch.object(self.m, "append_metrics") as metric:
            self.m.Notifier.send_notification("t", "m", is_error=True)
        self.assertEqual(metric.call_args.args[0]["outcome"], "alert_dropped_no_channel")

    def test_external_all_failed_uses_issue_then_marks_cooldown(self):
        with patch.dict(os.environ, {"SERVERCHAN_KEY": "x"}), \
             patch.object(self.m.Notifier, "_alert_in_cooldown", return_value=False), \
             patch.object(self.m.Notifier, "_alert_seen_this_run", return_value=False), \
             patch.object(self.m.Notifier, "_any_channel_configured", return_value=True), \
             patch.object(self.m.Notifier, "_deliver", return_value=False), \
             patch.object(self.m.Notifier, "_issue_fallback", return_value=True) as issue, \
             patch.object(self.m.Notifier, "_alert_mark") as mark, \
             patch.object(self.m, "append_metrics"):
            self.m.Notifier.send_notification("t", "m", is_error=True)
        issue.assert_called_once()
        mark.assert_called_once_with("t")

    def test_external_success_closes_issue_without_fallback(self):
        with patch.dict(os.environ, {"SERVERCHAN_KEY": "x"}), \
             patch.object(self.m.Notifier, "_alert_in_cooldown", return_value=False), \
             patch.object(self.m.Notifier, "_alert_seen_this_run", return_value=False), \
             patch.object(self.m.Notifier, "_any_channel_configured", return_value=True), \
             patch.object(self.m.Notifier, "_deliver", return_value=True), \
             patch.object(self.m.Notifier, "_issue_fallback") as issue, \
             patch.object(self.m.Notifier, "_issue_recover") as recover, \
             patch.object(self.m.Notifier, "_alert_mark"):
            self.m.Notifier.send_notification("t", "m", is_error=True)
        issue.assert_not_called()
        recover.assert_called_once_with("t")


if __name__ == "__main__":
    unittest.main()
