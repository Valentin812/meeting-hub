# -*- coding: utf-8 -*-
"""Google Calendar OAuth and read-only event lookup for Meeting Hub."""
import base64
import ctypes
import hashlib
import json
import os
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

from google_calendar_oauth_config import CLIENT_SECRET as DEFAULT_CLIENT_SECRET

DEFAULT_CLIENT_ID = "559577194311-0qmlc7tnis5lnsiqr1g5j4o801gl9nt6.apps.googleusercontent.com"
SCOPE = "https://www.googleapis.com/auth/calendar.events.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"


class CalendarError(Exception):
    pass


class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_ulong), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _protect(data, decrypt=False):
    if os.name != "nt":
        raise CalendarError("Защищённое хранение токена доступно только в Windows.")
    source = ctypes.create_string_buffer(data)
    blob = _Blob(len(data), ctypes.cast(source, ctypes.POINTER(ctypes.c_ubyte)))
    result = _Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    protect = crypt.CryptProtectData
    protect.argtypes = [ctypes.POINTER(_Blob), ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p,
                        ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_Blob)]
    protect.restype = ctypes.c_int
    unprotect = crypt.CryptUnprotectData
    unprotect.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_Blob)]
    unprotect.restype = ctypes.c_int
    if decrypt:
        ok = unprotect(ctypes.byref(blob), None, None, None, None, 0x1, ctypes.byref(result))
    else:
        ok = protect(ctypes.byref(blob), "Meeting Hub Google Calendar", None, None, None,
                     0x1, ctypes.byref(result))
    if not ok:
        raise CalendarError(f"Windows не смогла безопасно сохранить данные Google (код {ctypes.get_last_error()}).")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        free(result.data)

class GoogleCalendar:
    def __init__(self, token_path, client_id):
        self.token_path = Path(token_path)
        self.credentials_path = self.token_path.with_name("google_calendar_oauth.bin")
        self.client_id = DEFAULT_CLIENT_ID if DEFAULT_CLIENT_SECRET else (client_id or DEFAULT_CLIENT_ID).strip()
        self.client_secret = DEFAULT_CLIENT_SECRET
        self.credentials_error = ""
        self._lock = threading.Lock()
        self._access_token = ""
        self._access_until = 0
        self._load_client_credentials()

    @property
    def credentials_ready(self):
        return bool(self.client_id and self.client_secret)

    def _load_client_credentials(self):
        if not self.credentials_path.exists():
            return
        try:
            data = _protect(self.credentials_path.read_bytes(), decrypt=True)
            saved = json.loads(data.decode("utf-8"))
            self.client_id = saved["client_id"]
            self.client_secret = saved["client_secret"]
            self.credentials_error = ""
        except (OSError, ValueError, UnicodeDecodeError, KeyError, CalendarError):
            if not DEFAULT_CLIENT_SECRET:
                self.credentials_error = "Не удалось прочитать прежние настройки Google Calendar. Установите обновление."

    def import_credentials(self, path):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            installed = data["installed"]
            client_id = installed["client_id"].strip()
            client_secret = installed["client_secret"].strip()
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            raise CalendarError("Нужен JSON-файл OAuth клиента типа Desktop app из Google Cloud.") from e
        if not client_id.endswith(".apps.googleusercontent.com") or not client_secret:
            raise CalendarError("В файле нет Client ID и Client Secret для Desktop app.")
        payload = json.dumps({"client_id": client_id, "client_secret": client_secret}).encode("utf-8")
        encrypted = _protect(payload)
        self.credentials_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.credentials_path.with_suffix(".tmp")
        try:
            temp.write_bytes(encrypted)
            os.replace(temp, self.credentials_path)
        except OSError as e:
            temp.unlink(missing_ok=True)
            raise CalendarError(f"Не удалось сохранить файл подключения Google: {e}") from e
        self.client_id = client_id
        self.client_secret = client_secret
        self.credentials_error = ""
        self.disconnect()

    @property
    def connected(self):
        return self.token_path.exists()

    def disconnect(self):
        self.token_path.unlink(missing_ok=True)
        self._access_token = ""
        self._access_until = 0

    def _saved_tokens(self):
        try:
            data = _protect(self.token_path.read_bytes(), decrypt=True)
            return json.loads(data.decode("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError) as e:
            raise CalendarError("Токен Google Calendar не читается. Подключите календарь заново.") from e

    def _save_tokens(self, tokens):
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        encrypted = _protect(json.dumps(tokens).encode("utf-8"))
        temp = self.token_path.with_suffix(".tmp")
        temp.write_bytes(encrypted)
        os.replace(temp, self.token_path)

    @staticmethod
    def _post_form(url, values):
        body = urllib.parse.urlencode(values).encode("ascii")
        request = urllib.request.Request(url, body, headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                details = json.loads(e.read().decode("utf-8", errors="replace"))
                reason = details.get("error_description") or details.get("error") or e.reason
            except (ValueError, OSError):
                reason = e.reason
            raise CalendarError(f"Google отклонил запрос (HTTP {e.code}): {reason}") from e
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            raise CalendarError(f"Google Calendar не ответил: {e}") from e

    def connect(self):
        if self.credentials_error:
            raise CalendarError(self.credentials_error)
        if not self.credentials_ready:
            raise CalendarError("Подключение Google Calendar не настроено в этой версии приложения. Установите обновление.")
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        state = secrets.token_urlsafe(32)
        result = {}
        received = threading.Event()

        class Callback(BaseHTTPRequestHandler):
            def do_GET(handler):
                query = urllib.parse.parse_qs(urllib.parse.urlparse(handler.path).query)
                if query.get("state", [""])[0] != state:
                    result["error"] = "Проверка безопасности OAuth не прошла."
                elif query.get("error"):
                    result["error"] = "Google отменил подключение: " + query["error"][0]
                else:
                    result["code"] = query.get("code", [""])[0]
                body = ("Подключение Google Calendar завершено. Это окно можно закрыть."
                        if result.get("code") else "Не удалось подключить Google Calendar. Окно можно закрыть.")
                handler.send_response(200)
                handler.send_header("Content-Type", "text/plain; charset=utf-8")
                handler.end_headers()
                handler.wfile.write(body.encode("utf-8"))
                received.set()

            def log_message(self, _format, *_args):
                pass

        try:
            server = HTTPServer(("127.0.0.1", 0), Callback)
        except OSError as e:
            raise CalendarError(f"Не удалось открыть локальный адрес для входа Google: {e}") from e
        server.timeout = 600
        redirect = f"http://127.0.0.1:{server.server_port}/"
        params = {"client_id": self.client_id, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
                  "access_type": "offline", "prompt": "consent", "state": state, "code_challenge": challenge,
                  "code_challenge_method": "S256"}
        try:
            if not webbrowser.open(AUTH_URL + "?" + urllib.parse.urlencode(params)):
                raise CalendarError("Не удалось открыть браузер для входа Google.")
            server.handle_request()
        finally:
            server.server_close()
        if not received.is_set():
            raise CalendarError("Время входа в Google истекло. Нажмите «Подключить» ещё раз.")
        if result.get("error"):
            raise CalendarError(result["error"])
        tokens = self._post_form(TOKEN_URL, {"client_id": self.client_id, "client_secret": self.client_secret,
                                             "code": result["code"], "code_verifier": verifier,
                                             "redirect_uri": redirect, "grant_type": "authorization_code"})
        if not tokens.get("refresh_token"):
            raise CalendarError("Google не выдал токен обновления. Попробуйте подключить аккаунт ещё раз.")
        self._save_tokens(tokens)
        self._access_token = tokens.get("access_token", "")
        self._access_until = datetime.now().timestamp() + int(tokens.get("expires_in", 3600)) - 60

    def _token(self):
        if self._access_token and datetime.now().timestamp() < self._access_until:
            return self._access_token
        if not self.credentials_ready:
            raise CalendarError("Подключение Google Calendar не настроено в этой версии приложения. Установите обновление.")
        tokens = self._saved_tokens()
        if not tokens.get("refresh_token"):
            raise CalendarError("Google Calendar не подключён. Подключите его в настройках.")
        fresh = self._post_form(TOKEN_URL, {"client_id": self.client_id, "client_secret": self.client_secret,
                                             "refresh_token": tokens["refresh_token"],
                                             "grant_type": "refresh_token"})
        self._access_token = fresh["access_token"]
        self._access_until = datetime.now().timestamp() + int(fresh.get("expires_in", 3600)) - 60
        return self._access_token

    def _get_json(self, url):
        request = urllib.request.Request(url, headers={"Authorization": "Bearer " + self._token(),
                                                       "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 401:
                self.disconnect()
                raise CalendarError("Доступ Google Calendar истёк. Подключите календарь заново.") from e
            raise CalendarError(f"Google Calendar вернул ошибку {e.code}.") from e
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            raise CalendarError(f"Не удалось прочитать Google Calendar: {e}") from e

    def event_near(self, moment=None):
        moment = moment or datetime.now().astimezone()
        if moment.tzinfo is None:
            moment = moment.astimezone()
        start = (moment - timedelta(hours=2)).astimezone(timezone.utc).isoformat(timespec="seconds")
        end = (moment + timedelta(hours=1)).astimezone(timezone.utc).isoformat(timespec="seconds")
        params = urllib.parse.urlencode({"timeMin": start, "timeMax": end, "singleEvents": "true", "orderBy": "startTime",
                                         "maxResults": 40})
        events = self._get_json(EVENTS_URL + "?" + params).get("items", [])
        matches = []
        for event in events:
            event_start = event.get("start", {}).get("dateTime")
            event_end = event.get("end", {}).get("dateTime")
            title = (event.get("summary") or "").strip()
            if not event_start or not event_end or not title:
                continue
            try:
                begins = datetime.fromisoformat(event_start.replace("Z", "+00:00")).astimezone(moment.tzinfo)
                finishes = datetime.fromisoformat(event_end.replace("Z", "+00:00")).astimezone(moment.tzinfo)
            except ValueError:
                continue
            if begins <= moment + timedelta(minutes=15) and finishes >= moment - timedelta(minutes=15):
                matches.append((abs((begins - moment).total_seconds()), event, begins))
        if not matches:
            return None
        _distance, event, begins = min(matches, key=lambda match: match[0])
        return {"title": event["summary"].strip(), "calendar_event_id": event.get("id", ""),
                "calendar_event_start": begins.isoformat(), "calendar_event_link": event.get("htmlLink", "")}

