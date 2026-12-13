# -*- coding: utf-8 -*-
"""R952：钉钉 token 失效是配置级失败 —— 不重试，并让运营侧每轮看见一次。

生产实录（12-13 14:19Z）：WEBHOOK_URL 的钉钉 token 返回 `errcode 300005 token is not exist`，
`_deliver` 仍 sleep 2s 再试一次（每篇帖子 ~3s 白烧、结果必然同败），而且失败只落一条
WARNING —— 错误路径有 R933 的 Issue 兜底，**成功通知没有**，死 token 可以静默很多天。
"""
import os
import sys
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import main as m


class _Resp:
    def __init__(self, body, text=None):
        self._body = body
        self.text = text if text is not None else str(body)

    def raise_for_status(self):
        return None

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _permanent():
    raise m.NotifyPermanentError("钉钉返回业务错误: token is not exist")


class TestR952NotifyPermanent(unittest.TestCase):
    def setUp(self):
        m.Notifier._webhook_perm_failed = False
        m.Notifier._perm_reported_this_run = False
        m.Notifier._dropped_error_titles = []

    def test_permanent_error_not_retried(self):
        calls = []
        sleeps = []
        with patch.object(m.time, "sleep", side_effect=sleeps.append):
            ok = m.Notifier._deliver("Webhook", lambda: (calls.append(1), _permanent()))
        self.assertFalse(ok)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps, [])

    def test_transient_error_still_retried(self):
        calls = []
        sleeps = []

        def boom():
            calls.append(1)
            raise ValueError("timeout")

        with patch.object(m.time, "sleep", side_effect=sleeps.append):
            ok = m.Notifier._deliver("Webhook", boom)
        self.assertFalse(ok)
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [2])

    def test_300005_marks_perm_flag(self):
        with patch.dict(os.environ, {"WEBHOOK_URL": "https://hook"}, clear=True), \
                patch.object(m.Notifier, "_issue_fallback", return_value=True), \
                patch.object(m, "append_metrics"), \
                patch.object(m.time, "sleep"), \
                patch.object(m.requests, "post",
                             return_value=_Resp({"errcode": 300005, "errmsg": "token is not exist"})):
            m.Notifier.send_notification("标题", "正文", is_error=False)
        self.assertTrue(m.Notifier._webhook_perm_failed)

    def test_success_perm_failure_opens_issue_once_per_run(self):
        issue = []
        with patch.dict(os.environ, {"WEBHOOK_URL": "https://hook"}, clear=True), \
                patch.object(m.Notifier, "_issue_fallback",
                             side_effect=lambda *a, **k: issue.append(a) or True), \
                patch.object(m, "append_metrics"), \
                patch.object(m.time, "sleep"), \
                patch.object(m.requests, "post",
                             return_value=_Resp({"errcode": 300005, "errmsg": "token is not exist"})):
            m.Notifier.send_notification("帖子 A", "正文", is_error=False)
            m.Notifier.send_notification("帖子 B", "正文", is_error=False)
        self.assertEqual(len(issue), 1, "每轮只提示一次，避免每篇帖子建一条 Issue")

    def test_transient_webhook_error_does_not_open_issue(self):
        issue = []
        with patch.dict(os.environ, {"WEBHOOK_URL": "https://hook"}, clear=True), \
                patch.object(m.Notifier, "_issue_fallback",
                             side_effect=lambda *a, **k: issue.append(a) or True), \
                patch.object(m, "append_metrics"), \
                patch.object(m.time, "sleep"), \
                patch.object(m.requests, "post",
                             return_value=_Resp({"errcode": 310000, "errmsg": "keyword"})):
            m.Notifier.send_notification("标题", "正文", is_error=False)
        self.assertEqual(issue, [])
        self.assertFalse(m.Notifier._webhook_perm_failed)

    def test_ok_webhook_delivers(self):
        with patch.dict(os.environ, {"WEBHOOK_URL": "https://hook"}, clear=True), \
                patch.object(m.Notifier, "_issue_fallback",
                             side_effect=AssertionError("不该走兜底")), \
                patch.object(m, "append_metrics"), \
                patch.object(m.requests, "post", return_value=_Resp({"errcode": 0, "errmsg": "ok"})):
            m.Notifier.send_notification("标题", "正文", is_error=False)
        self.assertFalse(m.Notifier._webhook_perm_failed)


if __name__ == "__main__":
    unittest.main()
