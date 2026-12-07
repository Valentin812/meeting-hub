Warning: truncated output (original token count: 24152)
Total output lines: 1618

# -*- coding: utf-8 -*-
"""Главное окно Meeting Hub v7: список встреч слева, выбранная встреча справа, одна главная кнопка.

Всё техническое — в окне «Настройки». Логика (обнаружение, запись, расшифровка, итоги) живёт в app.py,
здесь только то, что видит пользователь.
"""
import csv
import json
import os
import re
import threading
import tkinter as tk
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import ttk, filedialog, messagebox

import appmute
import daily
import dictation
import gigachat
import recorder as rec_mod
import importer
import privacy
import report as report_mod
import theme
import transcriber as tr_mod
import widgets
from ui_voices import VoicesUI
from ui_chat import ChatUI
from ui_ai import AiSetupUI
import player as player_mod
from meeting_detector import ASKING, COUNTDOWN, ENDING, IN_MEETING

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
          "ноября", "декабря"]
SEARCH_HINT = "Поиск: название, слова из разговора…"


STAMP_RE = re.compile(r"(20\d\d)[-_.]?(\d\d)[-_.]?(\d\d)(?:[ _T.-]?(\d\d)[-_:.]?(\d\d))?")


def parse_stamp(stem):
    """(дата, «чч:мм» или "") из имени записи: 20261026_152923, 2026-10-08_06-16 и похожих."""
    m = STAMP_RE.search(stem or "")
    if not m:
        return None, ""
    try:
        d = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date()
    except ValueError:
        return None, ""
    hm = ""
    if m.group(4) and int(m.group(4)) < 24 and int(m.group(5)) < 60:
        hm = f"{m.group(4)}:{m.group(5)}"
    return d, hm


def day_label(stem, today=None):
    d, _hm = parse_stamp(stem)
    if d is None:
        return "Без даты"
    today = today or datetime.now().date()
    if d == today:
        return "Сегодня"
    if d == today - timedelta(days=1):
        return "Вчера"
    return f"{d.day} {MONTHS[d.month - 1]}" + ("" if d.year == today.year else f" {d.year}")


def clock(stem):
    return parse_stamp(stem)[1]


def dur_text(sec):
    sec = int(sec or 0)
    if sec >= 3600:
        return f"{sec // 3600} ч {sec % 3600 // 60} мин"
    if sec >= 60:
        return f"{sec // 60} мин"
    return f"{sec} с"


def meeting_title(item):
    title = (item.get("title") or item.get("window") or item.get("meeting") or "").strip()
    return title or "Запись без названия"


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class MainWindow(VoicesUI, ChatUI, AiSetupUI):
    """Примесь к App: главное окно, карточка встречи и настройки."""

    # ------------------------------------------------------------------
    # Построение
    # ------------------------------------------------------------------
    def build_main_ui(self):
        root, pal = self.root, self.pal
        k = theme.ui_scale(root)
        root.minsize(min(int(900 * k), root.winfo_screenwidth() - 40), min(int(560 * k), root.winfo_screenheight() - 80))
        w = min(int(1180 * k), root.winfo_screenwidth() - 60)
        h = min(int(760 * k), root.winfo_screenheight() - 90)
        root.geometry(f"{w}x{h}+{max(0, (root.winfo_screenwidth() - w) // 2)}+20")

        self._icons = {"logo": widgets.app_icon(30), "window": widgets.app_icon(64)}
        if self._icons["window"] is not None:
            try:
                root.iconphoto(True, self._icons["window"])
            except tk.TclError:
                pass
        header = ttk.Frame(root, padding=(18, 14, 18, 4))
        header.pack(fill="x")
        if self._icons["logo"] is not None:
            ttk.Label(header, image=self._icons["logo"]).pack(side="left", padx=(0, 10))
        ttk.Label(header, text="Meeting Hub", style="Title.TLabel").pack(side="left")
        self.status = widgets.Pill(header, pal)
        self.status.pack(side="left", padx=(16, 0))
        self.work = widgets.Pill(header, pal, size=9)          # фоновая обработка — отдельно от встречи
        self.work.bind("<Button-1>", lambda _e: self.select_working())
        self.work.configure(cursor="hand2")
        ttk.Button(header, text="⚙", width=3, command=self.open_settings_dialog).pack(side="right")
        self.rec_btn = ttk.Button(header, text="●  Записать", style="Accent.TButton",
                                  command=self.toggle_recording_button)
        self.rec_btn.pack(side="right", padx=(0, 8))
        self.mute_btn = ttk.Button(header, text="", command=self.toggle_mic_mute)
        self.sysmute_btn = ttk.Button(header, text="", command=self.toggle_system_mute)
        self.confrec_btn = ttk.Button(header, text="", command=self.toggle_recording_confidential)
        self.update_btn = ttk.Button(header, text="", command=lambda: self.install_found_update())
        self._header = header
        self.substatus = ttk.Label(root, text="", style="Small.TLabel", padding=(18, 0, 18, 10))
        self.substatus.pack(fill="x")
        ttk.Separator(root).pack(fill="x")

        body = ttk.PanedWindow(root, orient="horizontal")
        body.pack(fill="both", expand=True)

        # Слева — встречи
        left = ttk.Frame(body, padding=(12, 12, 6, 12), width=400, style="Side.TFrame")
        body.add(left, weight=0)
        top = ttk.Frame(left, style="Side.TFrame")
        top.pack(fill="x", pady=(0, 8))
        self.add_btn = ttk.Button(top, text="＋ Файл", command=self.add_files)
        self.add_btn.pack(side="right", padx=(6, 0))
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(top, textvariable=self.search_var, style="Side.TEntry")
        self.search_entry.pack(side="left", fill="x", expand=True)
        self._search_placeholder(True)
        self.search_entry.bind("<FocusIn>", lambda _e: self._search_placeholder(False))
        self.search_entry.bind("<FocusOut>", lambda _e: self._search_placeholder(True))
        self._search_job = None
        self.search_var.trace_add("write", self._on_search)
        self.records_tree = widgets.MeetingList(left, pal, on_select=self.on_meeting_selected,
                                                on_open=lambda _i: self.open_protocol())
        self.records_tree.pack(fill="both", expand=True)
        self.list_hint = ttk.Label(left, text="", style="Side.Small.TLabel", wraplength=330, justify="left")
        self.list_hint.pack(fill="x", pady=(6, 0))
        ttk.Button(left, text="💬 Чат по всем встречам", command=self.open_all_chat).pack(fill="x", pady=(6, 0))

        # Справа — встреча
        right = ttk.Frame(body, padding=(16, 12, 18, 12))
        body.add(right, weight=1)
        self.detail = ttk.Frame(right)
        head = ttk.Frame(self.detail)
        head.pack(fill="x")
        self.d_title = ttk.Label(head, text="", style="H2.TLabel", justify="left")
        self.d_title.pack(anchor="w", fill="x")
        self.d_meta = ttk.Label(head, text="", style="Muted.TLabel", justify="left")
        self.d_meta.pack(anchor="w", fill="x", pady=(2, 0))
        self.d_desc = ttk.Label(head, text="", justify="left")
        self.d_desc.pack(anchor="w", fill="x", pady=(4, 0))
        btns = ttk.Frame(head)
        btns.pack(anchor="w", pady=(10, 0))
        self.proto_btn = ttk.Button(btns, text="Протокол (Word)", command=self.open_protocol)
        self.proto_btn.pack(side="left")
        self.edit_btn = ttk.Button(btns, text="✎ Название", command=lambda: self.edit_details(self.selected))
        self.edit_btn.pack(side="left", padx=(6, 0))
        self.conf_btn = ttk.Button(btns, text="🔒 Конфиденциально",
                                   command=lambda: self.toggle_confidential(self.selected))
        self.conf_btn.pack(side="left", padx=(6, 0))
        self.more_btn = ttk.Menubutton(btns, text="Ещё", width=6)
        self.more_btn.pack(side="left", padx=(6, 0))
        self.more_menu = tk.Menu(self.more_btn, tearoff=False)
        self.more_btn["menu"] = self.more_menu
        widgets.flowify(btns)                    # узкое окно — кнопки переносятся, а не уходят за край

        # Проигрыватель
        self.pbar = ttk.Frame(head)
        self.pbar.pack(fill="x", pady=(10, 0))
        self.play_btn = ttk.Button(self.pbar, text="▶", width=3, style="Accent.TButton",
                                   command=self.play_selected_record)
        self.play_btn.pack(side="left")
        self.p_time = ttk.Label(self.pbar, text="0:00 / 0:00", style="Muted.TLabel", width=15, anchor="e")
        self.p_time.pack(side="right")
        self.p_scale = ttk.Scale(self.pbar, from_=0, to=1, orient="horizontal")
        self.p_scale.pack(side="left", fill="x", expand=True, padx=10)
        self.p_scale.bind("<ButtonPress-1>", lambda _e: setattr(self, "_p_drag", True))
        self.p_scale.bind("<ButtonRelease-1>", self._player_seek_release)
        self.p_scale.configure(command=self._player_scale_moved)
        self.p_note = ttk.Label(self.pbar, text="", style="Small.TLabel")
        self.player = None
        self._p_drag = False
        self._p_job = None
        self._segments = []

        def rewrap(event):
            for lbl in (self.d_title, self.d_meta, self.d_desc):
                lbl.configure(wraplength=max(200, event.width - 8))
        head.bind("<Configure>", rewrap)

        self.action_bar = tk.Frame(self.detail, bg=pal["select"], padx=14, pady=10)
        self.action_text = tk.Label(self.action_bar, text="", bg=pal["select"], fg=pal["select_fg"],
                                    font=(theme.FONT, 10), anchor="w", justify="left")
        self.action_text.pack(side="left", fill="x", expand=True)
        self.action_btn = ttk.Button(self.action_bar, text="", style="Accent.TButton")
        self.action_btn.pack(side="right")

        self.detail_nb = ttk.Notebook(self.detail)
        self.detail_nb.pack(fill="both", expand=True, pady=(12, 0))
        self.sum_text = self._text_tab(self.detail_nb, "Итоги")
        tasks = ttk.Frame(self.detail_nb, padding=(0, 8, 0, 0))
        self.detail_nb.add(tasks, text="Задачи")
        self.task_tree = ttk.Treeview(tasks, columns=("task", "owner", "deadline"), show="headings",
                                      style="Tasks.Treeview")
        for col, label, width in (("task", "Задача", 460), ("owner", "Кто", 150), ("deadline", "Срок", 110)):
            self.task_tree.heading(col, text=label)
            self.task_tree.column(col, width=width, anchor="w", stretch=col == "task")
        self.task_tree.pack(fill="both", expand=True)
        self.tasks_tab = tasks
        self.tr_text = self._text_tab(self.detail_nb, "Расшифровка")
        fix_bar = ttk.Frame(self.tr_text.master)
        fix_bar.pack(side="bottom", fill="x", before=self.tr_text, pady=(0, 6))
        ttk.Label(fix_bar, text="Неверно определён голос? Щёлкните по реплике (или выделите несколько) →", style="Small.TLabel").pack(
            side="left")
        ttk.Button(fix_bar, text="Исправить голос у выделенного…", command=self.fix_selected_voice).pack(
            side="left", padx=(8, 0))
        widgets.flowify(fix_bar)
        self.tr_text.bind("<Button-3>", self._transcript_menu)
        self.build_voices_tab(self.detail_nb)
        self.build_chat_tab(self.detail_nb)

        self.empty = ttk.Frame(right, padding=(10, 60))
        big = widgets.app_icon(72)
        if big is not None:
            self._icons["big"] = big
            ttk.Label(self.empty, image=big).pack(anchor="w", pady=(0, 16))
        ttk.Label(self.empty, text="Здесь появятся ваши встречи", style="H2.TLabel").pack(anchor="w")
        ttk.Label(self.empty, style="Muted.TLabel", wraplength=560, justify="left", text=(
            "Meeting Hub сам замечает онлайн-встречу в Chrome, Zoom, Teams, Телемосте и других, записывает её, "
            "расшифровывает на этом компьютере и готовит итоги: резюме, решения, задачи и протокол.\n\n"
            "Ничего нажимать не нужно. Если встреча не началась сама — кнопка «Записать» вверху.")
                  ).pack(anchor="w", pady=(8, 0))
        self.selected = None
        self.refresh_records()

    def _text_tab(self, nb, title):
        frame = ttk.Frame(nb, padding=(0, 8, 0, 0))
        nb.add(frame, text=title)
        text = tk.Text(frame)
        theme.text_style(text, self.pal)
        sb = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=sb.set, state="disabled")
        text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return text

    # ------------------------------------------------------------------
    # Поиск
    # ------------------------------------------------------------------
    def _search_placeholder(self, show):
        if show and not self.search_var.get():
            self._placeholder = True
            self._entry_style("Placeholder.TEntry")
            self.search_var.set(SEARCH_HINT)
        elif not show and getattr(self, "_placeholder", False):
            self._placeholder = False
            self.search_var.set("")
            self._entry_style("TEntry")

    def _entry_style(self, style):
        try:
            if style != "TEntry":
                st = ttk.Style(self.root)
                st.configure(style, foreground=self.pal["faint"])
                st.map(style, foreground=[("!disabled", self.pal["faint"])])
            self.search_entry.configure(style=style)
        except tk.TclError:
            pass

    def show_update_button(self, version):
        self.update_btn.config(text=f"⬆  Обновить до {version}")
        self.update_btn.pack(side="right", padx=(0, 8), before=self.rec_btn)

    def hide_update_button(self):
        self.update_btn.pack_forget()

    def search_query(self):
        return "" if getattr(self, "_placeholder", False) else self.search_var.get().strip()

    def _on_search(self, *_):
        if getattr(self, "_placeholder", False):
            return
        if self._search_job is not None:
            self.root.after_cancel(self._search_job)
        self._search_job = self.root.after(300, self.refresh_records)

    # ------------------------------------------------------------------
    # Список встреч
    # ------------------------------------------------------------------
    SHORT = {"done": "итоги", "text": "текст", "audio": "аудио", "error": "ошибка"}

    @staticmethod
    def busy_chip(state):
        if state.endswith("%"):
            return state.split()[-1]
        return {"готовлю итоги": "итоги…", "итоги в очереди": "очередь", "в очереди": "очередь",
                "ждёт конца встречи": "пауза"}.get(state, "модель" if state.startswith("модель") else "в работе")

    def meeting_state(self, item):
        """(текст состояния, ключ состояния)."""
        wav = item["path"]
        st = getattr(self, "tq", None) and self.tq.status.get(str(wav))
        s = st["state"] if st else ""
        if s == "running":
            return f"расшифровка {int(st['progress'] * 100)}%", "busy"
        if s == "downloading":
            return f"модель {int(st.get('downloaded_mb') or 0)} МБ", "busy"
        if s in ("queued", "loading"):
            return "в очереди", "busy"
        if s == "paused":
            return "ждёт конца встречи", "busy"
        if self.analysis_source is not None and str(self.analysis_source) == str(wav):
            return "готовлю итоги", "busy"
        if any(str(w) == str(wav) for w, _a in self.summary_jobs):
            return "итоги в очереди", "busy"
        if s == "error":
            return "ошибка", "error"
        if self.summary_path(wav).exists():
            return "итоги готовы", "done"
        if tr_mod.has_transcript(wav):
            return "есть расшифровка", "text"
        return "только запись", "audio"

    def refresh_records(self):
        if not hasattr(self, "records_tree"):
            return
        self._search_job = None
        query = self.search_query()
        hits = daily.search_hits(self.rec_folder, query) if query else None
        items = [i for i in rec_mod.list_recordings(self.rec_folder)
                 if hits is None or i["path"].stem in hits]
        rows = []
        words = self.privacy_words()
        for it in items:
            stem = it["path"].stem
            state, key = self.meeting_state(it)
            chip = self.SHORT.get(key) or self.busy_chip(state)
            info = " · ".join(x for x in (clock(stem), dur_text(it.get("duration_sec"))) if x)
            if hits is not None and hits.get(stem, {}).get("snippet"):
                info = hits[stem]["snippet"]                 # где именно нашлось
            lock = "🔒 " if privacy.is_confidential(it, words) else ""
            short = re.sub(r"\s*·\s*\d{2}\.\d{2}\.\d{4}$", "", meeting_title(it))   # дата и так в заголовке дня
            rows.append({"day": day_label(stem), "iid": str(it["path"]), "title": lock + (short or meeting_title(it)),
                         "info": info, "chip": chip, "key": key})
        lst = self.records_tree
        lst.set_rows(rows)
        if hasattr(self, "tr_text"):
            self._highlight_search()
        sel = str(self.selected) if self.selected is not None else None
        if sel is None or not lst.exists(sel):
            last = str(self.rec_folder / (str(self.settings.get("last_selected", "")) + ".wav"))
            sel = last if lst.exists(last) else (rows[0]["iid"] if rows else None)
            self.selected = Path(sel) if sel else None
        if sel:
            lst.select(sel)
        if query:
            self.list_hint.config(text=f"Найдено встреч: {len(rows)}" if rows else "Ничего не найдено")
        else:
            self.list_hint.config(text="" if rows else "Встреч пока нет")
        self.show_meeting(self.selected)

    def meeting_rows(self):
        return self.records_tree.rows()

    def on_meeting_selected(self, iid=None):
        iid = iid or self.records_tree.selected
        if not iid:
            return
        self.selected = Path(iid)
        if self.settings.get("last_selected") != self.selected.stem:
            self.settings["last_selected"] = self.selected.stem
            self.save_settings()
        self.show_meeting(self.selected, force=True)

    # ------------------------------------------------------------------
    # Карточка встречи
    # ------------------------------------------------------------------
    def show_meeting(self, wav, force=False):
        if wav is None:
            self.detail.pack_forget()
            self.empty.pack(fill="both", expand=True)
            self._shown = None
            return
        self.empty.pack_forget()
        if not self.detail.winfo_ismapped():
            self.detail.pack(fill="both", expand=True)
        wav = Path(wav)
        meta = read_json(wav.with_suffix(".json")) or {}
        item = {"path": wav, **meta}
        state, key = self.meeting_state(item)
        summary_mtime = self._mtime(self.summary_path(wav))
        tr_mtime = self._mtime(tr_mod.output_paths(wav)[1])
        signature = (str(wav), state, summary_mtime, tr_mtime)
        if not force and signature == getattr(self, "_shown", None):
            return
        self._shown = signature
        stem = wav.stem
        self.d_title.config(text=meeting_title(item))
        when = f"{day_label(stem)}, {clock(stem)}" if clock(stem) else stem
        parts = [when, dur_text(meta.get("duration_sec"))]
        if meta.get("meeting") and meta.get("window") and meta["meeting"] not in meta["window"]:
            parts.append(meta["meeting"])
        if meta.get("audio_deleted") or not wav.exists():
            parts.append("аудио удалено")
        closed = self.is_confidential(wav)
        self.conf_btn.config(text="🔓 Снять «Конфиденциально»" if closed else "🔒 Конфиденциально")
        if closed:
            parts.append("🔒 Конфиденциально: только локальная обработка")
        sent = self.cloud_log.services_for(stem)
        if sent:
            parts.append("☁ обработано в облаке: " + ", ".join(sent))
        self.d_meta.config(text=" · ".join(p for p in parts if p))
        desc = (meta.get("description") or "").strip()
        self.d_desc.config(text=desc)
        if desc:
            self.d_desc.pack(anchor="w", fill="x", pady=(4, 0))
        else:
            self.d_desc.pack_forget()
        self._player_show(wav, meta)
        self.proto_btn.state(["!disabled"] if tr_mod.has_transcript(wav) or self.summary_path(wav).exists()
                             else ["disabled"])
        self._fill_more_menu(wav)
        self._fill_action(wav, state, key)
        result = read_json(self.summary_path(wav))
        self._render_summary(result, wav, key)
        self._render_tasks(result)
        self._render_transcript(wav)
        self._highlight_search()
        self.render_voices(wav)
        self.render_chat()

    def _highlight_search(self):
        """Подсветить слова запроса в итогах и расшифровке открытой встречи; расшифровка прокручивается к первому."""
        query = self.search_query()
        for text in (self.sum_text, self.tr_text):
            text.tag_remove("found", "1.0", "end")
        if not query:
            return
        first = None
        for text in (self.sum_text, self.tr_text):
            text.configure(state="normal")
            for pat in daily._patterns(query):
                idx = "1.0"
                while True:
                    idx = text.search(pat, idx, stopindex="end", nocase=True)
                    if not idx:
                        break
                    end = text.index(f"{idx}+{len(pat)}c wordend")
                    text.tag_add("found", idx, end)
                    if text is self.tr_text and (first is None or text.compare(idx, "<", first)):
                        first = idx
                    idx = end
            text.tag_raise("found")
            text.configure(state="disabled")
        if first:
            self.tr_text.see(first)

    @staticmethod
    def _mtime(path):
        try:
            return Path(path).stat().st_mtime
        except OSError:
            return 0

    def _fill_action(self, wav, state, key):
        cmd, label, text = None, "", ""
        tq = getattr(self, "tq", None)
        st = tq.status.get(str(wav)) if tq else None
        if key == "busy" and st and st["state"] in ("queued", "loading", "downloading", "running", "paused"):
            text = {"queued": "Расшифровка в очереди", "loading": "Загружаю модель распознавания…",
                    "paused": "Расшифровка продолжится после встречи"}.get(st["state"], "")
            if st["state"] == "running":
                text = f"Расшифровываю: {int(st['progress'] * 100)}%"
            if st["state"] == "downloading":
                total = st.get("total_mb") or tr_mod.MODEL_MB.get(self.settings.get("whisper_model", tr_mod.DEFAULT_MODEL), 0)
                text = f"Скачиваю модель распознавания: {int(st.get('downloaded_mb') or 0)} из {total} МБ (один раз)"
            cmd, label = (lambda: self.cancel_transcription(wav)), "Отменить"
        elif key == "busy":
            text = "Готовлю итоги встречи…" if state == "готовлю итоги" else "Итоги подготовятся после текущих"
        elif key == "error":
            text = "Расшифровка не удалась: " + ((st or {}).get("error") or "")[:120]
            cmd, label = (lambda: self.transcribe_files([wav])), "Повторить"
        elif key == "audio" and wav.exists():
            text = "Встреча ещё не расшифрована."
            cmd, label = (lambda: self.transcribe_files([wav])), "Расшифровать"
        elif key == "text":
            text = "Итогов ещё нет."
            cmd, label = (lambda: self.request_summary(wav, automatic=False)), "Подготовить итоги"
        if text:
            self.action_text.config(text=text)
            if cmd:
                self.action_btn.config(text=label, command=cmd)
                self.action_btn.pack(side="right")
            else:
                self.action_btn.pack_forget()
            if not self.action_bar.winfo_ismapped():
                self.action_bar.pack(fill="x", before=self.detail_nb, pady=(12, 0))
        else:
            self.action_bar.pack_forget()

    def _fill_more_menu(self, wav):
        m = self.more_menu
        m.delete(0, "end")
        has_text = tr_mod.has_transcript(wav)
        m.add_command(label="Изменить название и описание…", command=lambda: self.edit_details(wav))
        if has_text:
            m.add_command(label="Подготовить итоги заново", command=lambda: self.request_summary(wav, rerun=True))
        if wav.exists():
            m.add_command(label="Расшифровать заново", command=lambda: self.transcribe_files([wav], force=True))
        if has_text:
            m.add_command(label="Протокол в браузере", command=lambda: self.open_html_protocol(wav))
            m.add_command(label="Открыть расшифровку (TXT)", command=lambda: self.open_path(tr_mod.output_paths(wav)[0]))
        if self.summary_path(wav).exists():
            m.add_command(label="Сохранить задачи в CSV…", command=lambda: self.export_tasks(wav))
        if has_text and self.crm_configured():
            m.add_command(label="Отправить в CRM", command=lambda: self.crm_push(wav, manual=True))
        if has_text and self.settings.get("kanban_token"):
            m.add_command(label="Отправить в Канбан", command=lambda: self.kanban_push(wav, manual=True))
        if wav.exists():
            m.add_command(label="Открыть аудио в друго…10152 tokens truncated… программ через запятую (как в диспетчере задач).")
        m_all = tk.BooleanVar(value=bool(s.get("mute_apps_all", False)))
        ttk.Checkbutton(p, text="Заглушать вообще все программы, кроме браузеров и программ для встреч",
                        variable=m_all).pack(anchor="w", pady=(0, 10))
        heading(p, "Если запись не работает")
        for text, cmd in (("Мастер настройки", self.open_first_run),
                          ("Подробная проверка звука", self.full_audio_check),
                          ("Отчёт для поддержки…", self.save_support_bundle)):
            ttk.Button(p, text=text, command=cmd).pack(anchor="w", pady=2)
        ttk.Label(p, style="Small.TLabel", wraplength=560, justify="left", text=(
            "Частая причина — антивирус Kaspersky: добавьте Meeting Hub в доверенные программы. "
            "Мастер настройки подскажет, где это сделать.")).pack(anchor="w", pady=(10, 0))

        # 3. Расшифровка и итоги
        p = page("Расшифровка и итоги")
        model = tk.StringVar(value=s.get("whisper_model", tr_mod.DEFAULT_MODEL))
        lang = tk.StringVar(value=s.get("language", "ru"))
        llm = tk.StringVar(value=s.get("ollama_model", self.default_llm))
        engines = {"GigaAM (русский, рекомендуется)": "gigaam", "Whisper": "whisper"}
        engine = tk.StringVar(value=next((k for k, v in engines.items() if v == s.get("asr_engine", "gigaam")),
                                         "GigaAM (русский, рекомендуется)"))
        grid = ttk.Frame(p); grid.pack(fill="x")
        ttk.Label(grid, text="Распознавание речи").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Combobox(grid, textvariable=engine, values=list(engines), state="readonly",
                     width=32).grid(row=0, column=1, sticky="w", padx=10)
        ttk.Label(grid, style="Small.TLabel", wraplength=520, justify="left", text=(
            "GigaAM — модель Сбера для русского языка, работает на вашем компьютере (при первом включении "
            "скачивается около 230 МБ). Если она не сработает или язык не русский, программа сама использует Whisper."
        )).grid(row=1, column=0, columnspan=2, sticky="w")
        ttk.Label(grid, text="Качество Whisper").grid(row=3, column=0, sticky="w", pady=(12, 4))
        ttk.Combobox(grid, textvariable=model, values=list(tr_mod.MODELS), state="readonly",
                     width=12).grid(row=3, column=1, sticky="w", padx=10, pady=(12, 4))
        mhint = ttk.Label(grid, style="Small.TLabel")
        mhint.grid(row=4, column=0, columnspan=2, sticky="w")
        model.trace_add("write", lambda *_: mhint.config(text=tr_mod.MODELS.get(model.get(), "")))
        mhint.config(text=tr_mod.MODELS.get(model.get(), ""))
        ttk.Label(grid, text="Язык встреч").grid(row=2, column=0, sticky="w", pady=(12, 4))
        ttk.Combobox(grid, textvariable=lang, values=["ru", "en", "auto"], state="readonly",
                     width=12).grid(row=2, column=1, sticky="w", padx=10, pady=(12, 4))
        ttk.Label(grid, text="Модель для итогов (Ollama)").grid(row=5, column=0, sticky="w", pady=(12, 4))
        orow = ttk.Frame(grid)                    # поле и кнопки рядом, в одной ячейке — не уезжают вправо
        orow.grid(row=5, column=1, sticky="w", padx=10, pady=(12, 4))
        ttk.Entry(orow, textvariable=llm, width=18).pack(side="left")
        ttk.Button(orow, text="Проверить", command=lambda: self.check_ollama(llm.get())).pack(side="left", padx=(8, 0))
        ttk.Button(orow, text="Установить ИИ…", command=self.open_ai_setup).pack(side="left", padx=(8, 0))
        voices_on = tk.BooleanVar(value=self.voices_wanted())
        vrow = ttk.Frame(p); vrow.pack(anchor="w", pady=(14, 0))
        ttk.Checkbutton(vrow, text="Определять, кто говорит (по голосу)", variable=voices_on).pack(side="left")
        ttk.Button(vrow, text="Известные голоса…", command=lambda: self.open_known_voices(win)).pack(
            side="left", padx=(12, 0))
        pause = tk.BooleanVar(value=self.auto_pause.get())
        ttk.Checkbutton(p, text="Не нагружать компьютер во время встречи", variable=pause).pack(anchor="w",
                                                                                              pady=(16, 0))
        hint(p, "Расшифровка и итоги ждут конца встречи, чтобы звонок не тормозил.")
        ttk.Label(p, style="Small.TLabel", wraplength=560, justify="left", text=(
            "Итоги и чат готовит локальная модель Ollama — нажмите «Установить ИИ…», программа всё сделает сама. "
            "Без неё в протоколе будет только расшифровка.")).pack(anchor="w")

        ttk.Separator(p).pack(fill="x", pady=(14, 8))
        ttk.Label(p, text="GigaChat (необязательно)", style="H2.TLabel").pack(anchor="w")
        g_code = tk.StringVar(value=s.get("giga_code", ""))
        hint(p, "Код вводить не нужно, если подключён Канбан или CRM «Этажи» (ниже) — GigaChat пустит по ним. "
                "Код доступа — запасной вариант, его выдаёт администратор. Ключи Сбера в программе не хранятся.")
        grow = ttk.Frame(p); grow.pack(fill="x")
        ttk.Label(grow, text="Код доступа (необязательно)").pack(side="left")
        ttk.Entry(grow, textvariable=g_code, show="•", width=34).pack(side="left", padx=8)

        g_on = tk.BooleanVar(value=bool(s.get("giga_enabled")))
        ttk.Checkbutton(p, text="Итоги, задачи и чат через GigaChat", variable=g_on).pack(anchor="w", pady=(10, 0))
        hint(p, "Если облако не отвечает или лимит кончился, программа сама использует локальную модель. "
                "Текст встреч уходит на сервер команды и дальше к Сберу — включайте, только если это допустимо "
                "для ваших встреч.")
        brow = ttk.Frame(p); brow.pack(fill="x", padx=(28, 0))
        ttk.Button(brow, text="Проверить GigaChat", command=lambda: self.check_giga(g_code.get().strip(), win)).pack(
            side="left")

        ttk.Separator(p).pack(fill="x", pady=(14, 8))
        ttk.Label(p, text="Канбан", style="H2.TLabel").pack(anchor="w")
        hint(p, "Готовые встречи (итоги, решения, задачи, расшифровка) попадают во вкладку «Встречи» вашего Канбана. "
                "Почта и пароль нужны только для подключения и нигде не сохраняются.")
        k_state = tk.StringVar(value=self.kanban_status_text())
        ttk.Label(p, textvariable=k_state).pack(anchor="w", padx=(28, 0))
        k_auto = tk.BooleanVar(value=bool(s.get("kanban_auto", True)))
        ttk.Checkbutton(p, text="Отправлять каждую готовую встречу автоматически", variable=k_auto).pack(
            anchor="w", padx=(28, 0), pady=(6, 0))
        krow = ttk.Frame(p); krow.pack(fill="x", padx=(28, 0), pady=(6, 0))
        ttk.Button(krow, text="Подключить…", command=lambda: self.kanban_connect_dialog(
            win, lambda: k_state.set(self.kanban_status_text()))).pack(side="left")
        ttk.Button(krow, text="Проверить", command=lambda: self.kanban_check(win)).pack(side="left", padx=(8, 0))
        ttk.Button(krow, text="Отключить", command=lambda: (self.kanban_disconnect(),
                                                              k_state.set(self.kanban_status_text()))).pack(
            side="left", padx=(8, 0))

        ttk.Separator(p).pack(fill="x", pady=(14, 8))
        ttk.Label(p, text="CRM «Этажи»", style="H2.TLabel").pack(anchor="w")
        hint(p, "Протоколы готовых встреч уходят во вкладку «Протоколы» CRM — по тем же правилам, что и в Канбан. "
                "Пароль хранится зашифрованным средствами Windows только на этом компьютере.")
        c_state = tk.StringVar(value=("Подключено: " + (s.get("crm_name") or s.get("crm_login", "")))
                               if self.crm_configured() else "Не подключено")
        ttk.Label(p, textvariable=c_state).pack(anchor="w", padx=(28, 0))
        cgrid = ttk.Frame(p); cgrid.pack(anchor="w", padx=(28, 0), pady=(6, 0))
        c_login = tk.StringVar(value=s.get("crm_login", ""))
        c_pwd = tk.StringVar()
        for r_, (lbl, var, extra) in enumerate((("Логин", c_login, {}), ("Пароль", c_pwd, {"show": "•"}))):
            ttk.Label(cgrid, text=lbl).grid(row=r_, column=0, sticky="w", pady=2)
            ttk.Entry(cgrid, textvariable=var, width=34, **extra).grid(row=r_, column=1, sticky="w", padx=8, pady=2)
        ttk.Label(cgrid, text="Пароль можно не вводить, если он уже сохранён.", style="Small.TLabel").grid(
            row=2, column=1, sticky="w", padx=8)
        c_prod = tk.StringVar(value=s.get("crm_product_name", ""))
        ttk.Label(cgrid, text="Проект").grid(row=3, column=0, sticky="w", pady=(6, 2))
        c_prod_box = ttk.Combobox(cgrid, textvariable=c_prod, state="readonly", width=32,
                                  values=[n for _i, n in s.get("crm_products") or []])
        c_prod_box.grid(row=3, column=1, sticky="w", padx=8, pady=(6, 2))
        ttk.Label(cgrid, text="Список появится после проверки входа; по умолчанию — ваш проект в CRM.",
                  style="Small.TLabel").grid(row=4, column=1, sticky="w", padx=8)
        c_url = tk.StringVar(value=s.get("crm_url", ""))
        ttk.Label(cgrid, text="Адрес CRM").grid(row=5, column=0, sticky="w", pady=(6, 2))
        ttk.Entry(cgrid, textvariable=c_url, width=34).grid(row=5, column=1, sticky="w", padx=8, pady=(6, 2))
        c_url_note = ttk.Label(cgrid, style="Small.TLabel", wraplength=360, justify="left",
                               text="Обычно оставьте пустым — адрес берётся автоматически (сейчас: "
                                    + self.crm_base() + "). Вписывайте, только если CRM переехала.")
        c_url_note.grid(row=6, column=1, sticky="w", padx=8)
        c_auto = tk.BooleanVar(value=bool(s.get("crm_auto", True)))
        ttk.Checkbutton(p, text="Отправлять каждую готовую встречу автоматически", variable=c_auto).pack(
            anchor="w", padx=(28, 0), pady=(6, 0))
        crow = ttk.Frame(p); crow.pack(fill="x", padx=(28, 0), pady=(6, 0))
        def refresh_c():
            c_state.set(("Подключено: " + (s.get("crm_name") or s.get("crm_login", "")))
                        if self.crm_configured() else "Не подключено")
            c_prod_box.configure(values=[n for _i, n in s.get("crm_products") or []])
            c_prod.set(s.get("crm_product_name", ""))
            c_url_note.config(text="Обычно оставьте пустым — адрес берётся автоматически (сейчас: "
                                   + self.crm_base() + "). Вписывайте, только если CRM переехала.")
        ttk.Button(crow, text="Проверить вход и сохранить", command=lambda: self.crm_check(
            c_prod.get(), c_login.get(), c_pwd.get(), win, refresh_c, url=c_url.get())).pack(side="left")
        ttk.Button(crow, text="Отключить", command=lambda: (self.crm_disconnect(), refresh_c())).pack(
            side="left", padx=(8, 0))

        ttk.Separator(p).pack(fill="x", pady=(14, 8))
        ttk.Label(p, text="Конфиденциальность", style="H2.TLabel").pack(anchor="w")
        hint(p, "Встречи с пометкой «Конфиденциально» обрабатываются только локально: GigaChat и Канбан их не получают.")
        p_mask = tk.BooleanVar(value=bool(s.get("privacy_mask", True)))
        ttk.Checkbutton(p, text="Скрывать личные данные перед отправкой в GigaChat (ФИО, телефоны, почта, счета, суммы)",
                        variable=p_mask).pack(anchor="w", padx=(28, 0), pady=(4, 0))
        k_text = tk.BooleanVar(value=bool(s.get("kanban_transcript", False)))
        ttk.Checkbutton(p, text="Отправлять в Канбан и полную расшифровку (по умолчанию только итоги и задачи)",
                        variable=k_text).pack(anchor="w", padx=(28, 0), pady=(4, 0))
        ttk.Label(p, text="Слова, по которым встреча считается конфиденциальной (через запятую):").pack(
            anchor="w", padx=(28, 0), pady=(8, 0))
        p_words = tk.StringVar(value=s.get("privacy_words", ""))
        ttk.Entry(p, textvariable=p_words, width=60).pack(anchor="w", padx=(28, 0))
        ttk.Button(p, text="Журнал отправок в облако…", command=self.open_cloud_log).pack(
            anchor="w", padx=(28, 0), pady=(8, 0))

        # 4. Google Calendar
        p = page("Календарь")
        heading(p, "Тема встречи из календаря")
        hint(p, "При начале записи Meeting Hub ищет событие, которое идёт сейчас или начинается рядом с этим временем, "
                "и использует его тему как название встречи. Название, изменённое вручную, сохраняется.")
        ttk.Label(p, text="OAuth Client ID (тип Desktop app)").pack(anchor="w", padx=(28, 0), pady=(2, 4))
        calendar_client = tk.StringVar(value=s.get("google_calendar_client_id", ""))
        ttk.Entry(p, textvariable=calendar_client, width=64).pack(anchor="w", padx=(28, 0))
        ttk.Label(p, style="Small.TLabel", wraplength=540, justify="left",
                  text="Создайте OAuth Client ID типа Desktop app в Google Cloud Console и включите Google Calendar API.").pack(
                      anchor="w", padx=(28, 0), pady=(4, 10))
        calendar_state = ttk.Label(p, text="Подключено" if self.google_calendar.connected else "Не подключено",
                                   style="Small.TLabel")
        calendar_state.pack(anchor="w", padx=(28, 0), pady=(0, 6))
        calendar_row = ttk.Frame(p)
        calendar_row.pack(anchor="w", padx=(28, 0))
        ttk.Button(calendar_row, text="Подключить Google Calendar", command=lambda: self.connect_google_calendar(
            calendar_client.get(), calendar_state)).pack(side="left")
        ttk.Button(calendar_row, text="Отключить", command=lambda: self.disconnect_google_calendar(
            calendar_state)).pack(side="left", padx=(8, 0))

        # 5. Хранение
        p = page("Хранение")
        keep_now = int(s.get("keep_audio_days", 0))
        keep = tk.StringVar(value=next((k for k, v in self.KEEP_CHOICES if v == keep_now), "всегда"))
        row = ttk.Frame(p); row.pack(anchor="w")
        ttk.Label(row, text="Хранить аудио").pack(side="left")
        ttk.Combobox(row, textvariable=keep, values=[k for k, _ in self.KEEP_CHOICES], state="readonly",
                     width=12).pack(side="left", padx=10)
        used = daily.folder_size(self.rec_folder, "*.wav") / (1024 ** 3)
        ttk.Label(p, style="Small.TLabel", wraplength=560, justify="left", text=(
            "Удаляется только аудио старше срока и только с готовой расшифровкой; тексты, итоги и протоколы "
            f"хранятся всегда. Час записи — около 220 МБ. Сейчас аудио занимает {used:.1f} ГБ.")
                  ).pack(anchor="w", pady=(6, 12))
        ttk.Button(p, text="Открыть папку с записями", command=lambda: self.open_path(self.rec_folder)).pack(anchor="w")
        upd = tk.BooleanVar(value=bool(s.get("check_updates", True)))
        heading(p, "Обновления", top=18)
        ttk.Checkbutton(p, text="Проверять обновления", variable=upd).pack(anchor="w")
        ttk.Button(p, text="Проверить сейчас", command=lambda: self.check_updates(manual=True)).pack(anchor="w",
                                                                                                   pady=(6, 0))
        ttk.Label(p, style="Small.TLabel", text=f"Версия {self.app_version} · данные: {self.data_dir}",
                  wraplength=560).pack(anchor="w", pady=(16, 0))

        # 6. Для опытных
        p = page("Для опытных")
        ttk.Label(p, style="Muted.TLabel", wraplength=560, justify="left", text=(
            "Как программа решает, что идёт встреча, и как её научить. Обычно сюда заходить не нужно.")
                  ).pack(anchor="w", pady=(0, 10))
        for text, cmd in (("Журнал обнаружения и обучение…", self.open_journal_window),
                          ("Шаблоны встреч…", self.open_patterns),
                          ("Встреча была, но не записалась…", self.missed_meeting),
                          ("Начать режим встречи вручную", lambda: self.user_action("manual_start")),
                          ("Завершить режим встречи", lambda: self.user_action("manual_end")),
                          ("Экспорт данных обучения…", self.export_training),
                          ("Импорт данных обучения…", self.import_training)):
            ttk.Button(p, text=text, command=cmd).pack(anchor="w", pady=2)

        def save():
            if daily.autostart_supported() and auto.get() != daily.autostart_enabled():
                try:
                    daily.set_autostart(auto.get())
                except OSError as e:
                    messagebox.showerror("Автозапуск", f"Не удалось изменить автозапуск: {e}", parent=win)
            want_full = bool(full.get())
            was_full = self.record_meetings.get() and self.auto_transcribe.get() and self.auto_summary.get()
            if want_full and not was_full:
                ok, why = tr_mod.LocalWhisper.available()
                if not ok:
                    messagebox.showerror("Расшифровка", why, parent=win)
                    want_full = False
            if want_full != was_full:
                for var in (self.record_meetings, self.auto_transcribe, self.auto_summary):
                    var.set(want_full)
            if self.auto_detect.get() != bool(detect.get()):
                self.auto_detect.set(bool(detect.get()))
                self.toggle_auto_detect()
            self.auto_pause.set(bool(pause.get()))
            old = (s.get("whisper_model", tr_mod.DEFAULT_MODEL), s.get("language", "ru"), s.get("asr_engine", "gigaam"),
                   s.get("giga_code", ""))
            if g_on.get() and not s.get("giga_enabled") and not messagebox.askokcancel(
                    "GigaChat", "Тексты встреч (расшифровка и вопросы в чате) будут отправляться на сервер команды и дальше в облако Сбера.\n\n"
                    "Включить?", icon="warning", parent=win):
                g_on.set(False)
            if d_on.get():
                try:
                    dictation.parse_hotkey(d_key.get())
                except dictation.DictationError as e:
                    messagebox.showwarning("Голосовой ввод", f"Сочетание «{d_key.get()}»: {e}.", parent=win)
                    return
            dict_changed = (bool(d_on.get()), d_key.get().strip()) != (
                bool(s.get("dictation_enabled", True)), s.get("dictation_hotkey") or dictation.DEFAULT_HOTKEY)
            s.update(dictation_enabled=bool(d_on.get()), dictation_hotkey=d_key.get().strip(),
                     dictation_mode=next((k for k, v in dictation.MODES.items() if v == d_mode.get()),
                                         dictation.DEFAULT_MODE))
            if dict_changed:
                self.setup_dictation()
            new_theme = dict(self.THEMES)[theme_var.get()]
            s.update(close_to_tray=bool(tray_var.get()), check_updates=bool(upd.get()),
                     keep_audio_days=dict(self.KEEP_CHOICES)[keep.get()], whisper_model=model.get(), asr_engine=engines[engine.get()],
                     language=lang.get(), ollama_model=llm.get().strip() or self.default_llm,
                     record_meetings=self.record_meetings.get(), auto_transcribe=self.auto_transcribe.get(),
                     auto_summary=self.auto_summary.get(), auto_detect=self.auto_detect.get(),
                     auto_pause=self.auto_pause.get(), voices_enabled=bool(voices_on.get()),
                     giga_enabled=bool(g_on.get()), giga_code=g_code.get().strip(),
                     kanban_auto=bool(k_auto.get()), crm_auto=bool(c_auto.get()), **self._crm_product_choice(c_prod.get()), mute_win_sounds=bool(w_snd.get()), auto_unmute_mic=bool(a_mic.get()), mute_apps=bool(m_apps.get()),
                     mute_apps_list=m_list.get().strip() or appmute.DEFAULT_LIST, mute_apps_all=bool(m_all.get()),
                     privacy_mask=bool(p_mask.get()),
                     kanban_transcript=bool(k_text.get()), privacy_words=p_words.get().strip())
            for old_key in ("salute_enabled", "salute_key", "salute_scope", "salute_insecure"):
                s.pop(old_key, None)                      # SaluteSpeech из программы убран
            theme_changed = new_theme != s.get("theme", "system")
            s["theme"] = new_theme
            if theme_changed:
                self.apply_theme(new_theme)
                theme_changed = False
            self.save_settings()
            tq = getattr(self, "tq", None)
            if tq is not None:
                tq.language = None if lang.get() == "auto" else lang.get()
                if old != (model.get(), lang.get(), engines[engine.get()], g_code.get().strip()) and not tq.busy():
                    tq.engine = None
            self.last_event_text = "Настройки сохранены."
            self.refresh_status()
            win.destroy()

        bar = ttk.Frame(win, padding=14)
        bar.pack(fill="x")
        ttk.Button(bar, text="Отмена", command=cancel_settings).pack(side="right")
        ttk.Button(bar, text="Сохранить", style="Accent.TButton", command=save).pack(side="right", padx=(0, 8))

    def apply_theme(self, mode):
        """Сменить оформление сразу, без перезапуска."""
        self.pal = theme.apply(self.root, mode)
        for text in (self.sum_text, self.tr_text):
            theme.text_style(text, self.pal)
            text.configure(state="disabled")
        self.status.restyle(self.pal)
        self.work.restyle(self.pal)
        self.records_tree.set_pal(self.pal)
        self.chat_restyle()
        self.action_bar.configure(bg=self.pal["select"])
        self.action_text.configure(bg=self.pal["select"], fg=self.pal["select_fg"], font=(theme.FONT, 10))
        if getattr(self, "_placeholder", False):
            self._entry_style("Placeholder.TEntry")
        self.refresh_records()
        self.show_meeting(self.selected, force=True)
        self.refresh_status()

    # ------------------------------------------------------------------
    # Журнал отправок в облако
    # ------------------------------------------------------------------
    def open_cloud_log(self):
        win = tk.Toplevel(self.root)
        win.title("Журнал отправок в облако")
        win.geometry(theme.size(win, 900, 420))
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, style="Muted.TLabel", wraplength=860, justify="left", text=(
            "Что и когда уходило за пределы компьютера. Тексты встреч здесь не хранятся — только сведения об отправке.")
                  ).pack(anchor="w", pady=(0, 8))
        cols = ("time", "service", "meeting", "what", "masked", "result")
        tree = ttk.Treeview(frame, columns=cols, show="headings")
        for c, t, w in (("time", "Когда", 130), ("service", "Куда", 80), ("meeting", "Встреча", 230),
                        ("what", "Что", 150), ("masked", "Скрыто данных", 100), ("result", "Итог", 160)):
            tree.heading(c, text=t)
            tree.column(c, width=w, anchor="w")
        tree.pack(fill="both", expand=True)
        for e in reversed(self.cloud_log.read(300)):
            tree.insert("", "end", values=(
                e.get("time", "").replace("T", " "), e.get("service", ""), e.get("meeting", ""), e.get("what", ""),
                e.get("masked", 0), "отправлено" if e.get("ok") else "ошибка: " + e.get("error", "")))

    # ------------------------------------------------------------------
    # Журнал обнаружения (для опытных)
    # ------------------------------------------------------------------
    def open_journal_window(self):
        if getattr(self, "journal_win", None) is not None and self.journal_win.winfo_exists():
            self.journal_win.lift()
            return
        win = self.journal_win = tk.Toplevel(self.root)
        win.title("Журнал обнаружения и обучение")
        win.geometry(theme.size(win, 1180, 640))
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        self.build_training_panel(frame)

        def closed(_e=None):
            if _e is None or _e.widget is win:
                for name in ("training_tree", "training_summary", "mic_label"):
                    if hasattr(self, name):
                        delattr(self, name)
        win.bind("<Destroy>", closed)

