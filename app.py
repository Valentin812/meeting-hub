# -*- coding: utf-8 -*-
"""Meeting Hub — сам замечает онлайн-встречи, записывает, расшифровывает и готовит итоги."""
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from pathlib import Path
import os, sys, queue, json, urllib.request, urllib.error, threading, time, subprocess

OLLAMA_URL = "http://localhost:11434/api/chat"
DEFAULT_MODEL = "qwen2.5:3b"

from analyzer import ollama_chat, analyze_transcript, SYSTEM_PROMPT  # noqa: E402,F401


def ollama_request(model, transcript, cancel_event=None):
    """Итоги встречи: длинные расшифровки режутся на части и объединяются (analyzer.py)."""
    return analyze_transcript(transcript, lambda system, user: ollama_chat(model, system, user, cancel_event),
                              cancel_event)


def list_models():
    req = urllib.request.Request("http://localhost:11434/api/tags")
    with urllib.request.urlopen(req, timeout=5) as r:
        return [x.get("name", "") for x in json.loads(r.read().decode("utf-8")).get("models", [])]



# ---------------------------------------------------------------------------
# Обнаружение встреч v5: один цикл опроса в главном потоке Tkinter,
# вся логика — в meeting_detector.py, сигналы Windows — в win_signals.py.
# ---------------------------------------------------------------------------
import logging
from logging.handlers import RotatingFileHandler
from tkinter import simpledialog

import win_signals
import meeting_mic
import recorder as rec_mod
import transcriber as tr_mod
import report as report_mod
import daily
import importer
import ai_setup
import updater
import privacy
import winsounds
import dnd
import dictation
import appmute
import google_calendar
import tray as tray_mod
import theme
import widgets
from ui_main import MainWindow, clock, dur_text
from meeting_detector import (MeetingDetector, DEFAULT_PATTERNS, DEFAULT_IGNORE_PATTERNS, STATE_LABELS, BROWSERS, MEETING_APPS,
                              IDLE, ASKING, COUNTDOWN, IN_MEETING, ENDING,
                              suggest_pattern, strip_browser_suffix)
from training_store import TrainingStore

APP_VERSION = "7.45.28"

import support
from support import app_dir, data_dir
TICK_MS = 1000
SHORT_RECORDING_SEC = 10 * 60
KEEP_AFTER_SEC = 30

WHO = {"auto": "Автоматика", "user": "Пользователь", "legacy": "v4.9 (архив)"}
USER_LABELS = {"correct": "Верно", "wrong": "Ошибка", "": ""}


def setup_logging(folder):
    logger = logging.getLogger("meeting_hub")
    if not logger.handlers:
        logger.setLevel(logging.INFO)
        try:
            handler = RotatingFileHandler(Path(folder) / "meeting_hub.log", maxBytes=512 * 1024,
                                          backupCount=3, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            logger.addHandler(handler)
        except OSError:
            logger.addHandler(logging.NullHandler())
    return logger


class MeetingPrompt(widgets.CornerPopup):
    """Небольшое окно поверх всех окон: отсчёт, вопрос «это встреча?», вопрос о завершении."""

    def __init__(self, app, kind):
        super().__init__(app.root, width=324, height=314)
        self.app = app
        self.kind = kind
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.bind("<Escape>", lambda _e: self.on_close())
        header = ttk.Frame(self.content)
        header.pack(fill="x")
        close = ttk.Button(header, text="×", command=self.on_close, width=2, padding=1)
        close.pack(side="right", anchor="n", padx=(8, 0))
        self.head = ttk.Label(header, font=(theme.FONT, 11, "bold"),
                              wraplength=max(1, self.wrap - close.winfo_reqwidth() - 8))
        self.head.pack(side="left")
        self.body = ttk.Label(self.content, wraplength=self.wrap, justify="left", style="Muted.TLabel")
        self.body.pack(anchor="w", pady=(3, 0))
        if kind == COUNTDOWN:
            self.button("Отмена", lambda: app.user_action("cancel_countdown"))
            self.button("Начать сейчас", lambda: app.user_action("start_now"), primary=True)
        elif kind == ASKING:
            self._build_learning(self.content)
            self.button("Нет", self.answer_no)
            self.button("Да, это встреча", self.answer_yes, primary=True)
        elif kind == ENDING:
            self.button("Встреча идёт", lambda: app.user_action("keep_meeting"))
            self.button("Завершить", lambda: app.user_action("end_now"), primary=True)

    def destroy(self):
        super().destroy()
        # У окна и дочерних виджетов есть циклические ссылки. Если оставить
        # Variable сборщику мусора, её __del__ может вызвать Tcl из потока
        # записи, пока главный поток ждёт запуска этого же потока.
        self.remember = self.forget = self.pattern = None

    def _build_learning(self, box):
        self.remember = tk.BooleanVar(self, False)
        self.forget = tk.BooleanVar(self, True)
        self.pattern = tk.StringVar(self)
        cand = self.app.detector.candidate
        titles = []
        if cand is not None:
            if cand.kind == "window_only" and cand.title:
                titles = [cand.title]
            elif self.app.last_obs is not None:
                titles = [t for t, p in self.app.last_obs.windows if (p or "").lower() == cand.app]
        titles = [strip_browser_suffix(t) for t in titles if t.strip()][:20]
        combo = ttk.Combobox(box, values=titles, width=24, height=5, state="readonly" if titles else "normal")
        combo.pack(fill="x", pady=(6, 4))
        details = ttk.Frame(box)
        ttk.Label(details, text="Шаблон без кода комнаты", style="Small.TLabel").pack(anchor="w")
        ttk.Entry(details, textvariable=self.pattern, width=16).pack(fill="x")

        def show_pattern():
            if self.remember.get():
                details.pack(fill="x", after=remember, pady=(0, 3))
            else:
                details.pack_forget()

        remember = ttk.Checkbutton(box, text="Запомнить окно встречи", variable=self.remember, command=show_pattern)
        remember.pack(anchor="w")
        ttk.Checkbutton(box, text="Игнорировать при «Нет»", variable=self.forget).pack(anchor="w")

        def pick(_event=None):
            self.pattern.set(suggest_pattern(combo.get()))
            self.remember.set(True)
            show_pattern()
        combo.bind("<<ComboboxSelected>>", pick)
        self.learning_window = combo
        if titles:
            combo.current(0)
            if cand is not None and cand.kind == "window_only":
                pick()
            else:
                self.pattern.set(suggest_pattern(combo.get()))

    def answer_yes(self):
        if self.remember.get() and self.pattern.get().strip():
            cand = self.app.detector.candidate
            self.app.add_pattern(self.pattern.get(), cand.label if cand and cand.kind != "browser_mic" else "",
                                 "meeting", example=cand.title if cand else "")
        self.app.user_action("answer_ask", True)

    def answer_no(self):
        title = self.learning_window.get().strip()
        if self.forget.get() and title:
            cand = self.app.detector.candidate
            self.app.add_pattern(title, "", "ignore", source="window",
                                  example=cand.title if cand else "")
        self.app.user_action("answer_ask", False)

    def set_text(self, head, body):
        self.head.config(text=head)
        self.body.config(text=body)
        if self.state() == "withdrawn":
            self.show()

    def on_close(self):
        # Закрытие окна — «не сейчас», а не «никогда».
        action = {COUNTDOWN: ("cancel_countdown",), ASKING: ("answer_ask", False),
                  ENDING: ("keep_meeting",)}.get(self.kind)
        if action:
            self.app.user_action(*action)
        else:
            self.destroy()


class RecordingChoice(widgets.CornerPopup):
    """Файл уже на диске. Только явное «Удалить» отменяет сохранение."""

    def __init__(self, root, wav, duration, decide):
        super().__init__(root)
        self.decide = decide
        self.protocol("WM_DELETE_WINDOW", self.keep)
        self.bind("<Escape>", lambda _e: self.keep())
        ttk.Label(self.content, text="Оставить запись?", font=(theme.FONT, 11, "bold")).pack(anchor="w")
        seconds = max(1, int(duration))
        length = f"{seconds // 60} мин {seconds % 60:02d} с" if seconds >= 60 else f"{seconds} с"
        info = f"Начало в {clock(wav.stem)}  ·  {length}"
        ttk.Label(self.content, text=info, wraplength=self.wrap).pack(anchor="w", pady=(3, 0))
        self.timer = ttk.Label(self.content, style="Small.TLabel", wraplength=self.wrap)
        self.timer.pack(anchor="w")
        self.button("Удалить", lambda: self.decide(self, False))
        self.button("Оставить", self.keep, primary=True)
        self.deadline = time.monotonic() + KEEP_AFTER_SEC
        self._countdown()
        self.show()

    def keep(self):
        self.decide(self, True)

    def _countdown(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            self.keep()
        else:
            self.timer.configure(text=f"Автосохранение через {int(left + .999)} с")
            self.later(min(1000, max(1, round(left * 1000))), self._countdown)


class FirstRunWizard(tk.Toplevel):
    """Мастер настройки: перенос данных старой версии, проверка записи с инструкцией, согласие на запись."""

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("Meeting Hub — настройка")
        self.geometry(theme.size(self, 760, 720))
        self.transient(app.root)
        self.protocol("WM_DELETE_WINDOW", self.finish)
        box = ttk.Frame(self, padding=16)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text=f"Добро пожаловать в Meeting Hub {APP_VERSION}", font=("Segoe UI", 14, "bold")).pack(anchor="w")
        ttk.Label(box, wraplength=720, justify="left", text=(
            "Программа сама замечает начало онлайн-встречи, записывает её и помогает подвести итоги. "
            f"Все данные хранятся только на этом компьютере: {app.data_dir}")).pack(anchor="w", pady=(4, 12))

        # 1. Перенос данных
        self.old = [p for p in support.find_old_versions() if p.resolve() != app.data_dir.resolve()]
        mig = ttk.LabelFrame(box, text="1. Данные предыдущей версии", padding=10)
        mig.pack(fill="x", pady=(0, 10))
        has_data = bool(app.store.meeting_patterns() or app.store.data.get("journal"))
        hint = ("Найдены папки старых версий. Перенесите шаблоны встреч, журнал и записи — исходная папка не меняется."
                if self.old else "Если раньше пользовались Meeting Hub из ZIP-архива, укажите его папку.")
        if has_data:
            hint = "Данные уже есть. Можно дополнительно перенести из другой папки."
        ttk.Label(mig, text=hint, wraplength=700, justify="left").pack(anchor="w")
        row = ttk.Frame(mig); row.pack(fill="x", pady=(6, 0))
        self.old_var = tk.StringVar(value=str(self.old[0]) if self.old else "")
        ttk.Combobox(row, textvariable=self.old_var, values=[str(p) for p in self.old], width=70).pack(side="left")
        ttk.Button(row, text="Обзор…", command=self.browse).pack(side="left", padx=4)
        ttk.Button(row, text="Перенести", command=self.migrate).pack(side="left")
        self.mig_status = ttk.Label(mig, text="")
        self.mig_status.pack(anchor="w", pady=(4, 0))

        # 2. Проверка записи
        chk = ttk.LabelFrame(box, text="2. Проверка записи", padding=10)
        chk.pack(fill="both", expand=True, pady=(0, 10))
        ttk.Label(chk, wraplength=700, justify="left", text=(
            "Нажмите «Проверить»: 5 секунд говорите в микрофон и включите любое видео со звуком. "
            "Если что-то мешает записи, здесь появится инструкция именно для вашего случая.")).pack(anchor="w")
        row2 = ttk.Frame(chk); row2.pack(fill="x", pady=6)
        self.check_btn = ttk.Button(row2, text="Проверить", command=self.run_check)
        self.check_btn.pack(side="left")
        self.settings_btn = ttk.Button(row2, text="Открыть настройки Windows", command=self.open_settings)
        self.support_btn = ttk.Button(row2, text="Сохранить отчёт для поддержки…", command=app.save_support_bundle)
        self.support_btn.pack(side="right")
        self.result = tk.Text(chk, height=12, wrap="word", font=("Segoe UI", 10))
        self.result.pack(fill="both", expand=True)
        self.result.insert("1.0", "Проверка ещё не запускалась.")
        self.result.config(state="disabled")
        self.settings_uri = ""

        # 3. Согласие на запись
        cons = ttk.LabelFrame(box, text="3. Запись встреч", padding=10)
        cons.pack(fill="x")
        self.consent = tk.BooleanVar(value=bool(app.settings.get("recording_consent")))
        ttk.Checkbutton(cons, variable=self.consent, text=(
            "Я буду предупреждать участников встреч о записи (запись включается вместе со встречей)")).pack(anchor="w")
        ttk.Label(cons, foreground="#666", wraplength=700, justify="left", text=(
            "Без этой отметки встречи обнаруживаются, но не записываются. Изменить можно в любой момент "
            "галочкой «Записывать встречи».")).pack(anchor="w")

        ttk.Button(box, text="Готово", command=self.finish).pack(side="right", pady=(12, 0))

    def browse(self):
        folder = filedialog.askdirectory(parent=self, title="Папка предыдущей версии Meeting Hub")
        if folder:
            self.old_var.set(folder)

    def migrate(self):
        folder = self.old_var.get().strip()
        if not folder or not Path(folder).is_dir():
            self.mig_status.config(text="Укажите папку предыдущей версии.")
            return
        try:
            done = support.import_from(folder, self.app.data_dir)
        except OSError as e:
            self.mig_status.config(text=f"Не удалось перенести: {e}")
            return
        if not done:
            self.mig_status.config(text="Переносить нечего: данные уже есть или папка пуста.")
            return
        self.app.reload_data()
        self.app._journal_note("Данные перенесены", f"Из папки {folder}: " + ", ".join(done), "user")
        self.mig_status.config(text="Перенесено: " + ", ".join(done))

    def set_result(self, text):
        self.result.config(state="normal")
        self.result.delete("1.0", "end")
        self.result.insert("1.0", text)
        self.result.config(state="disabled")

    def run_check(self):
        if self.app.recorder is not None:
            self.set_result("Сейчас идёт запись встречи. Проверку можно запустить после неё.")
            return
        self.check_btn.config(state="disabled", text="Проверяю… говорите и включите звук")
        self.settings_btn.pack_forget()
        self.set_result("Идёт проверка, 5 секунд…")

        def work():
            try:
                res = rec_mod.self_test(5.0, rec_mod.AutoBackend())
            except Exception as e:
                res = {"error": rec_mod.describe_error(e)}
            code, guide = self.app.diagnose(res)
            self.app._ui_calls.put((self.check_done, (res, code, guide)))
        threading.Thread(target=work, name="first-run-check", daemon=True).start()

    def check_done(self, res, code, guide):
        if not self.winfo_exists():
            return
        self.check_btn.config(state="normal", text="Проверить ещё раз")
        lines = []
        for name, label in (("mic", "Микрофон (вы)"), ("system", "Звук компьютера (собеседники)")):
            info = res.get(name, {"error": res.get("error", "")})
            if info.get("error"):
                lines.append(f"✗ {label}: не записывается")
            else:
                loud = "слышно" if info.get("peak", 0) > 0.02 else "тишина — говорите / включите звук громче"
                lines.append(f"✓ {label}: {info.get('device', '')} — {loud}")
        if guide:
            lines += ["", support.guide_text(guide)]
            self.settings_uri = guide.get("settings_uri", "")
            if self.settings_uri:
                self.settings_btn.pack(side="left", padx=6)
        else:
            lines += ["", "Запись работает."]
        self.set_result("\n".join(lines))
        self.app.log.info("first-run check: %s; diagnosis: %s", res, code)
        self.app._journal_note("Проверка записи (мастер)", "; ".join(l for l in lines[:2]), "user")

    def open_settings(self):
        if self.settings_uri:
            try:
                os.startfile(self.settings_uri)  # type: ignore[attr-defined]
            except (OSError, AttributeError):
                pass

    def finish(self):
        consent = bool(self.consent.get())
        self.app.settings["recording_consent"] = consent
        if not consent:
            self.app.settings["record_meetings"] = False
            self.app.settings["record_off_by_consent"] = True
            self.app.record_meetings.set(False)
        elif self.app.settings.pop("record_off_by_consent", False):
            self.app.settings["record_meetings"] = True
            self.app.record_meetings.set(True)
        self.app.settings["first_run_done"] = True
        self.app.save_settings()
        self.app.wizard = None
        self.destroy()

    def destroy(self):
        super().destroy()
        self.old_var = self.consent = None  # освободить в потоке Tk, как в MeetingPrompt


class App(MainWindow):
    def __init__(self, root):
        self.root = root
        here = data_dir()
        self.data_dir = here
        self.cloud_log = privacy.CloudLog(here / "cloud_log.jsonl")
        self.log = setup_logging(here)
        imported = []
        if app_dir() != here and support.has_user_data(app_dir()) and \
                not (here / "meeting_hub_training.json").exists():
            # Пользователь положил данные старой версии рядом с MeetingHub.exe — забираем их в профиль.
            try:
                imported = support.import_from(app_dir(), here)
            except OSError as e:
                self.log.warning("import from app dir failed: %s", e)
        self.project_path = ""
        self.transcript_path = ""
        self.store = TrainingStore(here / "meeting_hub_training.json")
        self.detector = MeetingDetector(self.store.meeting_patterns(), self.store.ignore_patterns())
        self.prompt = None
        self.last_obs = None
        self.last_event_text = ""
        self._tick_job = None
        self.data = {"summary": [], "decisions": [], "tasks": [], "open_questions": [], "uncertain_fragments": []}
        self.analysis_cancel = threading.Event()
        self.analysis_running = False
        self.analysis_source = None
        self.settings_path = here / "meeting_hub_settings.json"
        self.settings = self.load_settings()
        self.google_calendar = google_calendar.GoogleCalendar(
            here / "google_calendar_token.bin", self.settings.get("google_calendar_client_id", ""))
        self.rec_folder = here / "recordings"
        self.recorder = None
        self.rec_by_meeting = False
        self._mic_wait_hint = ""
        self.rec_errors_seen = set()
        self._saving_threads = []
        self._catchup_tried = set()
        self._short_recordings = {}
        self._short_prompt = None
        self._ui_calls = queue.Queue()   # результаты фоновых потоков выполняются в потоке интерфейса
        self._ui_job = None
        self._closing = False
        self._dictation_sessions = {}
        self._dictation_pending = []
        self._dictation_busy = False
        self._dictation_engine = None
        self._dictation_idle_job = None
        self._last_dictation = ""
        self.tray = None                 # значок в трее создаётся в конце __init__
        self._tray_panel = None
        self._mic_reminder = None
        self.update_found = None
        self._update_toast = None
        self.wizard = None

        self.summary_jobs = []           # [(запись, автоматически)] — итоги по очереди
        self._protocol_jobs = {}         # WAV → последняя версия протокола и запрос на открытие
        self._protocol_busy = False
        self.app_version = APP_VERSION
        self.default_llm = DEFAULT_MODEL
        st = self.settings
        self.auto_detect = tk.BooleanVar(value=bool(st.get("auto_detect", True)))
        self.auto_pause = tk.BooleanVar(value=bool(st.get("auto_pause", True)))
        self.record_meetings = tk.BooleanVar(value=bool(st.get("record_meetings", True)))
        self.auto_transcribe = tk.BooleanVar(value=bool(st.get("auto_transcribe", True)))
        self.auto_summary = tk.BooleanVar(value=bool(st.get("auto_summary", True)))
        # Пока Tk создаёт тему и виджеты, можно прочитать список с диска.
        self._record_meta = {}
        self._search_job = self._search_stop = None
        self._open_pending = False
        self._load_records("")
        self.pal = theme.apply(root, st.get("theme", "system"), st.get("reading_size"))
        root.title("Meeting Hub")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.build_main_ui()
        self.drain_ui_calls()
        self.refresh_status()
        if self.store.notices:
            self.last_event_text = " ".join(self.store.notices)
            self.log.info("store: %s", self.last_event_text)
        if imported:
            self._journal_note("Данные перенесены", "Из папки программы в профиль пользователя: " + ", ".join(imported))
        if not self.settings.get("first_run_done"):
            self.root.after(600, self.open_first_run)
        self.start_tray()
        self.setup_dictation()
        import shutil
        shutil.rmtree(here / "updates", ignore_errors=True)          # установщик прошлого обновления
        self.sounds_backup = here / "win_sounds_backup.json"
        self.toasts_backup = here / "win_toasts_backup.json"
        self._deferred_toasts = []
        self.apps_backup = here / "muted_apps_backup.json"
        self.app_muter = None
        self._stopping_muters = []
        self._restore_worker = None
        if winsounds.supported() or dnd.supported():
            self._retry_sound_restore()
        self.root.after(5000, self.backfill_titles)
        self.root.after(8000, self.demote_unsure_voices)
        self.root.after(20 * 1000, self.catch_up_transcription)
        self.root.after(10 * 60 * 1000, self.housekeeping)                # хранение: через 10 мин после старта
        self.root.after(20 * 1000, self._update_timer)
        self.root.after(60 * 1000, lambda: updater.mark_code_good(self.data_dir))   # новый код продержался минуту
        self._tick_job = self.root.after(800, self.tick)
        self._ui_job = self.root.after(40, self._pump_ui)
        threading.Thread(target=self._recover_recordings, daemon=True).start()

    # ------------------------------------------------------------------
    # Цикл обнаружения
    # ------------------------------------------------------------------
    def drain_ui_calls(self):
        while not getattr(self, "_closing", False):
            try:
                fn, args = self._ui_calls.get_nowait()
            except queue.Empty:
                return
            try:
                fn(*args)
            except Exception:
                self.log.exception("Ошибка обработки фонового результата")

    def _pump_ui(self):
        # Горячие клавиши и распознанный текст не должны ждать секундного опроса встреч.
        self._ui_job = None
        self.drain_ui_calls()
        if not self._closing:
            self._ui_job = self.root.after(40, self._pump_ui)
            if getattr(self, "_tray_panel", None) is not None:
                return  # временный фокус меню не означает смену поля диктовки
            for state in self._dictation_sessions.values():
                if not state["blocked"] and state["writer"].moved():
                    state["blocked"] = True

    def tick(self):
        self._tick_job = None
        try:
            obs = win_signals.observe()
            self.last_obs = obs
            # Выключение поиска новых встреч не отменяет контроль конца уже начавшейся.
            if self.auto_detect.get() or self.detector.in_meeting:
                for decision in self.detector.update(obs):
                    self.apply_decision(decision)
        except Exception:
            self.log.exception("Ошибка цикла обнаружения")
            self.last_event_text = "Ошибка цикла обнаружения — подробности в meeting_hub.log"
        try:
            self.check_muted_speech()
            tq = getattr(self, "tq", None)
            if tq is not None:
                tq.set_paused(self._pause_transcription())
                if tq.busy():
                    self._refresh_progress()
            self.refresh_status()
            self.refresh_prompt()
            self.sync_system_theme()
        except Exception:
            self.log.exception("Ошибка обновления состояния записи")
        finally:
            if self.root.winfo_exists():
                self._tick_job = self.root.after(TICK_MS, self.tick)

    def apply_decision(self, decision):
        self.last_event_text = f"{decision.time[-8:]} · {decision.event}: {decision.reason}"
        if decision.new != IN_MEETING and self.recorder is not None and self.recorder.mic_wait is not None:
            self.recorder.finish_mic_wait(self.recorder.mic_wait)
        if decision.new == IDLE and decision.prev in (IN_MEETING, ENDING):
            try:
                if self.recorder is not None and self.rec_by_meeting:
                    cut_at = None
                    if decision.prev == ENDING and self.detector.last_active_at:
                        cut_at = self.detector.last_active_at + 2.0   # убрать тишину после ухода
                    self.stop_recording("Встреча завершена", decision.initiator, cut_at=cut_at)
                else:
                    # Начатая до встречи ручная запись остаётся под управлением пользователя.
                    self.sounds_forced_on = True
                    self._return_sounds("Встреча закончилась")
            finally:
                self._apply_quiet_mode()
                self.root.after(500, self.resume_after_meeting)
        else:
            self._apply_quiet_mode()
        self._save_journal_entry(decision.as_dict())
        self.log.info("%s -> %s | %s | %s | %s %s", decision.prev, decision.new, decision.initiator,
                      decision.reason, decision.app, decision.title)
        if decision.new in (COUNTDOWN, IN_MEETING, ENDING) and self.auto_pause.get() and self.analysis_running:
            self.analysis_cancel.set()
        if decision.new == IN_MEETING and decision.prev not in (IN_MEETING, ENDING) and self.recorder is None:
            if self.record_meetings.get():
                self.start_recording("Запись встречи", decision.initiator, by_meeting=True)
            else:                                   # раньше молчали — теперь видно, почему записи нет
                self._journal_note("Запись не начата", "Автоматическая запись встреч выключена "
                                   "(Настройки → Основные → «Делать всё автоматически»)", "auto")
                if not self._quiet_enabled():
                    candidate = self.detector.candidate
                    self.toast("Встреча началась, но автоматическая запись выключена.", seconds=20,
                               action=("Записать", lambda: self.detector.candidate is candidate
                                       and self.detector.in_meeting and self.recorder is None
                                       and self.start_recording("Пользователь начал запись", "user", by_meeting=True)))
        self.refresh_status()
        self.refresh_prompt()

    def user_action(self, method, *args):
        decision = getattr(self.detector, method)(*args)
        if decision is not None:
            self.apply_decision(decision)
        self.refresh_status()
        self.refresh_prompt()

    def toggle_auto_detect(self):
        if not self.auto_detect.get() and self.detector.state in (COUNTDOWN, ASKING):
            self.user_action("cancel_countdown" if self.detector.state == COUNTDOWN else "answer_ask", *(
                () if self.detector.state == COUNTDOWN else (False,)))
        self.refresh_status()

    def refresh_prompt(self):
        state = self.detector.state
        kind = state if state in (COUNTDOWN, ASKING, ENDING) else None
        if self.prompt is not None and (kind != self.prompt.kind or not self.prompt.winfo_exists()):
            try:
                self.prompt.destroy()
            except tk.TclError:
                pass
            self.prompt = None
        if kind is None:
            return
        if self.prompt is None:
            self.prompt = MeetingPrompt(self, kind)
        left = self.detector.seconds_left(time.time())
        cand = self.detector.candidate
        what = cand.describe() if cand else ""
        if kind == COUNTDOWN:
            action = "Начну запись" if self.record_meetings.get() else "Включу режим встречи"
            self.prompt.set_text(f"Обнаружена встреча: {cand.label if cand else ''}", f"{action} через {left} с.")
        elif kind == ASKING:
            self.prompt.set_text("Это встреча?", f"{what}.\nВопрос закроется через {left} с.")
        elif kind == ENDING:
            self.prompt.set_text("Встреча закончилась?", f"Окно закрыто. Завершу встречу через {left} с.")

    def load_settings(self):
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_settings(self):
        try:
            self.settings_path.write_text(json.dumps(self.settings, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as e:
            self.log.warning("settings not saved: %s", e)

    def connect_google_calendar(self, status_label):
        status_label.config(text="Открою Google для входа в аккаунт и подтверждения доступа…")

        def worker():
            try:
                self.google_calendar.connect()
                message = "Google Calendar подключён. Буду брать тему подходящего события при начале записи."
                ok = True
            except google_calendar.CalendarError as e:
                message, ok = str(e), False
            self._ui_calls.put((self._google_calendar_connected, (status_label, message, ok)))

        threading.Thread(target=worker, name="google-calendar-oauth", daemon=True).start()

    def _google_calendar_connected(self, status_label, message, ok):
        try:
            status_label.config(text="Подключено" if ok else message)
        except Exception:
            pass
        if ok:
            self.last_event_text = "Google Calendar подключён."
        else:
            messagebox.showerror("Google Calendar", message, parent=self.root)
        self.refresh_status()

    def disconnect_google_calendar(self, status_label):
        try:
            self.google_calendar.disconnect()
            status_label.config(text="Не подключено")
            self.last_event_text = "Google Calendar отключён."
            self.refresh_status()
        except google_calendar.CalendarError as e:
            messagebox.showerror("Google Calendar", str(e), parent=self.root)

    def _sync_google_calendar_title(self, wav):
        if not self.google_calendar.connected or not self.google_calendar.client_id:
            return
        recording_id = Path(wav).stem

        def worker():
            try:
                event = self.google_calendar.event_near()
            except google_calendar.CalendarError as e:
                self.log.info("Google Calendar lookup skipped: %s", e)
                return
            if not event:
                return

            def apply_title():
                try:
                    meta_path = Path(wav).with_suffix(".json")
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    return
                if not isinstance(meta, dict) or meta.get("title_by_user"):
                    return
                fields = dict(event)
                fields.update(title_auto=True, title_source="calendar")
                if self.recorder is not None and self.recorder.stem == recording_id:
                    self.recorder.meta.update(fields)
                    self.recorder._write_meta()
                    self.last_event_text = "Тема встречи взята из Google Calendar: " + event["title"]
                    self.refresh_records()
                    self.refresh_status()
                elif Path(wav).exists():
                    importer.write_meta(wav, fields)
                    self.refresh_records()
                elif any(t.is_alive() for t in self._saving_threads):
                    self.root.after(500, apply_title)  # сведение ещё не опубликовало WAV

            self._ui_calls.put((apply_title, ()))

        threading.Thread(target=worker, name="google-calendar-event", daemon=True).start()

    # ------------------------------------------------------------------
    # Расшифровка записей
    # ------------------------------------------------------------------
    def make_asr_engine(self, *, dictating=False):
        """Движок распознавания по настройкам: GigaAM с запасным Whisper или только Whisper."""
        folder = self.data_dir / "models"
        local = tr_mod.LocalWhisper(folder, size=self.settings.get("whisper_model", tr_mod.DEFAULT_MODEL),
                                    dictating=dictating)
        if self.settings.get("asr_engine", "gigaam") == "gigaam" and self.settings.get("language", "ru") == "ru":
            import gigaam
            primary = gigaam.GigaAM(folder, dictating=dictating)
            local = gigaam.GigaAMWithFallback(primary, local, notify=self._gigaam_fallback)
        return local

    def _asr_language(self):
        language = self.settings.get("language", "ru")
        return None if language == "auto" else language

    # ------------------------------------------------------------------
    # Голосовой ввод: сочетание клавиш → говорите → сочетание ещё раз → текст там, где курсор
    # ------------------------------------------------------------------
    def setup_dictation(self):
        old = getattr(self, "hotkey", None)
        if old is not None:
            old.stop()
            self.hotkey = None
        if not dictation.supported() or not self.settings.get("dictation_enabled", True):
            self._finish_dictation()
            self._release_dictation_engine()
            self.dictation_status = "выключен"
            return
        combo = self.settings.get("dictation_hotkey") or dictation.DEFAULT_HOTKEY
        put = self._ui_calls.put
        try:
            self.hotkey = dictation.HotkeyListener(combo, lambda: put((self.toggle_dictation, ()))).start()
            self.dictation_status = f"работает: {combo}"
            self._hotkey_tries = 0
            self._journal_note("Голосовой ввод включён", combo, "auto")
            if self.settings.get("dictation_prewarm"):
                self._warm_dictation_engine()
        except Exception as e:
            self.hotkey = None
            self.dictation_status = f"не работает: {e}"
            self.log.warning("Голосовой ввод: %s: %s", combo, e)
            tries = getattr(self, "_hotkey_tries", 0)
            if tries < 6 and "занято" in str(e):       # после обновления старая копия ещё держит сочетание
                self._hotkey_tries = tries + 1
                self.root.after(5000, self.setup_dictation)
                return
            self._hotkey_tries = 0
            self._journal_note("Голосовой ввод не включён", f"{combo}: {e}", "auto")

    def _dictation_load_lock(self):
        lock = getattr(self, "_dictation_lock", None)
        if lock is None:
            lock = self._dictation_lock = threading.Lock()
        return lock

    def _cancel_dictation_timeout(self):
        if self._dictation_idle_job is not None:
            self.root.after_cancel(self._dictation_idle_job)
            self._dictation_idle_job = None

    def _release_model(self, attribute):
        if getattr(self, attribute, None) is not None:
            # Уничтожение модели тоже занимает время. Последнюю ссылку снимаем вне Tk.
            models = [getattr(self, attribute)]
            setattr(self, attribute, None)
            threading.Thread(target=models.clear, name="model-release", daemon=True).start()

    def _release_dictation_engine(self):
        """Активные фразы держат свою ссылку на движок до последней вставки."""
        self._cancel_dictation_timeout()
        self._release_model("_dictation_engine")

    def _warm_dictation_engine(self):
        """Загрузка параллельно открытию микрофона или заранее по выбору пользователя."""
        self._cancel_dictation_timeout()
        key = (self.settings.get("asr_engine", "gigaam"), self.settings.get("whisper_model", tr_mod.DEFAULT_MODEL),
               self._asr_language())
        if getattr(self, "_dictation_key", None) != key:
            self._dictation_key = key
            self._release_dictation_engine()
        engine = self._dictation_engine
        if engine is None:
            try:
                engine = self._dictation_engine = self.make_asr_engine(dictating=True)
            except Exception as e:
                self.log.warning("Голосовой ввод: движок не создался: %s", e)
                return
        if getattr(self, "_dictation_warming", None) is engine:
            return
        try:
            if engine.model is not None or not engine.model_present():
                return                   # не качаем модель молча при старте — только если она уже на месте
        except Exception:
            return
        self._dictation_warming = engine
        self._dictation_load_lock()          # блокировку создаём здесь, в главном потоке, — без гонок

        def warm():
            try:
                with self._dictation_load_lock():
                    engine.load()
            except Exception as e:
                self.log.warning("Голосовой ввод: прогрев модели не удался: %s", e)
            finally:
                if self._dictation_warming is engine:
                    self._dictation_warming = None
        threading.Thread(target=warm, name="dictation-warm", daemon=True).start()

    def toggle_dictation(self):
        cap = getattr(self, "dictation_cap", None)
        panel = getattr(self, "_tray_panel", None)
        if panel is not None:
            panel.close()  # также при нажатии горячих клавиш поверх меню
        try:
            if cap is None:
                self._start_dictation(panel.input_target if panel is not None else None)
            else:
                self._finish_dictation()
        except Exception as e:
            self.log.exception("Голосовой ввод")
            if getattr(self, "dictation_cap", None) is not None:
                self.dictation_cap.request_stop()
            self.dictation_cap = None
            self._journal_note("Голосовой ввод: ошибка", f"{type(e).__name__}: {e}", "auto")
            self.toast(f"Голосовой ввод: ошибка — {e}", seconds=10)

    def _start_dictation(self, writer=None):
        my_cap = self.dictation_cap = dictation.MicCapture().start()
        if writer is None:
            writer = dictation.InputTarget()
        self._warm_dictation_engine()
        if self._dictation_engine is None:
            raise dictation.DictationError("не удалось запустить распознавание")
        sid = getattr(self, "_dictation_sid", 0) + 1
        self._dictation_sid = sid
        previous = self._dictation_sessions.get(sid - 1)
        if (previous and not previous["blocked"] and previous["writer"].matches(writer.focus)
                and previous["writer"].selection == writer.selection):
            # Предыдущая фраза ещё в очереди. Её вставка сдвинет каретку в том же поле.
            writer = previous["writer"]
        self._dictation_sessions[sid] = {
            "writer": writer, "inserted": "", "completed": "", "phrase": dictation.Phrase(), "blocked": False,
            "last_live": time.monotonic() - dictation.LIVE_INTERVAL + 0.45,
            "auto": bool(self.settings.get("dictation_auto_phrases", True)),
            "language": self._asr_language(), "engine": self._dictation_engine,
            "mode": self.settings.get("dictation_mode", dictation.DEFAULT_MODE),
        }
        if getattr(self, "tq", None) is not None:
            self.tq.set_paused(True)
        self._close_dictation_toast()

        def show_when_ready():
            # Не приглашать говорить до открытия устройства: начало фразы не запишется.
            if self.dictation_cap is not my_cap or my_cap.error:
                return
            if my_cap.ready.is_set():
                self.dictation_toast = self.toast("🎙 Говорите…", seconds=dictation.MAX_SEC + 5, compact=True)
            else:
                self.root.after(30, show_when_ready)
        show_when_ready()

        def watch():
            cap = getattr(self, "dictation_cap", None)
            if cap is not my_cap:                         # сессия закончилась или уже другая
                return
            if cap.full:                                  # лимит или ошибка микрофона
                self._finish_dictation()
                return
            # Не замыкаем состояние с моделью в рекурсивном таймере: оно должно
            # освобождаться сразу после финального результата, не дожидаясь GC.
            state = self._dictation_sessions[sid]
            if state["auto"]:
                # Отделить паузу вовремя, даже если предыдущий снимок ещё распознаётся.
                phrase = cap.take_paused()
                now = time.monotonic()
                if phrase is not None:
                    self._dictation_process(phrase, sid, "pause")
                    state["last_live"] = now
                elif not self._dictation_busy and cap.has_speech and now - state["last_live"] >= dictation.LIVE_INTERVAL:
                    state["last_live"] = now
                    self._dictation_process(cap.peek(), sid, "live")
            self.root.after(100, watch)
        self.root.after(100, watch)

    def _finish_dictation(self):
        cap, self.dictation_cap = getattr(self, "dictation_cap", None), None
        if cap is None:
            return
        cap.request_stop()
        if self.dictation_toast is not None:
            try:
                # Не создавать второе окно. Видно, что микрофон уже выключен,
                # но с переходом в другое поле стоит подождать.
                self.dictation_toast.label.config(text="Дописываю…")
            except tk.TclError:
                pass
        self._dictation_process(cap, self._dictation_sid, "final")

    def _close_dictation_toast(self):
        t = getattr(self, "dictation_toast", None)
        self.dictation_toast = None
        if t is not None:
            try:
                t.destroy()
            except tk.TclError:
                pass

    def _dictation_process(self, source, sid, kind):
        """Один активный снимок, все завершения — по порядку, без замены предыдущего."""
        if self._dictation_busy:
            self._dictation_pending.append((source, sid, kind))
            return
        self._dictation_busy = True
        state = self._dictation_sessions[sid]
        final = kind == "final"
        phrase = state["phrase"]
        stable_only = state["writer"].selection is None

        def work():
            target, error = "", ""
            try:
                samples = source.stop() if final else source
                if final:
                    error = source.error
                with self._dictation_load_lock():
                    target = phrase.recognize(state["engine"], samples, state["language"],
                                              final=kind != "live", stable_only=stable_only)
                if final and not target and not state["completed"] and not error:
                    error = "не удалось распознать речь"
                if final and not state["auto"] and target and state["mode"] in dictation.PROMPTS:
                    mode = state["mode"]
                    try:
                        answer = self.llm_router().stream(dictation.ai_messages(mode, target),
                                                          lambda _t: None, meeting="голосовой ввод")
                        target = dictation.accept_ai(target, answer, mode)
                    except Exception as e:
                        self.log.warning("Голосовой ввод: обработка ИИ не удалась: %s", e)
            except Exception as e:
                self.log.exception("Голосовой ввод")
                target = "" if kind == "live" else phrase.text(state["engine"], final=True)
                error = str(e)
            self._ui_calls.put((self._dictation_result, (sid, kind, target, error)))
        threading.Thread(target=work, name="dictation", daemon=True).start()

    def _dictation_result(self, sid, kind, target, error, attempt=0):
        state = self._dictation_sessions[sid]
        if getattr(self, "_tray_panel", None) is not None and not state["blocked"]:
            # Результаты последовательны: до обработки этого следующий не придёт.
            # После закрытия меню writer ещё раз проверит исходное поле и каретку.
            self._tray_panel.after_close = lambda: self._dictation_result(sid, kind, target, error, attempt)
            return
        if not state["blocked"] and attempt < 20 and dictation.modifiers_down():
            # Дождаться отпускания клавиш сочетания завершения.
            self.root.after(40, self._dictation_result, sid, kind, target, error, attempt + 1)
            return
        try:
            if error and kind != "live":
                state["error"] = error
                self._journal_note("Голосовой ввод: ошибка", error)
            if not target and kind == "live":
                return
            full = state["completed"] + target
            if kind == "pause":
                if full:
                    full = full.rstrip() + " "
                state["completed"] = full
                state["phrase"] = dictation.Phrase()
            if full and full != state["inserted"] and not state["blocked"]:
                backs, text = dictation.plan_update(state["inserted"], full)
                try:
                    state["writer"].replace(self.root, backs, text)
                    state["inserted"] = full
                except Exception as e:
                    state["blocked"] = True
                    self.log.warning("Ввод в исходное поле остановлен: %s", e)
            if kind == "final":
                self._dictation_sessions.pop(sid, None)
                if sid == self._dictation_sid:
                    self._close_dictation_toast()
                if not self._dictation_sessions:
                    if getattr(self, "tq", None) is not None:
                        self.tq.set_paused(self._pause_transcription())
                    if self._dictation_engine is not None and not self.settings.get("dictation_prewarm"):
                        self._dictation_idle_job = self.root.after(10 * 60 * 1000, self._release_dictation_engine)
                if full.strip():
                    self._last_dictation = full.strip()
                if state["blocked"] and full.strip():
                    self.toast("Ввод прерван. Можно скопировать всю диктовку.", seconds=15,
                               action=("Скопировать", lambda: self.copy_dictation(full.strip())))
                elif state.get("error"):
                    self.toast("Голосовой ввод: " + state["error"], seconds=8)
        finally:
            self._dictation_busy = False
            if self._dictation_pending:
                self._dictation_process(*self._dictation_pending.pop(0))

    def copy_dictation(self, text=None):
        text = text or self._last_dictation
        if not text:
            self.toast("Пока нет готовой диктовки.", seconds=4)
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    def _pause_transcription(self):
        return bool(self._dictation_sessions) or (self.detector.blocks_analysis and self.auto_pause.get())

    def transcribe_queue(self):
        if getattr(self, "tq", None) is None:
            self.tq = tr_mod.TranscriptionQueue(
                self.make_asr_engine, language=self._asr_language(), log=self.log,
                on_done=lambda key, st: self._ui_calls.put((self._transcribed, (key, st))))
        return self.tq

    def llm_router(self, model=None):
        """Куда идут итоги и чат: GigaChat через посредника, если включён и есть код доступа, иначе Ollama."""
        import gigachat
        s = self.settings
        local = (model or s.get("ollama_model") or DEFAULT_MODEL).strip()
        code = (s.get("giga_code") or "").strip()
        mask = bool(s.get("privacy_mask", True))
        sig = (code, s.get("giga_proxy_url"), s.get("giga_model"), local, bool(s.get("giga_enabled")), mask,
               s.get("kanban_token"), s.get("crm_password"), s.get("crm_login"))
        if getattr(self, "_router_sig", None) != sig or getattr(self, "_router", None) is None:
            client = self.giga_client() if s.get("giga_enabled") and self.giga_pass_available() else None
            self._router = gigachat.LlmRouter(local, client, s.get("giga_model") or gigachat.DEFAULT_MODEL,
                                              notify=self._giga_fallback, mask=mask, log=self._giga_logged)
            self._router_sig = sig
        return self._router

    def _giga_logged(self, meeting, what, chars, masked, ok, error=""):
        self.cloud_log.add("GigaChat", meeting, what, chars, masked, ok, error)

    def privacy_words(self):
        return privacy.parse_words(self.settings.get("privacy_words", ""))

    def is_confidential(self, wav):
        return privacy.wav_confidential(wav, self.privacy_words())

    def toggle_confidential(self, wav):
        now = not self.is_confidential(wav)
        try:
            privacy.set_confidential(wav, now)
        except (OSError, ValueError):
            messagebox.showerror("Конфиденциальность", "Не удалось изменить описание встречи. "
                                 "Проверьте файл и доступ к нему.", parent=self.root)
            return
        self._journal_note("Встреча помечена как конфиденциальная" if now else "Пометка «Конфиденциально» снята",
                           Path(wav).stem, "user")
        self.refresh_records()
        self.show_meeting(wav, force=True)

    def _giga_fallback(self, reason):
        self._ui_calls.put((lambda: self._journal_note(
            "GigaChat недоступен", f"{reason}. Использую локальную модель.", "auto"), ()))

    def giga_pass_available(self, code=None):
        """GigaChat пускает по коду доступа, по подключённому Канбану или по входу в CRM — что-то одно."""
        code = self.settings.get("giga_code") if code is None else code
        return bool((code or "").strip() or self.settings.get("kanban_token") or self.crm_configured())

    def giga_client(self, code=None, timeout=180):
        import gigachat
        s = self.settings
        code = s.get("giga_code") if code is None else code
        crm = (lambda: self.crm_client().session_token()) if self.crm_configured() else None
        return gigachat.ProxyClient(code, s.get("giga_proxy_url") or gigachat.PROXY_URL, timeout=timeout,
                                    kanban_token=s.get("kanban_token") or "", crm_token=crm)

    def check_giga(self, code, parent=None):
        def worker():
            try:
                msg = self.giga_client(code, timeout=30).check()
                show = messagebox.showinfo
            except Exception as e:
                msg, show = f"Не получилось: {e}", messagebox.showwarning
            self._ui_calls.put((lambda: show("GigaChat", msg, parent=parent or self.root), ()))
        threading.Thread(target=worker, daemon=True).start()

    def _gigaam_fallback(self, reason):
        """Из потока расшифровки: GigaAM не сработала, дальше — Whisper."""
        self._ui_calls.put((lambda: self._journal_note(
            "GigaAM недоступна", f"{reason}. Расшифровываю моделью Whisper.", "auto"), ()))

    CATCH_UP_DAYS = 3

    def catch_up_transcription(self):
        """Свежие записи без расшифровки (восстановленные после закрытия программы, пропущенные при обновлении)
        ставятся в очередь сами, если включена автоматическая расшифровка. Каждая запись — один раз за запуск."""
        try:
            if getattr(self, "_catchup_job", None) is not None:
                self.root.after_cancel(self._catchup_job)
            self._catchup_job = self.root.after(15 * 60 * 1000, self.catch_up_transcription)
            if (not self.auto_transcribe.get() or self.recorder is not None or self._saving_threads
                    or self.detector.blocks_analysis):
                return
            if not tr_mod.LocalWhisper.available()[0]:
                return
            tried = self._catchup_tried
            limit = time.time() - self.CATCH_UP_DAYS * 86400
            items = rec_mod.list_recordings(self.rec_folder, meta_cache=self._record_meta)
            todo, summaries = [], []
            auto_summary = self.auto_summary.get()
            for it in items:
                p = it["path"]
                if str(p) in tried or p in self._short_recordings:
                    continue
                if it["has_transcript"]:                   # расшифровка есть, итогов нет — тоже догоняем
                    if it["has_summary"] or not auto_summary:
                        continue
                    try:
                        recent = p.with_suffix(".transcript.json").stat().st_mtime >= limit
                    except OSError:
                        recent = False
                    if recent:
                        tried.add(str(p))
                        summaries.append(p)
                    continue
                if it.get("audio_deleted") or it.get("no_audio_sources"):
                    continue
                try:
                    if p.stat().st_mtime < limit or (it.get("duration_sec") or 0) < 20:
                        continue
                except OSError:
                    continue
                todo.append(p)
            added = []
            if todo:
                tried.update(str(p) for p in todo)
                q = self.transcribe_queue()
                q.set_paused(self._pause_transcription())
                added = [p for p in todo if q.add(p)]
                if added:
                    self._journal_note("Расшифровка поставлена в очередь", f"Записи без расшифровки: {len(added)}", "auto")
            # Архив уже прочитан: ставим всю серию в очередь и обновляем список один раз.
            if summaries and self._queue_summaries(summaries, automatic=True):
                self._next_summary(items=items)
            elif added:
                self.refresh_records(items=items)
                self.refresh_status()
        except Exception:
            self.log.exception("Догоняющая расшифровка")

    def transcribe_files(self, paths, force=False):
        paths = [p for p in paths if Path(p) not in self._short_recordings]
        if not paths:
            return
        ok, why = tr_mod.LocalWhisper.available()
        if not ok:
            messagebox.showerror("Расшифровка", why, parent=self.root)
            return
        q = self.transcribe_queue()
        q.set_paused(self._pause_transcription())
        added = [p for p in paths if q.add(p)]
        if added:
            self._journal_note("Расшифровка поставлена в очередь", f"Файлов: {len(added)}", "user")
        self.refresh_records()
        self.refresh_status()

    @staticmethod
    def summary_path(wav):
        wav = Path(wav)
        return wav.with_name(wav.stem + ".summary.json")

    def make_protocol(self, wav, notify="", *, open_after=False):
        wav = Path(wav)
        try:
            path = report_mod.write_protocol(wav)
        except Exception:
            self.log.exception("Протокол не создан")
            path = None
        if path is None:
            if open_after:
                messagebox.showinfo("Протокол", "Протокол появится после расшифровки встречи.", parent=self.root)
            return
        previous = self._protocol_jobs.get(wav, {})
        self._protocol_jobs[wav] = {"notify": notify or previous.get("notify"),
                                    "open": open_after or previous.get("open")}
        self._next_protocol()
        self.refresh_status()

    def _next_protocol(self):
        """Собираем по одному документу, даже если одновременно закончились несколько встреч."""
        if self._protocol_busy or not self._protocol_jobs:
            return
        wav, job = next(iter(self._protocol_jobs.items()))
        self._protocol_busy = True

        def worker():
            try:
                data = report_mod.prepare_docx(wav)
            except Exception:
                self.log.exception("Протокол Word не создан, остаётся HTML")
                data = None
            self._ui_calls.put((self._protocol_ready, (wav, job, data)))

        threading.Thread(target=worker, name="protocol", daemon=True).start()

    def _protocol_ready(self, wav, job, data):
        try:
            # Удаление снимает задание, правка заголовка или голосов заменяет его новым.
            if self._protocol_jobs.get(wav) is not job:
                return
            del self._protocol_jobs[wav]
            path = report_mod.protocol_paths(wav)[0]
            if not path.is_file():
                return
            if data is not None:
                try:
                    path = report_mod.save_docx(wav, data)
                except OSError:
                    self.log.exception("Не удалось сохранить Word, остаётся HTML")
            self._journal_note("Протокол готов", path.name, "auto", file=path.name)
            if job["open"]:
                self.open_path(path)
            if job["notify"]:
                self.toast(job["notify"], path)
            if self.settings.get("kanban_token") and self.settings.get("kanban_auto", True):
                self.kanban_push(wav)
            if self.crm_configured() and self.settings.get("crm_auto", True):
                self.crm_push(wav)
        finally:
            self._protocol_busy = False
            self._next_protocol()
            self.refresh_status()

    # ------------------------------------------------------------------
    # Канбан: отправка встреч во вкладку «Встречи»
    # ------------------------------------------------------------------
    def kanban_status_text(self):
        if not self.settings.get("kanban_token"):
            return "Не подключён."
        return "Подключён: " + (self.settings.get("kanban_email") or "аккаунт Канбана")

    def kanban_push(self, wav, manual=False):
        token = self.settings.get("kanban_token")
        if not token:
            return
        if self.is_confidential(wav):
            if manual:
                messagebox.showinfo("Канбан", "Встреча помечена как конфиденциальная и в Канбан не отправляется. "
                                    "Снимите пометку в меню «Ещё», если это нужно.", parent=self.root)
            return
        import kanban_sync
        with_text = bool(self.settings.get("kanban_transcript", False))

        def work():
            try:
                if self.is_confidential(wav):
                    return
                kanban_sync.push(token, wav, with_transcript=with_text)
                self.cloud_log.add("Канбан", Path(wav).stem,
                                   "итоги, задачи и расшифровка" if with_text else "итоги и задачи")
                note = ("Встреча отправлена в Канбан", Path(wav).stem)
            except kanban_sync.KanbanError as e:
                self.cloud_log.add("Канбан", Path(wav).stem, "итоги и задачи", ok=False, error=str(e))
                note = ("Канбан: встреча не отправлена", str(e))
            except Exception as e:
                self.log.exception("Отправка в Канбан")
                note = ("Канбан: встреча не отправлена", f"{type(e).__name__}: {e}")
            ok = note[0].startswith("Встреча")

            def done():
                self._journal_note(note[0], note[1], "user" if manual else "auto")
                if manual:
                    (messagebox.showinfo if ok else messagebox.showwarning)(
                        "Канбан", "Встреча отправлена во вкладку «Встречи»." if ok else note[1], parent=self.root)
            self._ui_calls.put((done, ()))
        threading.Thread(target=work, name="kanban-push", daemon=True).start()

    # ------------------------------------------------------------------
    # CRM «Этажи»: протоколы встреч (правила те же, что для Канбана)
    # ------------------------------------------------------------------
    def crm_configured(self):
        s = self.settings
        return bool(s.get("crm_login") and s.get("crm_password"))

    def crm_base(self):
        """Адрес CRM: свой (если вписан в настройках) → полученный с сервера → встроенный."""
        import crm_sync
        s = self.settings
        return crm_sync.normalize_url(s.get("crm_url") or s.get("crm_url_remote") or crm_sync.DEFAULT_URL)

    def crm_rediscover(self):
        """Адрес мог поменяться: спросить актуальный у нашего сервера. True — адрес новый, стоит повторить."""
        import crm_sync
        if self.settings.get("crm_url"):
            return False                                  # адрес вписан вручную — не трогаем
        new = crm_sync.discover_url()
        if new and new != self.crm_base():
            self.settings["crm_url_remote"] = new
            self._crm = None
            self._ui_calls.put((self.save_settings, ()))
            self._ui_calls.put((lambda: self._journal_note("CRM: новый адрес", new, "auto"), ()))
            return True
        return False

    def crm_client(self):
        import crm_sync
        s = self.settings
        key = (self.crm_base(), s.get("crm_product"), s.get("crm_login"), s.get("crm_password"))
        if getattr(self, "_crm_key", None) != key or getattr(self, "_crm", None) is None:
            self._crm = crm_sync.Client(self.crm_base(), s.get("crm_product"), s.get("crm_login"),
                                        crm_sync.unprotect_password(s.get("crm_password")))
            self._crm_key = key
        return self._crm

    def crm_push(self, wav, manual=False):
        import crm_sync
        if not self.crm_configured():
            return
        if self.is_confidential(wav):
            if manual:
                messagebox.showinfo("CRM", "Встреча помечена как конфиденциальная и в CRM не отправляется.",
                                    parent=self.root)
            return
        if not crm_sync.ready():
            if manual:
                messagebox.showinfo("CRM", "Загрузка протоколов в CRM ещё не настроена: нужно описание запроса "
                                    "API протоколов. Вход в CRM можно проверить в настройках.", parent=self.root)
            return
        with_text = bool(self.settings.get("kanban_transcript", False))

        def work():
            try:
                if self.is_confidential(wav):
                    return
                try:
                    crm_sync.push(self.crm_client(), wav, with_transcript=with_text)
                except crm_sync.CrmError as e:
                    if not (crm_sync.address_problem(e) and self.crm_rediscover()):
                        raise
                    if not self.is_confidential(wav):
                        crm_sync.push(self.crm_client(), wav, with_transcript=with_text)   # по новому адресу
                    else:
                        return
                self.cloud_log.add("CRM", Path(wav).stem, "итоги, задачи и расшифровка" if with_text else "итоги и задачи")
                note = ("Протокол отправлен в CRM", Path(wav).stem)
            except crm_sync.CrmError as e:
                self.cloud_log.add("CRM", Path(wav).stem, "итоги и задачи", ok=False, error=str(e))
                note = ("CRM: протокол не отправлен", str(e))
            except Exception as e:
                self.log.exception("Отправка в CRM")
                note = ("CRM: протокол не отправлен", f"{type(e).__name__}: {e}")
            ok = note[0].startswith("Протокол")

            def done():
                self._journal_note(note[0], note[1], "user" if manual else "auto")
                if manual:
                    (messagebox.showinfo if ok else messagebox.showwarning)(
                        "CRM", "Протокол отправлен во вкладку «Протоколы»." if ok else note[1], parent=self.root)
            self._ui_calls.put((done, ()))
        threading.Thread(target=work, name="crm-push", daemon=True).start()

    def crm_check(self, product_name, login, password, parent=None, on_ok=None, url=None):
        """Проверить вход в CRM; при успехе сохранить логин, пароль (зашифрованным) и проект.
        Адрес: вписанный вручную, иначе полученный с нашего сервера, иначе встроенный."""
        import crm_sync
        manual = crm_sync.normalize_url(url) if url is not None else None

        def work():
            products, product = [], ""
            try:
                pwd = password or crm_sync.unprotect_password(self.settings.get("crm_password"))
                base = manual or self.crm_base()
                try:
                    who, default, products = crm_sync.Client(base, "", login, pwd).info()
                except crm_sync.CrmError as e:
                    if manual or not (crm_sync.address_problem(e) and self.crm_rediscover()):
                        raise
                    who, default, products = crm_sync.Client(self.crm_base(), "", login, pwd).info()
                chosen = next((pid for pid, name in products if name == product_name), "")
                product = chosen or default
                blob = crm_sync.protect_password(pwd)
                err = ""
            except Exception as e:
                who, blob, err = "", "", str(e)

            def done():
                if err:
                    messagebox.showwarning("CRM", "Не удалось войти: " + err, parent=parent or self.root)
                    return
                pname = next((name for pid, name in products if pid == product), "")
                self.settings.update(crm_product=product, crm_product_name=pname, crm_products=products,
                                     crm_login=login.strip(), crm_password=blob, crm_name=who)
                if url is not None:
                    self.settings["crm_url"] = manual or ""      # пусто — адрес снова автоматический
                self._crm = None
                self.save_settings()
                messagebox.showinfo("CRM", f"Вход работает: {who}." + (f" Проект: {pname}." if pname else ""),
                                    parent=parent or self.root)
                if on_ok:
                    on_ok()
            self._ui_calls.put((done, ()))
        threading.Thread(target=work, name="crm-check", daemon=True).start()

    def _crm_product_choice(self, name):
        """Проект, выбранный в списке настроек (если поменяли без повторной проверки входа)."""
        pid = next((p for p, n in self.settings.get("crm_products") or [] if n == name), None)
        return {"crm_product": pid, "crm_product_name": name} if pid else {}

    def crm_disconnect(self):
        for key in ("crm_password", "crm_name"):
            self.settings.pop(key, None)
        self._crm = None
        self.save_settings()

    def kanban_disconnect(self):
        for key in ("kanban_token", "kanban_email"):
            self.settings.pop(key, None)
        self.save_settings()

    def kanban_check(self, parent=None):
        import kanban_sync
        token = self.settings.get("kanban_token")

        def work():
            try:
                msg, show = "Подключение работает: " + kanban_sync.check(token), messagebox.showinfo
            except Exception as e:
                msg, show = f"Не получилось: {e}", messagebox.showwarning
            self._ui_calls.put((lambda: show("Канбан", msg, parent=parent or self.root), ()))
        threading.Thread(target=work, name="kanban-check", daemon=True).start()

    def kanban_connect_dialog(self, parent, on_done=None):
        import kanban_sync
        win = tk.Toplevel(parent)
        win.title("Подключить Канбан")
        win.transient(parent)
        win.grab_set()
        frm = ttk.Frame(win, padding=18)
        frm.pack(fill="both", expand=True)
        email, password, status = tk.StringVar(), tk.StringVar(), tk.StringVar()
        ttk.Label(frm, text="Почта аккаунта Канбана").pack(anchor="w")
        e1 = ttk.Entry(frm, textvariable=email, width=38)
        e1.pack(fill="x", pady=(2, 8))
        ttk.Label(frm, text="Пароль").pack(anchor="w")
        ttk.Entry(frm, textvariable=password, show="•", width=38).pack(fill="x", pady=(2, 8))
        ttk.Label(frm, text="Пароль используется один раз для получения ключа доступа и нигде не сохраняется.",
                  style="Small.TLabel", wraplength=340, justify="left").pack(anchor="w")
        ttk.Label(frm, textvariable=status, foreground="#b00020", wraplength=340, justify="left").pack(
            anchor="w", pady=(8, 0))
        row = ttk.Frame(frm)
        row.pack(fill="x", pady=(12, 0))
        btn = ttk.Button(row, text="Подключить", style="Accent.TButton")
        btn.pack(side="right")
        ttk.Button(row, text="Отмена", command=win.destroy).pack(side="right", padx=(0, 8))

        def finish(result, error):
            if not win.winfo_exists():
                return
            btn.config(state="normal")
            if error:
                status.set(error)
                return
            token, mail = result
            self.settings.update(kanban_token=token, kanban_email=mail)
            self.save_settings()
            win.destroy()
            if on_done:
                on_done()
            messagebox.showinfo("Канбан", f"Подключено: {mail}.\nГотовые встречи будут уходить во вкладку «Встречи».",
                                parent=parent)

        def go():
            mail, pw = email.get(), password.get()
            btn.config(state="disabled")
            status.set("Подключаюсь…")

            def work():
                try:
                    result, error = kanban_sync.connect(mail, pw), ""
                except kanban_sync.KanbanError as e:
                    result, error = None, str(e)
                except Exception as e:
                    result, error = None, f"{type(e).__name__}: {e}"
                self._ui_calls.put((lambda: finish(result, error), ()))
            threading.Thread(target=work, name="kanban-connect", daemon=True).start()
        btn.config(command=go)
        win.bind("<Return>", lambda _e: go())
        win.bind("<Escape>", lambda _e: win.destroy())
        e1.focus_set()

    def open_path(self, path):
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except (OSError, AttributeError) as e:
            messagebox.showerror("Открыть файл", f"Не удалось открыть: {e}")

    def toast(self, text, path=None, seconds=25, action=None, compact=False):
        """Небольшое окно в углу экрана: не мешает, закрывается само.
        compact=True — совсем маленькое, без кнопки «Закрыть» (для голосового ввода).
        Во время встречи (если не отключено в настройках) обычные уведомления
        откладываются до её конца — всплывающие окна на общем экране не нужны."""
        if self._quiet_enabled() and self.detector.in_meeting:
            if compact:
                return None
            queue = getattr(self, "_deferred_toasts", None)
            if queue is None:
                queue = self._deferred_toasts = []
            if len(queue) < 10:
                queue.append((text, path, seconds, action))
            return None
        try:
            win = widgets.CornerPopup(self.root, width=190 if compact else 300, compact=compact)
            frame = win.content
            # Первый поиск шрифта для эмодзи на Windows может задержать «Говорите» на секунду.
            if compact and text.startswith("🎙 ") and self._tools.get("mic"):
                text = text.removeprefix("🎙 ")
                win.mic_icon = self._tools["mic"]
                ttk.Label(frame, image=win.mic_icon).pack(side="left")
            win.label = ttk.Label(frame, text=text, font=(theme.FONT, 9, "bold" if compact else "normal"),
                                  wraplength=win.wrap, justify="left")
            win.label.pack(anchor="w")
            if not compact:
                win.bind("<Escape>", lambda _e: win.destroy())
                win.button("Закрыть", win.destroy)
                if path is not None:
                    win.button("Открыть", lambda: (self.open_path(path), win.destroy()), primary=action is None)
                if action is not None:
                    win.button(action[0], lambda: (action[1](), win.destroy()), primary=True)
            win.show()
            win.later(seconds * 1000, win.destroy)
            return win
        except tk.TclError:
            return None

    def cancel_transcription(self, wav=None):
        tq = getattr(self, "tq", None)
        if tq is not None:
            if wav is None or str(wav) == tq.current:
                tq.cancel()
            if wav is None:
                for st in tq.status.values():
                    if st["state"] == "queued":
                        st["state"] = "cancelled"
            else:
                tq.cancel(wav)
        self.refresh_records()
        self.refresh_status()

    def _transcribed(self, key, st):
        name = Path(key).name
        if st["state"] == "done":
            self._journal_note("Расшифровка готова", name, "auto", file=name)
            self.last_event_text = ""
            try:
                import titles
                titles.apply_initial_name(key)           # название из окна встречи или слов разговора + дата
            except Exception:
                self.log.exception("Название встречи не записано")

            def after():
                if self.auto_summary.get():
                    self.request_summary(key, automatic=True)
                else:
                    self.make_protocol(key, notify="Расшифровка встречи готова")
            if self.voices_wanted():
                self.run_voices(key, then=after)       # сначала голоса: имена попадут в итоги и протокол
            else:
                after()
        elif st["state"] == "error":
            self._journal_note("Ошибка расшифровки", f"{name}: {st['error']}", "auto", file=name)
            self.last_event_text = f"Расшифровка не удалась: {st['error'][:150]}"
        self.refresh_records()
        self.refresh_status()

    def demote_unsure_voices(self):
        """Один раз: имена голосов, подставленные прошлыми версиями без уверенности, становятся предположениями."""
        if self.settings.get("voices_unsure_fixed"):
            return

        def work():
            import voices
            n = 0
            for sp in Path(self.rec_folder).glob("*.speakers.json"):
                try:
                    n += voices.demote_unsure(sp.with_name(sp.name[:-len(".speakers.json")] + ".wav"))
                except Exception:
                    self.log.exception("Голоса: %s", sp.name)
            self.settings["voices_unsure_fixed"] = True

            def done():
                self.save_settings()
                if n:
                    self._journal_note("Голоса уточнены", f"Неуверенные подписи сняты во встречах: {n}", "auto")
                    self.refresh_records()
                    if self.selected is not None:
                        self.show_meeting(self.selected, force=True)
            self._ui_calls.put((done, ()))
        threading.Thread(target=work, daemon=True).start()

    def backfill_titles(self):
        """Один раз: дать названия старым записям без названия (ничего не удаляется, ручные названия целы)."""
        if self.settings.get("titles_backfilled"):
            return

        def work():
            try:
                import titles
                n = titles.backfill(self.rec_folder)
            except Exception:
                self.log.exception("Названия старых записей")
                return
            self.settings["titles_backfilled"] = True
            self.save_settings()
            if n:
                self._ui_calls.put((lambda: (self.refresh_records(), self._journal_note(
                    "Названия старых записей", f"Присвоено названий: {n}", "auto")), ()))
        threading.Thread(target=work, name="titles", daemon=True).start()

    def housekeeping(self):
        """Раз в сутки: удалить старое аудио, у которого есть расшифровка."""
        days = int(self.settings.get("keep_audio_days", 0))
        protect = []                                      # идущая запись — .part.wav и без расшифровки, её не трогаем
        tq = getattr(self, "tq", None)
        if tq is not None:
            protect += [k for k, st in tq.status.items() if st["state"] not in ("done", "error", "cancelled")]

        def work():
            try:
                removed, freed = daily.audio_cleanup(self.rec_folder, days, protect=protect)
            except Exception:
                self.log.exception("Очистка записей")
                return
            if removed:
                self._ui_calls.put((self._cleaned, (len(removed), freed, days)))
        threading.Thread(target=work, name="housekeeping", daemon=True).start()
        try:
            self.root.after(24 * 3600 * 1000, self.housekeeping)
        except tk.TclError:
            pass

    def _cleaned(self, count, freed, days):
        self._journal_note("Старое аудио удалено", f"Записей: {count}, освобождено {freed / 1048576:.0f} МБ; "
                           f"срок хранения {days} дн., тексты и протоколы сохранены", "auto")
        self.refresh_records()

    def _update_timer(self):
        """Проверка раз в час (запрос к GitHub лёгкий); без сети — повтор через 10 минут."""
        self.check_updates(manual=False)
        try:
            self.root.after(3600 * 1000, self._update_timer)
        except tk.TclError:
            pass

    def check_updates(self, manual=False):
        if not manual and not self.settings.get("check_updates", True):
            return
        self._last_update_check = time.time()

        def work():
            try:
                found, error = daily.check_update(APP_VERSION), ""
            except Exception as e:
                found, error = None, str(e)
            self._ui_calls.put((self._update_checked, (found, error, manual)))
        threading.Thread(target=work, name="update-check", daemon=True).start()

    def _update_checked(self, found, error, manual):
        if found is None:
            if manual:
                messagebox.showinfo("Обновления", f"Не удалось проверить: {error}" if error else
                                    f"Установлена последняя версия ({APP_VERSION}).")
            if error and not manual:
                self.root.after(10 * 60 * 1000, lambda: self.check_updates(manual=False))
            return
        version, asset, page = found
        if self.settings.get("skip_version") == version and not manual:
            return
        self.update_found = found
        self.last_event_text = f"Доступна новая версия {version}"
        self.show_update_button(version)
        self.refresh_status()
        if manual:
            self.show_window()
            self._offered_version = None
            if getattr(self, "_update_toast", None) is None:
                self.update_toast(found)
            return
        self._offer_update()

    def _offer_update(self):
        """Само предлагает обновиться: окошко в углу экрана (даже если программа свёрнута в трей)."""
        found = getattr(self, "update_found", None)
        if not found or getattr(self, "_update_toast", None) is not None:
            return
        version = found[0]
        busy = self.recorder is not None or self.detector.state != IDLE or bool(self._dictation_sessions)
        what = daily.update_offer(version, self.settings, time.time(), busy)
        if what == "wait":
            try:
                self.root.after(120 * 1000, self._offer_update)       # после встречи
            except tk.TclError:
                pass
            return
        if what == "hide" or getattr(self, "_offered_version", None) == version:
            return
        self._offered_version = version
        self.update_toast(found)                          # одно окошко с кнопками, без второго уведомления

    def update_toast(self, found):
        version, asset, page = found
        try:
            win = self._update_toast = widgets.CornerPopup(self.root, width=324, height=176)
            ttk.Label(win.content, text=f"Доступна версия {version}", font=(theme.FONT, 11, "bold"),
                      wraplength=win.wrap).pack(anchor="w")
            ttk.Label(win.content, text=f"Сейчас {APP_VERSION}. Записи и настройки сохранятся.",
                      style="Muted.TLabel", wraplength=win.wrap, justify="left").pack(anchor="w", pady=(4, 0))

            def close():
                self._update_toast = None
                if win.winfo_exists():
                    win.destroy()

            def now():
                close()
                self.show_window()
                self.install_found_update()

            def later():
                self.settings["update_snooze_until"] = time.time() + 12 * 3600
                self.settings["update_snooze_version"] = version
                self.save_settings()
                close()

            def skip():
                self.settings["skip_version"] = version
                self.save_settings()
                self.hide_update_button()
                close()
            win.bind("<Escape>", lambda _e: close())
            win.protocol("WM_DELETE_WINDOW", close)
            win.button("Пропустить", skip)
            win.button("Позже", later)
            win.button("Обновить", now, primary=True)
            win.show()
        except tk.TclError:
            self._update_toast = None

    def install_found_update(self):
        found = getattr(self, "update_found", None)
        if not found:
            return
        version, asset, page = found
        code = (asset or {}).get("code")
        if updater.can_update_code(code):
            self.start_update(code["version"], code, code_only=True)       # только код: exe не меняется
        elif updater.can_self_update() and asset and asset.get("url"):
            self.start_update(version, asset)
        else:
            import webbrowser
            webbrowser.open((asset or {}).get("url") or page)

    def start_update(self, version, asset, code_only=False):
        if self.recorder is not None or self.detector.in_meeting:
            messagebox.showinfo("Обновление", "Сейчас идёт встреча или запись. Обновите программу после неё: "
                                "⚙ → «Хранение» → «Проверить сейчас».", parent=self.root)
            return
        tq = getattr(self, "tq", None)
        if (tq is not None and tq.busy()) or self.analysis_running:
            if not messagebox.askyesno("Обновление", "Сейчас обрабатывается встреча. Обработка продолжится после "
                                       "обновления заново. Обновить сейчас?", parent=self.root):
                return
        win = tk.Toplevel(self.root)
        win.title("Обновление Meeting Hub")
        win.transient(self.root)
        win.resizable(False, False)
        box = ttk.Frame(win, padding=20)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text=f"Обновление до версии {version}", style="H2.TLabel").pack(anchor="w")
        label = ttk.Label(box, text="Скачиваю…", style="Muted.TLabel", width=52)
        label.pack(anchor="w", pady=(8, 6))
        bar = ttk.Progressbar(box, mode="determinate", maximum=100, length=420)
        bar.pack(fill="x")
        cancel = threading.Event()
        btn = ttk.Button(box, text="Отмена", command=cancel.set)
        btn.pack(anchor="e", pady=(14, 0))
        win.protocol("WM_DELETE_WINDOW", cancel.set)

        def progress(done, total):
            def ui():
                if total:
                    bar["value"] = done * 100 / total
                    label.config(text=f"Скачиваю: {done / 1048576:.0f} из {total / 1048576:.0f} МБ")
            self._ui_calls.put((ui, ()))

        def work():
            try:
                path = updater.download(asset, self.data_dir / "updates", progress=progress, cancel=cancel)
                self._ui_calls.put((finish, (path, "")))
            except Exception as e:
                self._ui_calls.put((finish, (None, str(e))))

        def finish(path, error):
            if path is None:
                try:
                    win.destroy()
                except tk.TclError:
                    pass
                if "отменено" not in error:
                    messagebox.showerror("Обновление", error, parent=self.root)
                return
            label.config(text="Устанавливаю… Программа перезапустится сама.")
            bar["value"] = 100
            btn.state(["disabled"])
            self._journal_note("Обновление", f"Установка версии {version}" + (" (только код)" if code_only else ""),
                               "user")
            try:
                if code_only:
                    updater.install_code(path, self.data_dir, version)
                    updater.restart_self()
                else:
                    updater.launch_installer(path)
            except (OSError, updater.UpdateError) as e:
                messagebox.showerror("Обновление", f"Не удалось запустить установку: {e}", parent=self.root)
                win.destroy()
                return
            self.root.after(1500, self.quit_app)
        threading.Thread(target=work, name="update-download", daemon=True).start()

    def _save_journal_entry(self, data):
        try:
            self._insert_journal_row(self.store.log(data), select=True)
        except Exception:
            self.log.exception("Не удалось обновить журнал встречи")

    def _journal_note(self, event, reason, initiator="auto", **extra):
        self._save_journal_entry({"prev": self.detector.state, "new": self.detector.state, "event": event,
                                  "reason": reason, "initiator": initiator, **extra})
        self.log.info("%s | %s | %s", event, reason, extra)

    def toggle_recording_button(self):
        if self.recorder is not None:
            self.stop_recording("Пользователь остановил запись", "user")
            if self.detector.state in (IN_MEETING, ENDING):
                self.user_action("manual_end")             # вручную остановил — «встреча закончилась?» не спрашиваем
        else:
            self.start_recording("Пользователь начал запись", "user", by_meeting=self.detector.in_meeting)

    def meeting_mic_option(self):
        """Меню запоминает запись и встречу. У Zoom панель звонка может быть без заголовка."""
        rec, cand = self.recorder, self.detector.candidate
        if rec is None or self.detector.state != IN_MEETING or not cand or not meeting_mic.can_watch(cand.app, cand.title):
            return None, ""
        return (rec, cand), self._mic_wait_hint if rec.mic_wait is not None else ""

    def pause_until_meeting_mic(self, target):
        rec, cand = target
        if rec is not self.recorder or cand is not self.detector.candidate or self.detector.state != IN_MEETING:
            return
        self._mic_wait_hint = "Проверяю микрофон встречи…"
        wait = rec.set_mic_muted(True, until_meeting=True)
        since = time.time()
        self._muted_speech_asked = False
        self.last_event_text = ""
        self._journal_note("Микрофон в записи выключен", "До включения во встрече", "user")

        def report(state):
            self._ui_calls.put((self._meeting_mic_result, (rec, wait, state)))

        def work():
            try:
                opened = meeting_mic.wait_for_unmute(cand.app, cand.title, wait, report, since=since)
                # Не ждём, пока Tk разберёт очередь: переключаем дорожку сразу при подтверждении.
                if (opened and self.recorder is rec and self.detector.candidate is cand
                        and self.detector.state == IN_MEETING and rec.finish_mic_wait(wait, resume=True)):
                    report("resumed")
            except Exception:
                self.log.exception("Не удалось проверить микрофон встречи")
                report("unknown")

        threading.Thread(target=work, name="meeting-mic", daemon=True).start()
        self.refresh_status()

    def _meeting_mic_result(self, rec, wait, state):
        if self.recorder is not rec:
            return
        if state == "resumed" and not rec.mic_muted:
            self.last_event_text = "Микрофон включён во встрече. Запись голоса возобновлена."
            self._journal_note("Микрофон в записи включён автоматически", "Микрофон включён во встрече", "auto")
        elif rec.mic_wait is wait:
            self.log.info("Ожидание микрофона встречи: %s", state)
            self._mic_wait_hint = {
                "off": "Жду включения во встрече",
                "on": "Во встрече уже включён · включите здесь",
                "pending": "Микрофон подключается…",
                "unknown": "Нет сигнала встречи · включите здесь",
            }[state]
        else:
            return
        self.refresh_status()

    def toggle_mic_mute(self, hold=False, muted=None):
        """Выключить/включить свой голос в записи (участники вас слышат как обычно)."""
        rec = self.recorder
        if rec is None:
            return
        if muted is None:
            muted = not rec.mic_muted
        elif muted == rec.mic_muted and not hold:
            self.refresh_status()
            return
        rec.set_mic_muted(hold or muted, hold=hold)
        self._muted_speech_asked = False
        if rec.mic_muted:
            reason = "До начала речи" if rec.auto_unmute_mic and not hold else "До ручного включения"
            self._journal_note("Микрофон в записи выключен", reason, "user")
            self.last_event_text = ""
        else:
            self.last_event_text = "Ваш голос снова записывается."
            self._journal_note("Микрофон в записи включён", self.last_event_text, "user")
        self.refresh_status()

    def toggle_recording_confidential(self):
        """Во время встречи: пометить её конфиденциальной (или снять пометку)."""
        rec = self.recorder
        if rec is None:
            return
        rec.set_confidential(not rec.confidential)
        self._journal_note("Встреча помечена как конфиденциальная" if rec.confidential
                           else "Пометка «Конфиденциально» снята", "Во время записи", "user")
        self.last_event_text = ("Встреча конфиденциальная: итоги только локально, в облако не уйдёт." if rec.confidential
                                else "Пометка «Конфиденциально» снята.")
        self.refresh_status()

    def check_muted_speech(self):
        """Рекордер уже принял решение. Здесь только журнал и уведомление, без повторного переключения."""
        rec = self.recorder
        if rec is None or not rec.muted_speech or rec.mic_hold:
            return
        rec.muted_speech = False
        quiet = self._quiet_enabled() and self.detector.in_meeting
        if not rec.mic_muted:
            self.last_event_text = "Слышна речь. Микрофон снова записывает."
            self._journal_note("Микрофон в записи включён автоматически", "Обнаружена речь", "auto")
            if not quiet:
                self.toast(self.last_event_text, seconds=12,
                           action=("Выключить снова", lambda: self.recorder is rec
                                   and not rec.mic_muted and self.toggle_mic_mute(hold=True)))
        elif not getattr(self, "_muted_speech_asked", False):
            self._muted_speech_asked = True
            self.last_event_text = "Слышна речь, но микрофон в записи выключен."
            if not quiet:
                self.toast(self.last_event_text, seconds=20,
                           action=("Включить", lambda: self.recorder is rec and rec.mic_muted and not rec.mic_hold
                                   and self.toggle_mic_mute(muted=False)))

    def toggle_system_mute(self):
        """Не писать звук компьютера (собеседники и системные звуки) / снова писать."""
        rec = self.recorder
        if rec is None:
            return
        rec.set_system_muted(not rec.system_muted)
        self._journal_note("Звук компьютера в записи " + ("выключен" if rec.system_muted else "включён"),
                           "Собеседники и системные звуки не записываются" if rec.system_muted
                           else "Звук компьютера снова записывается", "user")
        self.last_event_text = ("Звук компьютера в записи выключен: собеседников не слышно в записи."
                                if rec.system_muted else "Звук компьютера в записи включён.")
        self.refresh_status()

    def ensure_recording_consent(self):
        if self.settings.get("recording_consent"):
            return True
        self.show_window()
        ok = messagebox.askyesno(
            "Запись встреч",
            "Meeting Hub записывает ваш голос и голоса собеседников в файл на этом компьютере.\n\n"
            "Во многих странах, в том числе в России, участников нужно предупреждать о записи "
            "разговора. Вы будете предупреждать участников встреч?\n\n"
            "«Да» — разрешить запись. «Нет» — запись выключена (её можно включить позже).",
            parent=self.root)
        self.settings["recording_consent"] = bool(ok)
        if not ok:
            self.settings["record_meetings"] = False
            self.settings["record_off_by_consent"] = True
            self.record_meetings.set(False)
        elif self.settings.pop("record_off_by_consent", False):
            self.settings["record_meetings"] = True        # выключали только из-за отказа — согласие вернуло
            self.record_meetings.set(True)
        self.save_settings()
        return ok

    def start_recording(self, reason, initiator="auto", by_meeting=False):
        if self.recorder is not None:
            return
        if not self.ensure_recording_consent():
            self._journal_note("Запись не начата", "Нет согласия с условием предупреждать участников", initiator)
            return
        cand = self.detector.candidate
        meta = {"meeting": (cand.label or cand.app) if cand and cand.kind != "manual" else "",
                "window": strip_browser_suffix(cand.title) if cand and cand.title else "",
                "started_by": WHO.get(initiator, initiator), "app_version": APP_VERSION}
        rec = rec_mod.AudioRecorder(self.rec_folder, soften_mic=self.settings.get("soften_mic", True),
                                    auto_unmute_mic=self.settings.get("auto_unmute_mic", True))
        try:
            rec.start(meta)
        except Exception as e:
            self.log.exception("Запись не запущена")
            self.last_event_text = f"Запись не запущена: {e}"
            self._journal_note("Ошибка записи", f"Запись не запущена: {e}", initiator)
            self.refresh_status()
            return
        self.recorder = rec
        self._muted_speech_asked = False
        self._sync_google_calendar_title(self.rec_folder / (rec.stem + ".wav"))
        self.rec_by_meeting = by_meeting
        self.rec_errors_seen = set()
        self._journal_note("Запись начата", reason, initiator, file=rec.stem + ".wav")
        self.last_event_text = "Запись начата. Левый канал — вы, правый — собеседники."
        self.sounds_forced_on = False
        if self.settings.get("mute_win_sounds", True):
            self.mute_win_sounds()
        if self.settings.get("mute_apps", True):
            self.start_app_mute()
        self._tray_notify("Идёт запись встречи. Остановить: правая кнопка по значку у часов → «Остановить запись».",
                          "Meeting Hub: запись")
        self.refresh_status()

    def start_app_mute(self):
        """Заглушить программы из списка (мессенджеры, почта) на время записи."""
        if not winsounds.supported() or self.app_muter is not None:
            return
        cand = self.detector.candidate
        keep = (cand.app,) if cand and cand.app else ()
        self.app_muter = appmute.AppMuter(
            self.apps_backup, appmute.parse_names(self.settings.get("mute_apps_list", appmute.DEFAULT_LIST)),
            all_mode=bool(self.settings.get("mute_apps_all", False)), keep=keep, log=self.log).start()
        self._journal_note("Звуки программ заглушены", "Мессенджеры и почта на время записи", "auto")

    def stop_app_mute(self):
        muter, self.app_muter = self.app_muter, None
        if muter is not None:
            self._stopping_muters.append(muter)
            muter.stop(wait=False)  # Core Audio иногда отвечает несколько секунд

    def _return_sounds(self, why=""):
        try:
            self.stop_app_mute()
        except Exception:
            self.log.exception("Не удалось остановить приглушение программ")
        self.restore_win_sounds(why)

    def _retry_sound_restore(self):
        """Проверить отложенные изменения, например после возвращения гарнитуры."""
        try:
            self._stopping_muters = [m for m in self._stopping_muters if m.stopping]
            if not self.detector.in_meeting:
                self._restore_dnd()
            if self.recorder is None or getattr(self, "sounds_forced_on", False):
                self.restore_win_sounds()
                if self.apps_backup.exists() and not self._stopping_muters:
                    self._restore_apps()
        finally:
            self.root.after(5000, self._retry_sound_restore)

    def _restore_apps(self, manual=False):
        if self._restore_worker is not None and self._restore_worker.is_alive():
            return

        def work():
            before = appmute.pending_names(self.apps_backup)
            appmute.restore_backup(self.apps_backup, self.log)
            pending = appmute.pending_names(self.apps_backup)
            if manual or before != pending:
                self._ui_calls.put((self._sound_report, (before, pending, manual)))

        self._restore_worker = threading.Thread(target=work, name="restore-sounds", daemon=True)
        self._restore_worker.start()

    def _sound_report(self, before, pending, manual):
        lines = [name + (": ожидаю восстановления" if name in pending else ": звук возвращён") for name in before]
        for label, path in (("Звуки Windows", self.sounds_backup), ("Уведомления Windows", self.toasts_backup)):
            lines.append(label + (": ожидаю восстановления" if path.exists() else ": нет ожидающих изменений"))
        self._journal_note("Восстановление звука", "; ".join(lines), "user" if manual else "auto")
        if manual and not self.detector.in_meeting:
            self.toast("\n".join(lines), seconds=15)

    def restore_all_sounds(self):
        if self.recorder is not None or self.detector.in_meeting:
            return
        self._return_sounds("Восстановление вручную")
        self._restore_dnd("Восстановление вручную")
        self._restore_apps(manual=True)

    def mute_win_sounds(self):
        if not winsounds.supported() or winsounds.is_muted(self.sounds_backup):
            return
        try:
            n = winsounds.mute(self.sounds_backup)
        except Exception:
            self.log.exception("Звуки Windows не отключены")
            return
        if n:
            self._journal_note("Звуки Windows отключены", "На время записи, чтобы они не попали в запись", "auto")

    def restore_win_sounds(self, why=""):
        if not winsounds.supported() or not winsounds.is_muted(self.sounds_backup):
            return
        try:
            n = winsounds.restore(self.sounds_backup)
        except Exception:
            self.log.exception("Звуки Windows не восстановлены")
            return
        if n and not winsounds.is_muted(self.sounds_backup):
            self._journal_note("Звуки Windows включены", why or "Запись закончилась", "auto")

    def sounds_are_muted(self):
        return winsounds.is_muted(self.sounds_backup) or self.app_muter is not None

    # ---------- Не беспокоить во время встречи ----------
    def _quiet_enabled(self):
        return bool(self.settings.get("quiet_during_meeting", True))

    def _apply_quiet_mode(self):
        """Встреча идёт — системные уведомления выключены, свои отложены. Встреча кончилась — всё вернуть."""
        if self._quiet_enabled() and self.detector.in_meeting:
            self._close_dictation_toast()
            if self._short_prompt is not None:
                self._short_prompt.keep()
            self._enable_dnd()
            return
        self._restore_dnd()
        self._flush_deferred_toasts()
        self._ask_short_recording()

    def _enable_dnd(self):
        backup = getattr(self, "toasts_backup", None)
        if backup is None or not dnd.supported() or dnd.is_quiet(backup):
            return
        try:
            n = dnd.enable(backup)
        except Exception:
            self.log.exception("Уведомления Windows не отключены")
            return
        if n:
            self._journal_note("Уведомления Windows отключены", "На время встречи", "auto")

    def _restore_dnd(self, why=""):
        backup = getattr(self, "toasts_backup", None)
        if backup is None or not dnd.supported() or not dnd.is_quiet(backup):
            return
        try:
            n = dnd.restore(backup)
        except Exception:
            self.log.exception("Уведомления Windows не восстановлены")
            return
        if n:
            self._journal_note("Уведомления Windows включены", why or "Встреча закончилась", "auto")

    def _flush_deferred_toasts(self):
        queue = getattr(self, "_deferred_toasts", None)
        if not queue:
            return
        self._deferred_toasts = []
        text, path, seconds, action = queue[-1]
        if len(queue) > 1:
            text = f"Уведомлений за время встречи: {len(queue)}.\n" + text
        self.toast(text, path=path, seconds=seconds, action=action)

    def _tray_notify(self, text, title="Meeting Hub"):
        if self._quiet_enabled() and self.detector.in_meeting:
            return
        if self.tray is not None:
            self.tray.notify(text, title)

    def toggle_win_sounds(self):
        """Из меню значка: вручную включить звуки на время записи или снова отключить."""
        if self.sounds_are_muted():
            self.sounds_forced_on = True
            self.restore_win_sounds("Включено вручную во время записи")
            self.stop_app_mute()
        else:
            self.sounds_forced_on = False
            self.mute_win_sounds()
            self.start_app_mute()
        self.refresh_status()

    def stop_recording(self, reason, initiator="auto", cut_at=None):
        rec = self.recorder
        if rec is None:
            return
        rec.request_stop()
        self.recorder = None
        self.rec_by_meeting = False

        def work():
            try:
                result = rec.stop(cut_at=cut_at)
                error = ""
            except Exception as e:
                self.log.exception("Ошибка сохранения записи")
                result, error = None, str(e)
            self._ui_calls.put((self._recording_saved, (result, error, reason, initiator, th)))

        th = threading.Thread(target=work, name="rec-save", daemon=True)
        self._saving_threads.append(th)
        th.start()
        self._return_sounds()
        self.refresh_status()

    def _recording_saved(self, result, error, reason, initiator, thread):
        if thread in self._saving_threads:
            self._saving_threads.remove(thread)
        if result is None:
            self.last_event_text = f"Ошибка сохранения записи: {error}"
            self._journal_note("Ошибка записи", self.last_event_text, initiator)
        else:
            dur = int(result["duration"])
            note = f"{reason}. Файл {result['path'].name}, {dur // 60} мин {dur % 60} с"
            if result["trimmed"] >= 1:
                note += f"; убрано {int(result['trimmed'])} с тишины после встречи"
            if result["errors"]:
                note += ". Предупреждения: " + "; ".join(result["errors"])
            if result.get("no_audio_sources"):
                self.last_event_text = "Запись без звука: микрофон и звук компьютера недоступны."
                self._journal_note("Запись без звука", note, initiator, file=result["path"].name)
            elif 0 < result["duration"] < SHORT_RECORDING_SEC:
                # WAV уже сохранён на случай закрытия программы. До ответа не отдаём
                # запись в обработку, в том числе через догоняющую расшифровку.
                self._short_recordings[result["path"]] = (result, note, initiator)
                self.last_event_text = "Короткая запись: " + dur_text(result["duration"])
                self._ask_short_recording()
            else:
                self._keep_recording(result, note, initiator)
        self.refresh_records()
        self.refresh_status()

    def _keep_recording(self, result, note, initiator):
        wav = result["path"]
        status = "Запись сохранена с пропусками" if result["errors"] else "Запись сохранена"
        self.last_event_text = status + ": " + wav.name
        self._journal_note(status, note, initiator, file=wav.name)
        if self.auto_transcribe.get() and tr_mod.LocalWhisper.available()[0]:
            q = self.transcribe_queue()
            q.set_paused(self._pause_transcription())
            q.add(wav)
            self._catchup_tried.add(str(wav))

    def _ask_short_recording(self):
        if self._short_prompt is not None or (self._quiet_enabled() and self.detector.in_meeting):
            return
        for wav, pending in list(self._short_recordings.items()):
            if pending is None:  # перенос в корзину уже запущен
                continue
            try:
                self._short_prompt = RecordingChoice(self.root, wav, pending[0]["duration"],
                                                     lambda win, keep: self._decide_recording(win, wav, keep))
                return
            except tk.TclError:
                self.log.exception("Не удалось показать вопрос о короткой записи")
                self._keep_recording(*self._short_recordings.pop(wav))

    def _decide_recording(self, win, wav, keep):
        if win is not self._short_prompt:
            return
        self._short_prompt = None
        win.destroy()
        if keep:
            self._keep_recording(*self._short_recordings.pop(wav))
        else:
            self._short_recordings[wav] = None
            # Даже если файл занят и корзина недоступна, пользователь отменил обработку.
            self._catchup_tried.add(str(wav))

            def remove():
                try:
                    support.recycle_recording(wav)
                    error = ""
                except Exception as e:
                    error = str(e)
                self._ui_calls.put((self._recording_removed, (wav, error)))
            threading.Thread(target=remove, name="recycle-recording").start()
        self.refresh_records()
        self.refresh_status()
        self._ask_short_recording()

    def _recording_removed(self, wav, error):
        self._short_recordings.pop(wav, None)
        self.last_event_text = ("Не удалось переместить запись в корзину" if error else "Запись в корзине") + ": " + wav.name
        self._journal_note(self.last_event_text, error or "Короткая запись", "user")
        if error:
            self.toast(self.last_event_text)
        self.refresh_records()
        self.refresh_status()

    def check_recording_health(self):
        if self.recorder is None:
            return
        health = self.recorder.health()
        for name, info in health.items():
            err = info.get("error")
            if err and err not in self.rec_errors_seen:
                self.rec_errors_seen.add(err)
                hint = rec_mod.blocker_hint()
                if hint and hint not in self.rec_errors_seen:
                    self.rec_errors_seen.add(hint)
                    self._journal_note("Запись заблокирована", hint)
                self._journal_note("Ошибка записи", err)
                self.last_event_text = "Проблема с записью: " + err
        if any(info.get("disk_error") for info in health.values()):
            self.stop_recording("Ошибка записи на диск", "auto")
            return
        if health and all(info.get("error") and info.get("ended") for info in health.values()):
            hint = rec_mod.blocker_hint() or "Проверьте доступ к микрофону и звуку компьютера, затем начните запись заново."
            self.stop_recording("Запись остановлена: оба источника звука недоступны", "auto")
            self.toast("Запись остановлена: оба источника звука недоступны.\n\n" + hint)

    def _recover_recordings(self):
        try:
            recovered = rec_mod.recover_unfinished(self.rec_folder)
        except Exception:
            self.log.exception("Ошибка восстановления записей")
            return
        if recovered:
            names = ", ".join(p.name for p in recovered)
            def done():
                self._journal_note("Запись восстановлена",
                                   f"После неожиданного закрытия программы сведены записи: {names}")
                self.refresh_records()
                self.catch_up_transcription()
            self._ui_calls.put((done, ()))

    # ------------------------------------------------------------------
    # Вкладка «Записи»
    # ------------------------------------------------------------------
    def test_recording(self):
        if self.recorder is not None:
            messagebox.showinfo("Проверка записи", "Сейчас идёт запись. Проверку можно запустить после неё.")
            return
        try:
            backend = rec_mod.AutoBackend()
        except rec_mod.RecorderError as e:
            messagebox.showerror("Проверка записи", str(e))
            return
        try:
            self.test_btn.config(state="disabled", text="Проверяю… говорите и включите звук")
        except (tk.TclError, AttributeError):
            pass
        self.last_event_text = "Проверка записи: 5 секунд говорите в микрофон и включите любой звук на компьютере."
        self.refresh_status()

        def work():
            try:
                res = rec_mod.self_test(5.0, backend)
            except Exception as e:
                res = {"error": rec_mod.describe_error(e)}
            self._ui_calls.put((self._test_done, (res,)))
        threading.Thread(target=work, name="rec-test", daemon=True).start()

    def _test_done(self, res):
        try:
            self.test_btn.config(state="normal", text="Проверить запись")
        except (tk.TclError, AttributeError):
            pass
        if "error" in res and "mic" not in res:
            text = "Проверка не удалась: " + res["error"]
        else:
            lines = []
            for name, label in (("mic", "Микрофон (вы)"), ("system", "Звук компьютера (собеседники)")):
                info = res.get(name, {})
                lines.append(f"{label}\n  устройство: {info.get('device') or '—'}"
                             + (f" ({info['config']})" if info.get("config") else ""))
                if info.get("error"):
                    lines.append(f"  ОШИБКА: {info['error']}")
                else:
                    loud = "слышно" if info.get("peak", 0) > 0.02 else "тишина"
                    lines.append(f"  получено {info.get('seconds', 0):.1f} с звука, пик {info.get('peak', 0):.2f} — {loud}")
            text = "\n".join(lines)
        code, guide = self.diagnose(res)
        if guide:
            text += "\n\n" + support.guide_text(guide)
        self.log.info("recording self-test: %s; diagnosis: %s", res, code)
        self._journal_note("Проверка записи", text.replace("\n", " "), "user")
        messagebox.showinfo("Проверка записи", text)

    def diagnose(self, res):
        if "mic" not in res:
            res = {"mic": {"error": res.get("error", "")}, "system": {"error": res.get("error", "")}}
        return support.diagnose(res, kaspersky_loaded=bool(rec_mod.blocker_hint()),
                                privacy=support.microphone_privacy(),
                                security=support.running_security_software())

    def full_audio_check(self, then=None):
        if self.recorder is not None:
            messagebox.showinfo("Проверка звука", "Сейчас идёт запись. Проверку можно запустить после неё.")
            return
        report = self.data_dir / "meeting_hub_audio_report.txt"
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--audio-check", str(report)]
        else:
            cmd = [sys.executable.replace("pythonw.exe", "python.exe"), str(app_dir() / "audio_check.py"), str(report)]
        self.last_event_text = "Подробная проверка звука: около 10 секунд…"
        self.refresh_status()

        def work():
            try:
                subprocess.run(cmd, cwd=str(app_dir()), timeout=180,
                               capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                error = ""
            except Exception as e:
                error = str(e)
            self._ui_calls.put((then or self._full_check_done, (report, error)))
        threading.Thread(target=work, name="audio-check", daemon=True).start()

    def _full_check_done(self, report, error):
        self.last_event_text = (f"Проверка звука не запустилась: {error}" if error
                                else f"Отчёт проверки звука: {report.name} — пришлите его разработчику.")
        self.refresh_status()
        if report.exists():
            try:
                os.startfile(str(report))  # type: ignore[attr-defined]
            except (OSError, AttributeError):
                pass

    def open_records_folder(self):
        self.rec_folder.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(self.rec_folder))  # type: ignore[attr-defined]
        except (OSError, AttributeError) as e:
            messagebox.showerror("Записи", f"Не удалось открыть папку: {e}")

    # ------------------------------------------------------------------
    # Мастер настройки и поддержка
    # ------------------------------------------------------------------
    def open_first_run(self):
        if getattr(self, "wizard", None) is not None and self.wizard.winfo_exists():
            self.wizard.lift()
            return
        self.wizard = FirstRunWizard(self)

    def reload_data(self):
        """Перечитать данные обучения после переноса из старой версии."""
        self.store = TrainingStore(self.data_dir / "meeting_hub_training.json")
        self.detector.set_patterns(self.store.meeting_patterns(), self.store.ignore_patterns())
        if hasattr(self, "training_tree"):
            for row in self.training_tree.get_children():
                self.training_tree.delete(row)
            for i, ev in enumerate(self.store.legacy_events()[-250:]):
                self.training_tree.insert("", "end", iid=f"legacy-{i}", values=(
                    ev.get("time", ""), WHO["legacy"], ev.get("event", ""), ev.get("detail", "")[:200],
                    ev.get("source", ""), ev.get("feedback", "")))
            for entry in self.store.data["journal"][-500:]:
                self._insert_journal_row(entry)
            self.refresh_training_summary()
        self.refresh_records()

    def save_support_bundle(self):
        target = filedialog.asksaveasfilename(
            parent=self.root, defaultextension=".zip",
            initialfile=f"MeetingHub-support-{support.now_stamp()}.zip", filetypes=[("ZIP", "*.zip")],
            title="Сохранить отчёт для поддержки (без записей и расшифровок)")
        if not target:
            return
        self.last_event_text = "Собираю отчёт для поддержки: проверка звука, около 20 секунд…"
        self.refresh_status()

        def bundle(report, error):
            try:
                path = support.support_bundle(target, self.data_dir, APP_VERSION, report,
                                              {"audio_check_error": error} if error else None)
                self.last_event_text = f"Отчёт для поддержки сохранён: {path}"
                messagebox.showinfo("Отчёт для поддержки",
                                    f"Сохранено: {path}\n\nОтправьте этот файл разработчику. "
                                    "Записи встреч и расшифровки в него не входят.", parent=self.root)
            except OSError as e:
                messagebox.showerror("Отчёт для поддержки", f"Не удалось сохранить: {e}", parent=self.root)
            self.refresh_status()

        self.full_audio_check(then=bundle)

    # ------------------------------------------------------------------
    # Вкладка «Обучение»
    # ------------------------------------------------------------------
    def build_training_panel(self, parent):
        intro = ttk.LabelFrame(parent, text="Как работает обнаружение", padding=8)
        intro.pack(fill="x", pady=(0, 8))
        ttk.Label(intro, wraplength=1200, justify="left", text=(
            "Встреча начинается, когда открыто окно встречи (Google Meet, Телемост, Zoom, Teams, Webex или "
            "ваш сохранённый шаблон) и это приложение использует микрофон: 5 секунд на отмену. "
            "Выключенный микрофон и тишина встречу не завершают. Когда окно закрыто и микрофон свободен, "
            "программа спросит «Встреча закончилась?» и завершит режим через 30 секунд. "
            "Если браузер использует микрофон в незнакомом окне, программа спросит и может запомнить окно. "
            "Звук не записывается и не анализируется; всё хранится только на этом компьютере.")).pack(anchor="w")
        bar = ttk.Frame(intro); bar.pack(fill="x", pady=(8, 0))
        ttk.Button(bar, text="Начать встречу", command=lambda: self.user_action("manual_start")).pack(side="left")
        ttk.Button(bar, text="Завершить встречу", command=lambda: self.user_action("manual_end")).pack(side="left", padx=5)
        ttk.Button(bar, text="Встреча пропущена…", command=self.missed_meeting).pack(side="left", padx=5)
        ttk.Button(bar, text="Шаблоны встреч…", command=self.open_patterns).pack(side="left", padx=5)
        ttk.Button(bar, text="Импорт JSON", command=self.import_training).pack(side="right")
        ttk.Button(bar, text="Экспорт JSON", command=self.export_training).pack(side="right", padx=5)

        cols = [("time", "Время", 140), ("who", "Кто", 110), ("change", "Переход", 260),
                ("reason", "Причина", 470), ("where", "Приложение / окно", 260), ("label", "Оценка", 80)]
        self.training_tree = ttk.Treeview(parent, columns=[c[0] for c in cols], show="headings", height=14)
        for col, label, width in cols:
            self.training_tree.heading(col, text=label)
            self.training_tree.column(col, width=width, anchor="w")
        self.training_tree.pack(fill="both", expand=True)
        actions = ttk.Frame(parent); actions.pack(fill="x", pady=8)
        ttk.Button(actions, text="Решение верное", command=lambda: self.label_selected("correct")).pack(side="left")
        ttk.Button(actions, text="Решение ошибочное…", command=lambda: self.label_selected("wrong")).pack(side="left", padx=5)
        self.training_summary = ttk.Label(parent, text="")
        self.training_summary.pack(anchor="w", pady=(0, 4))

        for i, ev in enumerate(self.store.legacy_events()[-250:]):
            self.training_tree.insert("", "end", iid=f"legacy-{i}", values=(
                ev.get("time", ""), WHO["legacy"], ev.get("event", ""), ev.get("detail", "")[:200],
                ev.get("source", ""), ev.get("feedback", "")))
        for entry in self.store.data["journal"][-500:]:
            self._insert_journal_row(entry)
        self.refresh_training_summary()

    def _insert_journal_row(self, entry, select=False):
        if not hasattr(self, "training_tree"):
            return
        change = f"{STATE_LABELS.get(entry.get('prev'), entry.get('prev', ''))} → {STATE_LABELS.get(entry.get('new'), entry.get('new', ''))}"
        if entry.get("prev") == entry.get("new"):
            change = entry.get("event", "")
        where = entry.get("label") or entry.get("app") or ""
        if entry.get("title"):
            where += " · " + strip_browser_suffix(entry["title"])[:80]
        iid = entry.get("id")
        if self.training_tree.exists(iid):
            return
        self.training_tree.insert("", "end", iid=iid, values=(
            entry.get("time", ""), WHO.get(entry.get("initiator"), entry.get("initiator", "")), change,
            entry.get("reason", ""), where, USER_LABELS.get(entry.get("user_label", ""), "")))
        if select:
            self.training_tree.see(iid)
        self.refresh_training_summary()

    def refresh_training_summary(self):
        if not hasattr(self, "training_summary"):
            return
        self.training_summary.config(text=(
            f"Шаблонов встреч: {len(DEFAULT_PATTERNS)} встроенных + {len(self.store.meeting_patterns())} ваших · "
            f"исключений: {len(self.store.ignore_patterns())} · записей журнала: {len(self.store.data['journal'])} · "
            f"архив v4.9: {len(self.store.legacy_events())} событий"))

    def label_selected(self, label):
        sel = self.training_tree.selection()
        if not sel:
            messagebox.showinfo("Обучение", "Сначала выберите строку журнала.")
            return
        iid = sel[0]
        if iid.startswith("legacy-"):
            messagebox.showinfo("Обучение", "Записи архива v4.9 хранятся без изменений и не переоцениваются.")
            return
        entry = self.store.set_label(iid, label)
        if entry is None:
            return
        vals = list(self.training_tree.item(iid, "values")); vals[5] = USER_LABELS[label]
        self.training_tree.item(iid, values=vals)
        if label == "wrong" and entry.get("title") and entry.get("initiator") == "auto" \
                and entry.get("new") in (COUNTDOWN, IN_MEETING, ASKING):
            pattern = simpledialog.askstring(
                "Не считать встречей",
                "Чтобы это окно больше не принималось за встречу, сохраните шаблон-исключение.\n"
                "Можно сократить заголовок до узнаваемой части:",
                initialvalue=strip_browser_suffix(entry["title"]), parent=self.root)
            if pattern and pattern.strip():
                self.add_pattern(pattern, entry.get("label", ""), "ignore", example=entry["title"])

    def add_pattern(self, pattern, label, kind, example="", source="user"):
        try:
            added = self.store.add_pattern(pattern, label, kind, example=example, source=source)
        except (OSError, ValueError) as e:
            messagebox.showwarning("Шаблон", str(e))
            return False
        self.detector.set_patterns(self.store.meeting_patterns(), self.store.ignore_patterns())
        what = "встречи" if kind == "meeting" else "исключения"
        self.last_event_text = f"Шаблон {what} {'сохранён' if added else 'уже был'}: «{pattern.strip()}»"
        self.log.info("pattern %s %s: %s", kind, "added" if added else "exists", pattern)
        self.refresh_training_summary()
        return added

    def missed_meeting(self):
        self.store.log({"prev": self.detector.state, "new": self.detector.state, "event": "Встреча пропущена",
                        "reason": "Пользователь сообщил, что встреча шла, а обнаружение не сработало",
                        "initiator": "user"})
        self._insert_journal_row(self.store.data["journal"][-1], select=True)
        windows = self.last_obs.windows if self.last_obs else []
        titles = []
        for title, proc in windows:
            if proc in BROWSERS or proc in MEETING_APPS:
                clean_title = strip_browser_suffix(title)
                if clean_title and clean_title not in titles:
                    titles.append(clean_title)
        win = tk.Toplevel(self.root); win.title("Встреча пропущена"); win.transient(self.root)
        ttk.Label(win, padding=10, wraplength=520, text=(
            "Выберите окно, в котором шла встреча, и поправьте шаблон: оставьте узнаваемую часть "
            "заголовка без кода комнаты. В следующий раз программа включится сама.")).pack(anchor="w")
        lst = tk.Listbox(win, height=10, width=80)
        for t in titles:
            lst.insert("end", t)
        lst.pack(fill="both", expand=True, padx=10)
        pattern = tk.StringVar()
        ttk.Entry(win, textvariable=pattern, width=80).pack(fill="x", padx=10, pady=6)
        lst.bind("<<ListboxSelect>>", lambda _e: pattern.set(suggest_pattern(lst.get(lst.curselection()[0]))) if lst.curselection() else None)

        def save():
            if pattern.get().strip() and self.add_pattern(pattern.get(), "", "meeting",
                                                          example=lst.get(lst.curselection()[0]) if lst.curselection() else ""):
                win.destroy()
                if not self.detector.in_meeting and messagebox.askyesno("Встреча", "Включить режим встречи сейчас?"):
                    self.user_action("manual_start")
            elif not pattern.get().strip():
                win.destroy()
        bar = ttk.Frame(win, padding=10); bar.pack(fill="x")
        ttk.Button(bar, text="Сохранить шаблон", command=save).pack(side="left")
        ttk.Button(bar, text="Закрыть", command=win.destroy).pack(side="left", padx=6)

    def open_patterns(self):
        win = tk.Toplevel(self.root); win.title("Шаблоны встреч"); win.transient(self.root)
        tree = ttk.Treeview(win, columns=("pattern", "label", "kind", "source"), show="headings", height=16)
        for col, label, width in [("pattern", "Шаблон заголовка", 280), ("label", "Сервис", 160),
                                  ("kind", "Тип", 110), ("source", "Источник", 110)]:
            tree.heading(col, text=label); tree.column(col, width=width, anchor="w")
        tree.pack(fill="both", expand=True, padx=10, pady=10)

        def reload():
            tree.delete(*tree.get_children())
            for p in DEFAULT_PATTERNS:
                tree.insert("", "end", values=(p["pattern"], p["label"], "встреча", "встроенный"))
            for p in self.store.meeting_patterns():
                tree.insert("", "end", values=(p["pattern"], p.get("label", ""), "встреча", "ваш"))
            for p in self.store.ignore_patterns():
                tree.insert("", "end", values=(p["pattern"], p.get("label", ""), "исключение", "ваш"))
            for p in DEFAULT_IGNORE_PATTERNS:
                text = (p["pattern"] + " (точно)") if isinstance(p, dict) else p
                tree.insert("", "end", values=(text, "мессенджеры и веб-ИИ", "исключение", "встроенный"))

        def add(kind):
            value = simpledialog.askstring("Шаблон", "Часть заголовка окна (минимум 3 символа):", parent=win)
            if value and value.strip():
                self.add_pattern(value, "", kind)
                reload()

        def remove():
            sel = tree.selection()
            if not sel:
                return
            pattern, _label, kind, source = tree.item(sel[0], "values")
            if source == "встроенный":
                messagebox.showinfo("Шаблоны", "Встроенный шаблон нельзя удалить. Добавьте исключение, "
                                    "если он срабатывает на ненужное окно.", parent=win)
                return
            self.store.remove_pattern(pattern, "meeting" if kind == "встреча" else "ignore")
            self.detector.set_patterns(self.store.meeting_patterns(), self.store.ignore_patterns())
            self.refresh_training_summary()
            reload()

        bar = ttk.Frame(win, padding=(10, 0, 10, 10)); bar.pack(fill="x")
        ttk.Button(bar, text="Добавить шаблон встречи", command=lambda: add("meeting")).pack(side="left")
        ttk.Button(bar, text="Добавить исключение", command=lambda: add("ignore")).pack(side="left", padx=5)
        ttk.Button(bar, text="Удалить", command=remove).pack(side="left", padx=5)
        ttk.Button(bar, text="Закрыть", command=win.destroy).pack(side="right")
        reload()

    def export_training(self):
        p = filedialog.asksaveasfilename(defaultextension=".json", initialfile="MeetingHub_training.json",
                                         filetypes=[("JSON", "*.json")])
        if p:
            self.store.export(p)
            messagebox.showinfo("Обучение", "Данные обучения экспортированы.")

    def import_training(self):
        p = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if not p:
            return
        try:
            added = self.store.import_file(p)
        except (OSError, ValueError) as e:
            messagebox.showerror("Импорт", f"Не удалось импортировать файл: {e}")
            return
        self.detector.set_patterns(self.store.meeting_patterns(), self.store.ignore_patterns())
        for entry in self.store.data["journal"][-500:]:
            self._insert_journal_row(entry)
        self.refresh_training_summary()
        messagebox.showinfo("Импорт", f"Добавлено записей: {added}. Перед импортом сделана резервная копия.")

    # ------------------------------------------------------------------
    # Анализ расшифровки (без изменений по сути, но блокировка — от детектора)
    # ------------------------------------------------------------------
    def on_close(self):
        """Крестик окна: в фоне продолжаем замечать и записывать встречи (значок в трее)."""
        if self.tray is not None and self.settings.get("close_to_tray", True):
            self.root.withdraw()
            if not self.settings.get("tray_hint_shown"):
                self.settings["tray_hint_shown"] = True
                self.save_settings()
                self._tray_notify("Meeting Hub работает в фоне и продолжает замечать встречи. "
                                  "Открыть или выйти — через значок у часов.")
            return
        self.quit_app()

    def show_window(self):
        if time.time() - getattr(self, "_last_update_check", 0) > 20 * 60:      # открыли окно — свежая проверка
            self.check_updates(manual=False)
        try:
            self.root.deiconify()
            self.root.state("normal")
            self.root.lift()
            # Windows не отдаёт фокус окну, которое просит его из фона, — на миг делаем окно «поверх всех».
            self.root.attributes("-topmost", True)
            self.root.after(250, lambda: self.root.attributes("-topmost", False))
            self.root.focus_force()
        except tk.TclError:
            pass

    def _tray_settings(self):
        self.show_window()
        self.open_settings_dialog()

    def _tray_dictation(self):
        hotkey = self.settings.get("dictation_hotkey") or dictation.DEFAULT_HOTKEY
        return (getattr(self, "dictation_cap", None) is not None, bool(self._last_dictation),
                hotkey if getattr(self, "hotkey", None) else "")

    def _show_tray_menu(self, x, y):
        if self._closing or self.tray is None:
            return
        if self._tray_panel is not None:
            self._tray_panel.close()
            return
        try:
            from ui_tray import TrayPanel
            self._tray_panel = TrayPanel(self)
            self._tray_panel.show((x, y))
        except Exception:
            self.log.exception("Не удалось открыть панель у часов")
            self.tray.on_menu = None
            if self._tray_panel is not None:
                self._tray_panel.close(restore=False)
            self.show_window()

    def start_tray(self):
        if not tray_mod.available():
            return
        put = self._ui_calls.put
        try:
            self.tray = tray_mod.Tray(on_open=lambda: put((self.show_window, ())),
                                      on_menu=lambda x, y: put((self._show_tray_menu, (x, y))),
                                      on_settings=lambda: put((self._tray_settings, ())),
                                      on_record=lambda: put((self.toggle_recording_button, ())),
                                      on_quit=lambda: put((self.quit_app, ())),
                                      on_mute=lambda muted: put((self.toggle_mic_mute, (False, muted))),
                                      auto_mic=lambda: bool(self.recorder and self.recorder.auto_unmute_mic
                                                            and not self.recorder.mic_hold),
                                      on_hold_mic=lambda: put((self.toggle_mic_mute, (True,))),
                                      meeting_mic=self.meeting_mic_option,
                                      on_meeting_mic=lambda target: put((self.pause_until_meeting_mic, (target,))),
                                      on_restore=lambda: put((self.restore_all_sounds, ())),
                                      in_meeting=lambda: self.detector.in_meeting,
                                      is_muted=lambda: bool(self.recorder and self.recorder.mic_muted),
                                      on_mute_system=lambda: put((self.toggle_system_mute, ())),
                                      is_system_muted=lambda: bool(self.recorder and self.recorder.system_muted),
                                      on_confidential=lambda: put((self.toggle_recording_confidential, ())),
                                      is_confidential=lambda: bool(self.recorder and self.recorder.confidential),
                                      on_dictate=lambda: put((self.toggle_dictation, ())),
                                      dictation_state=self._tray_dictation,
                                      on_copy_dictation=lambda: put((self.copy_dictation, ())),
                                      on_sounds=(lambda: put((self.toggle_win_sounds, ())))
                                      if winsounds.supported() else None,
                                      sounds_muted=lambda: self.sounds_are_muted(),
                                      is_recording=lambda: self.recorder is not None,
                                      elapsed=lambda: self.recorder.elapsed() if self.recorder else 0.0).start()
        except Exception:
            self.log.exception("Значок в трее не запущен")
            self.tray = None

    def quit_app(self):
        self._closing = True
        self._sync_mic_reminder()
        if self._tray_panel is not None:
            self._tray_panel.close(restore=False)
        self._cancel_search()
        if self._ui_job is not None:
            self.root.after_cancel(self._ui_job)
        if getattr(self, "dictation_cap", None) is not None:
            self.dictation_cap.request_stop()
            self.dictation_cap = None
        if self.recorder is not None:
            self.recorder.request_stop()
        if getattr(self, "hotkey", None) is not None:
            self.hotkey.stop()
        self._return_sounds("Программа закрыта")
        self._restore_dnd("Программа закрыта")
        for muter in self._stopping_muters:
            muter.stop()
        if getattr(self, "player", None) is not None:
            self.player.close()
        if self.tray is not None:
            self.tray.stop()
            self.tray = None
        try:
            if self._tick_job is not None:
                self.root.after_cancel(self._tick_job)
            self.analysis_cancel.set()
            if getattr(self, "tq", None) is not None:
                self.tq.close()
            if self.prompt is not None:
                self.prompt.destroy()
            if self.recorder is not None or self._saving_threads:
                try:
                    self.status.set("Сохраняю запись, подождите…", *self.pal["pill"]["busy"])
                    self.root.update()
                except tk.TclError:
                    pass
            if self.recorder is not None:
                rec, self.recorder = self.recorder, None
                try:
                    result = rec.stop()
                    self.log.info("recording saved on close: %s", result)
                    self.store.log({"prev": self.detector.state, "new": self.detector.state,
                                    "event": "Запись сохранена", "initiator": "user",
                                    "reason": "Программа закрыта во время записи",
                                    "file": result["path"].name if result else ""})
                except Exception:
                    self.log.exception("Ошибка сохранения записи при закрытии")
            for th in list(self._saving_threads):
                th.join(timeout=120)
        finally:
            self.root.destroy()

    def resume_after_meeting(self):
        if not self.root.winfo_exists():
            return
        self._next_summary()
        self.refresh_status()

    def request_summary(self, wav, rerun=False, automatic=False):
        """Поставить подготовку итогов встречи в очередь (по одной, не во время встречи)."""
        wav = Path(wav)
        if not tr_mod.has_transcript(wav):
            if not automatic:
                messagebox.showinfo("Итоги", "Сначала встречу нужно расшифровать.", parent=self.root)
            return
        if self.summary_path(wav).exists() and not rerun:
            self.refresh_records()
            return
        if self._queue_summaries([wav], automatic):
            self._next_summary()

    def _queue_summaries(self, paths, automatic):
        queued = {w for w, _ in self.summary_jobs}
        queued.add(self.analysis_source)
        new = [w for w in paths if w not in queued]
        self.summary_jobs.extend((w, automatic) for w in new)
        return bool(new)

    def _next_summary(self, *, items=None):
        if not self.summary_jobs:
            return
        if not self.analysis_running and not (self.auto_pause.get() and self.detector.blocks_analysis):
            self._start_next_summary()
        self.refresh_records(items=items)
        self.refresh_status()

    def _start_next_summary(self):
        wav, automatic = self.summary_jobs.pop(0)
        try:
            text = tr_mod.output_paths(wav)[0].read_text(encoding="utf-8-sig", errors="replace")
        except OSError as e:
            self._journal_note("Ошибка итогов", f"{wav.name}: {e}", "auto")
            self.root.after(100, self._next_summary)
            return
        meta = privacy.read_meta(wav)
        context = ", ".join(str(x) for x in (meta.get("title"), meta.get("description")) if x)
        if context:
            text = f"Тема встречи: {context}\n\n" + text
        self.analysis_source = wav
        self.start_analysis(text, self.settings.get("ollama_model") or DEFAULT_MODEL, automatic=automatic)

    def check_ollama(self, model=None):
        model = (model or self.settings.get("ollama_model") or DEFAULT_MODEL).strip()

        def worker():
            st = ai_setup.status(model)
            if st == "ok":
                self._ui_calls.put((lambda: messagebox.showinfo(
                    "Ollama", f"Ollama работает, модель «{model}» установлена."), ()))
                return
            why = {"no_model": f"Ollama работает, но модели «{model}» нет.",
                   "not_running": "Ollama установлена, но не запущена.",
                   "not_installed": "Ollama на этом компьютере не установлена."}[st]

            def ask():
                self._ai_offered = False
                self.offer_ai_setup(why)
            self._ui_calls.put((ask, ()))
        threading.Thread(target=worker, daemon=True).start()

    def start_analysis(self, transcript, model, automatic=False):
        if self.analysis_running:
            return
        self.analysis_cancel.clear()
        self.analysis_running = True
        src = self.analysis_source

        def worker():
            try:
                router = self.llm_router(model)
                closed = bool(src) and self.is_confidential(src)
                stem = Path(src).stem if src else None
                result = analyze_transcript(transcript, lambda system, user: router.chat_json(
                    system, user, self.analysis_cancel, meeting=stem,
                    local_only=closed or bool(src and self.is_confidential(src))), self.analysis_cancel)
                if self.analysis_cancel.is_set():
                    raise InterruptedError("Обнаружена встреча.")
                self._ui_calls.put((self.show_result, (result,)))
            except InterruptedError:
                self._ui_calls.put((self.queue_analysis_after_meeting, (src, automatic)))
            except Exception as e:
                self._ui_calls.put((self.analysis_failed, (str(e), automatic)))
            finally:
                def finish():
                    self.analysis_running = False
                    self.refresh_records()
                    self.refresh_status()
                    self.root.after(300, self._next_summary)
                self._ui_calls.put((finish, ()))
        threading.Thread(target=worker, name="summary", daemon=True).start()

    def analysis_failed(self, err, automatic):
        src, self.analysis_source = self.analysis_source, None
        if "Connection refused" in err or "urlopen error" in err or "10061" in err:
            err = ("ИИ для итогов не установлен или не запущен. Откройте ⚙ → «Расшифровка и итоги» → "
                   "«Установить ИИ…» — программа всё сделает сама.")
            if not automatic:
                self.root.after(500, lambda: self.offer_ai_setup("Итоги не подготовлены."))
        self.last_event_text = "Итоги не получены: " + err[:200]
        self._journal_note("Ошибка итогов", err[:300], "auto")
        if src is not None:
            self.make_protocol(src, notify="Итоги не получены, но расшифровка готова" if automatic else "")
        if not automatic:
            messagebox.showerror("Итоги", "Не удалось подготовить итоги.\n\n" + err, parent=self.root)
        self.refresh_status()

    def queue_analysis_after_meeting(self, wav, automatic):
        self.analysis_source = None
        self.analysis_cancel.clear()
        if wav is not None:
            self.summary_jobs.insert(0, (Path(wav), automatic))
        self.last_event_text = "Итоги подготовятся после окончания встречи."
        self.refresh_status()

    def show_result(self, result):
        src, self.analysis_source = self.analysis_source, None
        if src is None:
            return
        try:
            self.summary_path(src).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as e:
            self.log.warning("summary not saved: %s", e)
            return
        try:
            importer.auto_name(src, result)
        except Exception:
            self.log.exception("Название встречи не записано")
        self.make_protocol(src, notify="Итоги встречи готовы")
        self.last_event_text = ""
        self.refresh_records()
        self.refresh_status()

def cli_record(seconds):
    """MeetingHub.exe --record-test N: записать N секунд без окна (для проверки сборки)."""
    rec = rec_mod.AudioRecorder(data_dir() / "recordings")
    rec.start({"meeting": "проверка сборки", "app_version": APP_VERSION})
    time.sleep(seconds)
    result = rec.stop()
    import wave
    import numpy as np
    with wave.open(str(result["path"]), "rb") as w:
        frames = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").reshape(-1, 2)
    summary = {"file": result["path"].name, "duration": round(result["duration"], 2), "errors": result["errors"],
               "mic_peak": int(np.abs(frames[:, 0]).max()) if len(frames) else 0,
               "system_peak": int(np.abs(frames[:, 1]).max()) if len(frames) else 0}
    (data_dir() / "record_test.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def cli_transcribe(path, size, language):
    """MeetingHub.exe --transcribe FILE [модель] [язык]: расшифровать запись без окна."""
    eng = tr_mod.LocalWhisper(data_dir() / "models", size=size)
    txt = tr_mod.transcribe_file(path, eng, language)
    report_mod.write_protocol(path)
    report_mod.write_docx(path)
    if sys.stdout is not None:
        print(txt.read_text(encoding="utf-8"))
    return txt


def cli_import(path, size, language):
    """MeetingHub.exe --import FILE [модель] [язык]: добавить аудио/видео как запись и расшифровать (для проверки)."""
    import importer
    wav = importer.import_file(path, data_dir() / "recordings", description="проверка импорта")
    eng = tr_mod.LocalWhisper(data_dir() / "models", size=size)
    txt = tr_mod.transcribe_file(wav, eng, language)
    report_mod.write_protocol(wav)
    (data_dir() / "import_test.json").write_text(
        json.dumps({"wav": wav.name, "text": txt.read_text(encoding="utf-8")}, ensure_ascii=False), encoding="utf-8")


def cli_voices_test():
    """MeetingHub.exe --voices-test: модуль голосов в установленной программе — модель, отпечаток тона."""
    import numpy as np
    import voices
    out = {"ok": False}
    try:
        ok, why = voices.available()
        if not ok:
            raise RuntimeError(why)
        voices.download_model(data_dir())
        emb = voices.Embedder(voices.model_path(data_dir()))
        t = np.arange(16000 * 2) / 16000
        v = emb.embed((np.sin(2 * np.pi * 220 * t) * 0.3).astype(np.float32))
        out = {"ok": v is not None and len(v) > 50, "dim": 0 if v is None else int(len(v))}
    except Exception as e:
        out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    (data_dir() / "voices_test.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def cli_play_test(seconds=1.5):
    """MeetingHub.exe --play-test: проиграть тон внутри программы и записать, каким способом вышел звук."""
    import wave
    import numpy as np
    import player as player_mod
    path = data_dir() / "play_test.wav"
    t = np.arange(int(16000 * 3)) / 16000
    tone = (np.sin(2 * np.pi * 440 * t) * 8000).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(np.stack([tone, tone], axis=1).tobytes())
    p = player_mod.Player()
    result = {"ok": False}
    try:
        p.load(path)
        p.play()
        time.sleep(seconds)
        result = {"ok": True, "backend": getattr(p.backend, "name", "?"), "position": round(p.position, 2),
                  "config": getattr(p.backend, "config", None), "errors": p.errors}
    except Exception as e:
        result = {"ok": False, "error": str(e), "errors": p.errors}
    finally:
        p.close()
    (data_dir() / "play_test.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return result


def main():
    args = sys.argv[1:]
    if args[:1] == ["--code-info"]:                      # для проверки обновления кода на сборке
        info = {"version": APP_VERSION, "file": os.path.abspath(__file__),
                "base_runtime": os.environ.get("MEETINGHUB_BASE_RUNTIME", ""),
                "base_version": os.environ.get("MEETINGHUB_BASE_VERSION", "")}
        (data_dir() / "code_info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        return
    if args[:1] == ["--voices-test"]:
        cli_voices_test()
        return
    if args[:1] == ["--play-test"]:
        cli_play_test()
        return
    if args[:1] == ["--import"] and len(args) > 1:
        cli_import(args[1], args[2] if len(args) > 2 else tr_mod.DEFAULT_MODEL, args[3] if len(args) > 3 else "ru")
        return
    if args[:1] == ["--transcribe"] and len(args) > 1:
        cli_transcribe(args[1], args[2] if len(args) > 2 else tr_mod.DEFAULT_MODEL,
                       args[3] if len(args) > 3 else "ru")
        return
    if args[:1] == ["--audio-check"]:
        import audio_check
        report = Path(args[1]) if len(args) > 1 and not args[1].startswith("--") else \
            data_dir() / "meeting_hub_audio_report.txt"
        audio_check.run(report)
        if "--open" in args:
            try:
                os.startfile(str(report))  # type: ignore[attr-defined]
            except (OSError, AttributeError):
                pass
        return
    if args[:1] == ["--record-test"]:
        cli_record(float(args[1]) if len(args) > 1 else 3.0)
        return
    dpi_ok = theme.enable_dpi_awareness()           # до создания окна: чёткий текст при масштабе 125%, 150%…
    root = tk.Tk()
    app = App(root)
    scale, aware = theme.dpi_state()
    app.log.info("Масштаб экрана %s%%, режим чёткости: %s (вызов %s), tk scaling %.3f", scale, aware, dpi_ok,
                 float(root.tk.call("tk", "scaling")))
    if scale != 100 and not aware:
        app._journal_note("Масштаб экрана", f"{scale}%: Windows растягивает окно программы — текст может быть "
                          "нечётким. Сообщите разработчику.", "auto")
    if "--minimized" in args and app.settings.get("first_run_done"):
        if app.tray is not None:
            root.withdraw()
        else:
            root.iconify()
    root.mainloop()


if __name__ == "__main__":
    main()
