# -*- coding: utf-8 -*-
"""R933：GitHub Issue 告警兜底的幂等与安全测试。"""
import json
import os
import sys
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import github_issue_alert as gia


class _Resp:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestGitHubIssueAlert(unittest.TestCase):
    def test_create_when_no_open_issue(self):
        with patch.object(gia.urllib.request, "urlopen",
                          side_effect=[_Resp({"items": []}), _Resp({"number": 7})]) as u:
            out = gia.upsert_alert_issue("tok", "o/r", "daily-report-delivery",
                                         "日报通知通道失效", "主通道失败")
        self.assertEqual(out["number"], 7)
        search_req = u.call_args_list[0].args[0]
        create_req = u.call_args_list[1].args[0]
        self.assertEqual(search_req.method, "GET")
        self.assertIn("/search/issues?", search_req.full_url)
        self.assertEqual(create_req.method, "POST")
        self.assertTrue(create_req.full_url.endswith("/repos/o/r/issues"))
        body = json.loads(create_req.data.decode("utf-8"))
        self.assertEqual(body["title"], "[ops-alert] 日报通知通道失效")
        self.assertIn("<!-- zcode-ops-alert:daily-report-delivery -->", body["body"])
        self.assertIn("主通道失败", body["body"])

    def test_update_existing_issue_instead_of_duplicate(self):
        existing = {"number": 9, "body": "<!-- zcode-ops-alert:daily-report-delivery -->"}
        with patch.object(gia.urllib.request, "urlopen",
                          side_effect=[_Resp({"items": [existing]}), _Resp({"number": 9})]) as u:
            gia.upsert_alert_issue("tok", "o/r", "daily-report-delivery",
                                   "日报通知通道失效", "仍然失败")
        req = u.call_args_list[1].args[0]
        self.assertEqual(req.method, "PATCH")
        self.assertTrue(req.full_url.endswith("/repos/o/r/issues/9"))
        self.assertNotIn("state", json.loads(req.data.decode("utf-8")))

    def test_close_existing_issue(self):
        existing = {"number": 11, "body": "<!-- zcode-ops-alert:daily-report-delivery -->"}
        with patch.object(gia.urllib.request, "urlopen",
                          side_effect=[_Resp({"items": [existing]}), _Resp({"number": 11})]) as u:
            self.assertTrue(gia.close_alert_issue("tok", "o/r", "daily-report-delivery",
                                                  "日报通知通道失效"))
        req = u.call_args_list[1].args[0]
        self.assertEqual(req.method, "PATCH")
        self.assertEqual(json.loads(req.data.decode("utf-8"))["state"], "closed")

    def test_close_absent_issue_is_success_without_write(self):
        with patch.object(gia.urllib.request, "urlopen",
                          return_value=_Resp({"items": []})) as u:
            self.assertTrue(gia.close_alert_issue("tok", "o/r", "daily-report-delivery",
                                                  "日报通知通道失效"))
        self.assertEqual(u.call_count, 1)

    def test_missing_env_is_noop(self):
        with patch.dict(os.environ, {}, clear=True), \
             patch.object(gia.urllib.request, "urlopen") as u:
            self.assertFalse(gia.upsert_from_env("k", "t", "d"))
            self.assertFalse(gia.close_from_env("k", "t"))
        u.assert_not_called()

    def test_detail_redacts_urls_and_control_chars(self):
        safe = gia._clean_detail("see https://user:secret@example.com/hook\nnow")
        self.assertNotIn("secret", safe)
        self.assertNotIn("https://", safe)
        self.assertIn("[url]", safe)
        self.assertNotIn("\n", safe)

    def test_invalid_alert_key_rejected_before_network(self):
        with patch.object(gia.urllib.request, "urlopen") as u:
            with self.assertRaises(ValueError):
                gia.upsert_alert_issue("tok", "o/r", "bad key -->", "t")
        u.assert_not_called()

    def test_title_is_stable_and_bounded(self):
        title = gia._title("x" * 400)
        self.assertTrue(title.startswith("[ops-alert] "))
        self.assertLessEqual(len(title), 256)

    def test_title_quotes_do_not_break_search_query(self):
        with patch.object(gia.urllib.request, "urlopen",
                          side_effect=[_Resp({"items": []}), _Resp({"number": 1})]) as u:
            gia.upsert_alert_issue("tok", "o/r", "k", '告警 "quoted"', "d")
        url = u.call_args_list[0].args[0].full_url
        query = gia.urllib.parse.parse_qs(gia.urllib.parse.urlparse(url).query)["q"][0]
        self.assertIn('in:title "[ops-alert] 告警  quoted "', query)

    def test_api_error_propagates_to_caller(self):
        with patch.object(gia.urllib.request, "urlopen", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                gia.upsert_alert_issue("tok", "o/r", "k", "t")


if __name__ == "__main__":
    unittest.main()
