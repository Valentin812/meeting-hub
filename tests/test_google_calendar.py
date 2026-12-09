# -*- coding: utf-8 -*-
"""Google Calendar OAuth: local credentials, token requests and readable errors."""
import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

import google_calendar as cal


class GoogleCalendarTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.calendar = cal.GoogleCalendar(Path(self.temp.name) / "token.bin", "")

    def test_bundled_credentials_survive_unreadable_old_import(self):
        (Path(self.temp.name) / "google_calendar_oauth.bin").write_bytes(b"broken")
        with patch.object(cal, "DEFAULT_CLIENT_SECRET", "bundled-secret"), \
             patch.object(cal, "_protect", side_effect=cal.CalendarError("cannot decrypt")):
            calendar = cal.GoogleCalendar(Path(self.temp.name) / "token.bin", "")
        self.assertTrue(calendar.credentials_ready)
        self.assertEqual(calendar.credentials_error, "")

    def test_bundled_credentials_ignore_old_client_id_setting(self):
        with patch.object(cal, "DEFAULT_CLIENT_SECRET", "bundled-secret"):
            calendar = cal.GoogleCalendar(Path(self.temp.name) / "old-setting-token.bin",
                                          "old-client.apps.googleusercontent.com")
        self.assertEqual(calendar.client_id, cal.DEFAULT_CLIENT_ID)
        self.assertEqual(calendar.client_secret, "bundled-secret")

    def test_bundled_credentials_connect_without_importing_json(self):
        with patch.object(cal, "DEFAULT_CLIENT_SECRET", "bundled-secret"):
            calendar = cal.GoogleCalendar(Path(self.temp.name) / "bundled-token.bin", "")
        self.assertTrue(calendar.credentials_ready)
        sent = {}

        def browser_open(url):
            params = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            redirect = params["redirect_uri"][0]
            callback = redirect + "?state=" + params["state"][0] + "&code=test-code"
            threading.Thread(target=lambda: urllib.request.urlopen(callback, timeout=5).close(), daemon=True).start()
            return True

        def post(_url, values):
            sent.update(values)
            return {"access_token": "access", "refresh_token": "refresh", "expires_in": 3600}

        with patch.object(cal.webbrowser, "open", side_effect=browser_open), \
             patch.object(calendar, "_post_form", side_effect=post), \
             patch.object(calendar, "_save_tokens"):
            calendar.connect()
        self.assertEqual(sent["client_secret"], "bundled-secret")
        self.assertEqual(sent["client_id"], cal.DEFAULT_CLIENT_ID)

    def test_imports_desktop_credentials_and_refreshes_with_secret(self):
        source = Path(self.temp.name) / "client.json"
        source.write_text(json.dumps({"installed": {
            "client_id": "desktop.apps.googleusercontent.com",
            "client_secret": "local-secret"}}), encoding="utf-8")
        with patch.object(cal, "_protect", side_effect=lambda data, decrypt=False: data):
            self.calendar.import_credentials(source)
            other = cal.GoogleCalendar(Path(self.temp.name) / "token.bin", "")
        self.assertTrue(other.credentials_ready)
        self.assertEqual(other.client_id, "desktop.apps.googleusercontent.com")
        with patch.object(other, "_saved_tokens", return_value={"refresh_token": "saved-refresh"}), \
             patch.object(other, "_post_form", return_value={"access_token": "new-access", "expires_in": 3600}) as post:
            self.assertEqual(other._token(), "new-access")
        values = post.call_args.args[1]
        self.assertEqual(values["client_secret"], "local-secret")
        self.assertEqual(values["refresh_token"], "saved-refresh")

    def test_connect_exchanges_code_with_client_secret(self):
        self.calendar.client_secret = "local-secret"
        sent = {}

        def browser_open(url):
            params = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            redirect = params["redirect_uri"][0]
            callback = redirect + "?state=" + params["state"][0] + "&code=test-code"
            threading.Thread(target=lambda: urllib.request.urlopen(callback, timeout=5).close(), daemon=True).start()
            return True

        def post(_url, values):
            sent.update(values)
            return {"access_token": "access", "refresh_token": "refresh", "expires_in": 3600}

        with patch.object(cal.webbrowser, "open", side_effect=browser_open), \
             patch.object(self.calendar, "_post_form", side_effect=post), \
             patch.object(self.calendar, "_save_tokens"):
            self.calendar.connect()
        self.assertEqual(sent["client_secret"], "local-secret")
        self.assertEqual(sent["code"], "test-code")

    def test_http_error_reports_google_reason(self):
        failure = urllib.error.HTTPError(
            cal.TOKEN_URL, 400, "Bad Request", {}, io.BytesIO(
                b'{"error":"invalid_request","error_description":"client_secret is missing"}'))
        with patch.object(cal.urllib.request, "urlopen", side_effect=failure):
            with self.assertRaisesRegex(cal.CalendarError, "client_secret is missing"):
                cal.GoogleCalendar._post_form(cal.TOKEN_URL, {"client_id": "test"})


if __name__ == "__main__":
    unittest.main()
