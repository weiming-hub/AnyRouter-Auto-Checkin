import unittest
from unittest.mock import Mock, patch

import requests
import app


def response(status=200, payload=None, json_error=None):
    result = Mock()
    result.status_code = status
    if json_error:
        result.json.side_effect = json_error
    else:
        result.json.return_value = payload
    return result


class HeaderTests(unittest.TestCase):
    @patch.object(app, "API_TOKEN", "test-token")
    @patch.object(app, "USER_ID", "228814")
    def test_bearer_token_is_added_to_api_headers(self):
        headers = app.build_headers()
        self.assertEqual(headers["Authorization"], "Bearer test-token")
        self.assertEqual(headers["new-api-user"], "228814")


class UserInfoTests(unittest.TestCase):
    def test_success_uses_passed_bearer_header(self):
        session = Mock()
        session.get.return_value = response(payload={"success": True, "data": {"quota": 500000, "id": 228814}})
        headers = {"Authorization": "Bearer test-token"}
        self.assertEqual(app.get_user_info(session, headers)["id"], 228814)
        self.assertEqual(session.get.call_args.kwargs["headers"]["Authorization"], "Bearer test-token")

    def test_auth_failure_is_distinct(self):
        session = Mock()
        session.get.return_value = response(status=401)
        with self.assertRaisesRegex(app.CheckinError, "HTTP 401"):
            app.get_user_info(session, {})

    def test_waf_and_network_not_mislabeled_as_token_failure(self):
        session = Mock()
        session.get.return_value = response(json_error=ValueError("HTML challenge"))
        with self.assertRaisesRegex(app.CheckinError, "未返回 JSON"):
            app.get_user_info(session, {})
        session.get.side_effect = requests.Timeout("sensitive token should never be shown")
        with self.assertRaisesRegex(app.CheckinError, "Timeout") as error:
            app.get_user_info(session, {})
        self.assertNotIn("sensitive token", str(error.exception))


class CheckinTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.headers = {"Authorization": "Bearer test-token"}

    def test_explicit_success_uses_bearer_header_once(self):
        self.session.post.return_value = response(payload={"success": True})
        self.assertTrue(app.do_check_in(self.session, self.headers))
        self.session.post.assert_called_once()
        self.assertEqual(self.session.post.call_args.args[0], f"{app.SITE_URL}/api/user/checkin")
        self.assertEqual(self.session.post.call_args.kwargs["headers"]["Authorization"], "Bearer test-token")

    def test_turnstile_requirement_is_not_bypassed_or_retried(self):
        self.session.post.return_value = response(payload={"success": False, "message": "Turnstile verification required"})
        with self.assertRaisesRegex(app.CheckinError, "未绕过、未重试"):
            app.do_check_in(self.session, self.headers)
        self.session.post.assert_called_once()

    def test_already_checked_is_success(self):
        self.session.post.return_value = response(payload={"success": False, "message": "今日已签到"})
        self.assertTrue(app.do_check_in(self.session, self.headers))
        self.session.post.assert_called_once()

    def test_explicit_failure_overrides_code_zero(self):
        self.session.post.return_value = response(payload={"success": False, "code": 0})
        with self.assertRaises(app.CheckinError):
            app.do_check_in(self.session, self.headers)
        self.session.post.assert_called_once()

    def test_auth_failure_is_not_retried(self):
        self.session.post.return_value = response(status=401)
        with self.assertRaisesRegex(app.CheckinError, "未重试"):
            app.do_check_in(self.session, self.headers)
        self.session.post.assert_called_once()

    def test_html_never_counts_as_success_or_retries(self):
        self.session.post.return_value = response(json_error=ValueError("success in html"))
        with self.assertRaisesRegex(app.CheckinError, "未返回 JSON"):
            app.do_check_in(self.session, self.headers)
        self.session.post.assert_called_once()

    def test_http_failure_is_not_retried(self):
        self.session.post.return_value = response(status=500)
        with self.assertRaisesRegex(app.CheckinError, "HTTP 500"):
            app.do_check_in(self.session, self.headers)
        self.session.post.assert_called_once()

    def test_timeout_is_uncertain_and_not_retried(self):
        self.session.post.side_effect = requests.Timeout("secret")
        with self.assertRaisesRegex(app.CheckinError, "结果未知"):
            app.do_check_in(self.session, self.headers)
        self.session.post.assert_called_once()

    def test_failure_exits_nonzero_and_notifies_without_success_claim(self):
        with patch.object(app, "get_waf_cookies", return_value={}), \
             patch.object(app, "get_user_info", return_value={"quota": 500000, "id": "123"}), \
             patch.object(app, "do_check_in", side_effect=app.CheckinError("签到失败")), \
             patch.object(app, "send_telegram") as notify, \
             patch.object(app, "USER_ID", "123"), \
             patch.object(app, "API_TOKEN", "test-token"):
            with self.assertRaises(SystemExit) as result:
                app.main()
        self.assertEqual(result.exception.code, 1)
        self.assertIn("签到失败", notify.call_args.args[0])
        self.assertNotIn("签到成功或今日已签到", notify.call_args.args[0])

    def test_user_id_mismatch_stops_before_sign_in_post(self):
        with patch.object(app, "get_waf_cookies", return_value={}), \
             patch.object(app.requests, "Session", return_value=self.session), \
             patch.object(app, "get_user_info", return_value={"id": "999", "quota": 1}), \
             patch.object(app, "USER_ID", "228814"), \
             patch.object(app, "API_TOKEN", "test-token"):
            with self.assertRaisesRegex(app.CheckinError, "不匹配"):
                app.run_checkin()
        self.session.post.assert_not_called()

    def test_missing_token_is_rejected_before_network(self):
        with patch.object(app, "get_waf_cookies") as waf, \
             patch.object(app, "USER_ID", "123"), \
             patch.object(app, "API_TOKEN", ""):
            with self.assertRaisesRegex(app.CheckinError, "API_TOKEN"):
                app.run_checkin()
        waf.assert_not_called()


if __name__ == "__main__":
    unittest.main()
