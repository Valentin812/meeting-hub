# -*- coding: utf-8 -*-
"""Главное окно Meeting Hub v7: список встреч слева, выбранная встреча справа, одна главная кнопка.

Всё техническое — в окне «Настройки». Логика (обнаружение, запись, расшифровка, итоги) живёт в app.py,
здесь только то, что видит пользователь.
"""
import csv
import json
import re
import threading
import tkinter as tk
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import ttk, filedialog, messagebox, font as tkfont

import numpy as np

import appmute
from analyzer import task_sources
import daily
import dictation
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


def display_title(item):
    """У названия из окна сервис уже указан в строке с датой. Пользовательское имя не сокращаем."""
    title = meeting_title(item)
    service = (item.get("meeting") or "").strip()
    if not (item.get("title") or "").strip() and service:
        return title.removesuffix(" | " + service).rstrip() or title
    return title


def task_details(task, source=""):
    """Исполнители и срок: метки остаются в копируемом тексте, выделены только известные значения."""
    who = str(task.get("owner") or "").strip()
    when = str(task.get("deadline") or "").strip()
    return [("Исполнители: ", ("details",)),
            (who or "не назначены", ("details", "person") if who else ("details",)),
            ("   ·   Срок: ", ("details",)),
            (when or "не указан", ("details", "deadline") if when else ("details",)),
            (source + "\n", ("details", "source_time") if source else ("details",))]


def word_cues(text, start, end, times=None, *, estimate=True):
    """Метки слов текущей реплики. В старых записях известны только её начало и конец."""
    spans = [m.span() for m in re.finditer(r"\S+", text)]
    if not spans:
        return []
    if not (isinstance(times, list) and len(times) == len(spans)
            and all(isinstance(t, (int, float)) and start <= t <= end for t in times)
            and times == sorted(times)):
        if not estimate:
            return []
        times = [start + (end - start) * a / len(text) for a, _ in spans]
    return [(t, a, b) for t, (a, b) in zip(times, spans)]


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

        self._icons = {"logo": widgets.app_icon(round(34 * k)), "window": widgets.app_icon(64)}
        if self._icons["window"] is not None:
            try:
                root.iconphoto(True, self._icons["window"])
            except tk.TclError:
                pass
        body = self.body = ttk.PanedWindow(root, orient="horizontal")
        widgets.fill_window(body)
        self.reading = False
        left = self.sidebar = ttk.Frame(body, padding=(14, 14, 14, 16), style="Side.TFrame")
        body.add(left, weight=0)
        workspace = ttk.Frame(body)
        body.add(workspace, weight=1)

        # При перетаскивании разделителя оставляем место кнопкам и обеим шкалам.
        def clamp_sidebar(pos):
            limit = body.winfo_width() - round(570 * k)
            return max(round(278 * k), min(pos, limit))

        def fit_sidebar():
            if not self.reading and body.winfo_width() > 1:
                pos = body.sashpos(0)
                width = clamp_sidebar(pos)
                if width != pos:
                    body.sashpos(0, width)

        # Сам ttk заканчивает раскладку панелей после Configure.
        left.bind("<Configure>", lambda _e: body.after_idle(fit_sidebar))
        body.bind("<Configure>", lambda _e: body.after_idle(fit_sidebar))
        header = ttk.Frame(workspace, padding=(18, 10, 20, 10))
        header.pack(fill="x")
        header.bind("<Configure>", self._fit_status)
        self.status = widgets.Pill(header, pal)
        self.work = widgets.Pill(header, pal, size=9)          # фоновая обработка — отдельно от встречи
        self.work.bind("<Button-1>", lambda _e: self.select_working())
        self.work.configure(cursor="hand2")
        self.settings_btn = ttk.Button(header, text="⚙", width=0, style="Tool.TButton", command=self.open_settings_dialog)
        self.settings_btn.pack(side="right")
        self.rec_btn = ttk.Button(header, text="●  Записать", style="Accent.TButton",
                                  command=self.toggle_recording_button)
        self.rec_btn.pack(side="right", padx=(0, 12))
        self.status.pack(side="left")
        self.read_btn = ttk.Button(header, text="Режим чтения", width=0, compound="left", style="Tool.TButton",
                                   command=self.toggle_reading)
        self.read_btn.pack(side="right", padx=(0, 16))
        root.bind("<F11>", self.toggle_reading)
        root.bind("<Escape>", self._exit_reading)
        widgets.sash_preview(body, clamp_sidebar)
        self._header = header
        # Звук и уровни живут в одной строке. Они не могут вытеснить «Остановить».
        self._activity = ttk.Frame(workspace, padding=(18, 0, 20, 9))
        self.substatus = ttk.Label(self._activity, text="", style="Small.TLabel")
        self._sources = ttk.Frame(self._activity)
        self._level_images = widgets.level_images(root, pal)
        self._source_controls = {}
        self._mic_on, self._sys_on, self._rec_private = tk.BooleanVar(), tk.BooleanVar(), tk.BooleanVar()
        ttk.Label(self._sources, text="В записи:", style="Muted.TLabel").pack(side="left")
        for name, label, variable, cmd in (("mic", "Микрофон", self._mic_on,
                                            lambda: self.toggle_mic_mute(muted=not self._mic_on.get())),
                                            ("system", "Звук ПК", self._sys_on, self.toggle_system_mute)):
            control = ttk.Checkbutton(self._sources, text=label, variable=variable, command=cmd, compound="right")
            control.pack(side="left", padx=(12, 0))
            self._source_controls[name] = control
        ttk.Checkbutton(self._sources, text="Конфиденциально", variable=self._rec_private,
                        command=self.toggle_recording_confidential).pack(side="left", padx=(12, 0))
        ttk.Frame(workspace, height=1, style="Rule.TFrame").pack(fill="x", padx=(18, 20))

        # Слева — встречи
        brand = ttk.Frame(left, style="Side.TFrame")
        brand.pack(fill="x", padx=6, pady=(0, 18))
        if self._icons["logo"] is not None:
            ttk.Label(brand, image=self._icons["logo"], style="Side.Title.TLabel").pack(side="left", padx=(0, 10))
        ttk.Label(brand, text="Meeting Hub", style="Side.Title.TLabel").pack(side="left")
        search = ttk.Frame(left, style="Side.TFrame")
        search.pack(fill="x", pady=(0, 14))
        self.search_var = tk.StringVar()
        self.clear_btn = ttk.Button(search, text="×", width=1, style="Side.TButton", command=self.clear_search)
        self.search_entry = ttk.Entry(search, textvariable=self.search_var, style="Side.TEntry", width=14)
        self.search_entry.pack(side="left", fill="x", expand=True)
        self.search_icon = ttk.Label(self.search_entry, text="⌕", style="Search.TLabel")
        self.search_icon.place(x=round(11 * k), rely=.5, anchor="w")
        self.search_hint = ttk.Label(self.search_entry, text="Поиск по встречам", style="Search.TLabel")
        self.search_key = ttk.Label(self.search_entry, text="Ctrl+F", style="Search.TLabel")
        for label in (self.search_icon, self.search_hint, self.search_key):
            label.bind("<Button-1>", self.focus_search)
            label.configure(cursor="xterm")
        self._search_placeholder(True)
        self.search_entry.bind("<FocusIn>", lambda _e: self._search_placeholder(False))
        self.search_entry.bind("<FocusOut>", lambda _e: self._search_placeholder(True))
        self.search_entry.bind("<Escape>", self.clear_search)
        self.search_entry.bind("<Return>", self._open_result)
        self.search_entry.bind("<Down>", self._open_result)
        root.bind("<Control-KeyPress>", self._search_shortcut, add="+")
        self.search_var.trace_add("write", self._on_search)
        top = ttk.Frame(left, style="Side.TFrame")
        top.pack(fill="x", pady=(0, 4))
        ttk.Label(top, text="Встречи", style="Side.H2.TLabel").pack(side="left", padx=(8, 6))
        self.list_count = ttk.Label(top, text="Загрузка…", style="Side.Small.TLabel")
        self.list_count.pack(side="left")
        self.add_btn = ttk.Button(top, text="＋ Добавить файл", width=0, style="Add.Side.TButton", command=self.add_files)
        self.add_btn.pack(side="right")
        self.chat_all_btn = ttk.Button(left, text="Чат по всем встречам", style="Side.TButton", compound="left",
                                       command=self.open_all_chat)
        self.chat_all_btn.pack(side="bottom", fill="x", pady=(10, 0))
        self.update_btn = ttk.Button(left, style="Side.TButton", command=self.install_found_update)
        self.records_tree = widgets.MeetingList(left, pal, on_select=self.on_meeting_selected,
                                                on_open=lambda _i: self.open_protocol())
        self.records_tree.canvas.bind("<Escape>", lambda e: self.clear_search() if self.search_query() else None)
        self.records_tree.pack(fill="both", expand=True)

        # Справа — встреча
        right = self.reader = ttk.Frame(workspace, padding=(18, 14, 20, 16))
        right.bind("<Configure>", self._reader_width)
        right.pack(fill="both", expand=True)
        self.detail = ttk.Frame(right)
        head = ttk.Frame(self.detail)
        head.pack(fill="x")
        head.columnconfigure(0, weight=1)
        title = ttk.Frame(head)
        title.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.d_title = ttk.Label(title, text="", style="Meeting.TLabel", justify="left", cursor="hand2")
        self.d_title.pack(side="left")
        self.d_title.bind("<Button-1>", lambda _e: self.edit_details(self.selected))
        self.edit_icon = ttk.Label(title, text="✎", style="Muted.TLabel", cursor="hand2")
        self.edit_icon.pack(side="left", padx=6)
        self.edit_icon.bind("<Button-1>", lambda _e: self.edit_details(self.selected))
        root.bind("<F2>", lambda _e: self.selected and self.edit_details(self.selected))
        self._full_title = self._full_desc = ""
        title.bind("<Configure>", self._fit_heading)
        meta = ttk.Frame(head)
        meta.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self.d_meta = ttk.Label(meta, text="", style="Muted.TLabel", justify="left", compound="left")
        self.d_desc = ttk.Label(head, text="", justify="left", cursor="hand2")
        self.d_desc.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.d_desc.bind("<Button-1>", lambda _e: self.edit_details(self.selected))
        self.d_meta.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(100, e.width - round(28 * k))))
        btns = ttk.Frame(head)
        btns.grid(row=0, column=1, sticky="ne")
        self.proto_btn = ttk.Button(btns, text="Протокол Word", width=0, compound="left",
                                    style="Export.TButton", command=self.open_protocol)
        self.proto_btn.pack(side="left")
        self.confidential = tk.BooleanVar()
        self.conf_btn = ttk.Checkbutton(meta, text="Конфиденциально", variable=self.confidential, style="Private.TCheckbutton",
                                        command=self._toggle_private)
        self.conf_btn.pack(side="right", anchor="n", padx=(10, 0))
        self.d_meta.pack(side="left", fill="x", expand=True)
        self.more_btn = ttk.Menubutton(btns, text="Ещё", style="Tool.TMenubutton", width=0)
        self.more_btn.pack(side="left", padx=(6, 0))
        self.more_menu = tk.Menu(self.more_btn, tearoff=False)
        self.more_btn["menu"] = self.more_menu

        # Проигрыватель
        self.pbar = ttk.Frame(head)
        self.pbar.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        self.play_btn = ttk.Button(self.pbar, text="▶", width=3, style="Accent.TButton",
                                   command=self.play_selected_record)
        self.play_btn.pack(side="left")
        self._play_speed = 1.0
        self.speed_btn = ttk.Menubutton(self.pbar, text="1×", width=5, style="Tool.TMenubutton")
        self.speed_btn.pack(side="right", padx=(10, 0))
        speeds = tk.Menu(self.speed_btn, tearoff=False)
        self.speed_btn.configure(menu=speeds)
        for speed in player_mod.SPEEDS:
            speeds.add_command(label=self._speed_label(speed), command=lambda v=speed: self._set_speed(v))
        self.p_time = ttk.Label(self.pbar, text="0:00 / 0:00", style="Muted.TLabel", anchor="e")
        self.p_time.pack(side="right")
        self.p_scale = ttk.Scale(self.pbar, from_=0, to=1, orient="horizontal", style="Player.Horizontal.TScale",
                                 cursor="hand2")
        self.p_scale.pack(side="left", fill="x", expand=True, padx=10)
        self.p_scale.bind("<ButtonPress-1>", self._player_scrub)
        self.p_scale.bind("<B1-Motion>", self._player_scrub)
        self.p_scale.bind("<ButtonRelease-1>", self._player_seek_release)
        self.player = None
        self._p_drag = False
        self._p_job = None
        self._clip_job = None
        self._segments = []
        self._transcript_pending = None
        self._source_cache = {}

        self.action_bar = tk.Frame(self.detail, bg=pal["select"], padx=14, pady=10)
        self.action_text = tk.Label(self.action_bar, text="", bg=pal["select"], fg=pal["select_fg"],
                                    font=(theme.FONT, 10), anchor="w", justify="left")
        self.action_text.pack(side="left", fill="x", expand=True)
        # У Tk каждая новая команда остаётся зарегистрированной до удаления кнопки.
        self.action_btn = ttk.Button(self.action_bar, text="", style="Accent.TButton", command=lambda: self._action_cmd())
        self.action_btn.pack(side="right")

        self.detail_nb = ttk.Notebook(self.detail, style="Meeting.TNotebook")
        self.detail_nb.pack(fill="both", expand=True, pady=(10, 0))
        self.sum_text = self._text_tab(self.detail_nb, "Итоги")
        self.task_text = self._text_tab(self.detail_nb, "Задачи")
        self.tasks_tab = self.task_text.master
        for doc in (self.sum_text, self.task_text):
            doc.tag_bind("task_link", "<ButtonRelease-1>", self._open_task_source)
            doc.tag_bind("task_link", "<Enter>", lambda e: e.widget.configure(cursor="hand2"))
            doc.tag_bind("task_link", "<Leave>", lambda e: e.widget.configure(cursor=""))
        self.topics_tab = ttk.Frame(self.detail_nb, padding=(8, 8, 8, 0))
        self.detail_nb.add(self.topics_tab, text="Темы")
        self.topic_tree = ttk.Treeview(self.topics_tab, columns=("time", "topic", "summary"), show="headings",
                                       selectmode="browse", height=7)
        self.topic_tree.heading("time", text="Время")
        self.topic_tree.heading("topic", text="Тема")
        self.topic_tree.heading("summary", text="О чём говорили")
        self.topic_tree.column("time", width=104, minwidth=92, stretch=False, anchor="w")
        self.topic_tree.column("topic", width=160, minwidth=110, stretch=False, anchor="w")
        self.topic_tree.column("summary", width=280, minwidth=150, stretch=True, anchor="w")
        self.topic_tree.pack(fill="both", expand=True)
        self.topic_tree.bind("<<TreeviewSelect>>", self._topic_selected)
        self.topic_tree.bind("<Double-1>", lambda _e: self._play_topic())
        self.topic_tree.bind("<Return>", lambda _e: self._play_topic())
        topic_actions = ttk.Frame(self.topics_tab)
        topic_actions.pack(fill="x", pady=(6, 0))
        self.topic_evidence = ttk.Label(topic_actions, style="Small.TLabel", wraplength=430, justify="left")
        self.topic_evidence.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.topic_play_btn = ttk.Button(topic_actions, text="Слушать фрагмент", command=self._play_topic)
        self.topic_play_btn.pack(side="right")
        self.topic_items = []
        self._tr_match = None
        self._tr_search_pending = False
        self.tr_text = self._text_tab(self.detail_nb, "Расшифровка", self._highlight_visible)
        self.fix_bar = ttk.Frame(self.tr_text.master)
        ttk.Button(self.fix_bar, text="Исправить голос…", command=self.fix_selected_voice).pack(side="right")
        hint = ttk.Label(self.fix_bar, text="Нажмите реплику, чтобы послушать. Для исправления выделите текст.",
                         style="Small.TLabel", wraplength=300, justify="left")
        hint.pack(side="left", fill="x", expand=True, padx=(4, 8))
        hint.bind("<Configure>", lambda e: hint.configure(wraplength=max(100, e.width - 6)))
        self.tr_text.bind("<Button-3>", self._transcript_menu)
        self.tr_text.bind("<Map>", self._show_playhead)
        self.tr_text.tag_bind("playable", "<ButtonRelease-1>", self._play_segment)
        self.tr_text.tag_bind("playable", "<Enter>", lambda _e: self.tr_text.configure(cursor="hand2"))
        self.tr_text.tag_bind("playable", "<Leave>", lambda _e: self.tr_text.configure(cursor=""))
        self.build_voices_tab(self.detail_nb)
        self._set_meeting_images()
        self.build_chat_tab(self.detail_nb)
        for control in (self.play_btn, self.speed_btn, self.p_scale, self.tr_text, self.sum_text, self.task_text,
                        self.topic_tree, self.chat_log,
                        self.records_tree.canvas, self.detail_nb):
            control.bind("<Left>", self._player_step)
            control.bind("<Right>", self._player_step)
        self.detail_nb.bind("<Configure>", self._fit_tabs)

        self.empty = ttk.Frame(right, padding=(16, 36))
        big = widgets.app_icon(72)
        if big is not None:
            self._icons["big"] = big
            ttk.Label(self.empty, image=big).pack(anchor="w", pady=(0, 16))
        self.empty_title = ttk.Label(self.empty, style="H2.TLabel")
        self.empty_title.pack(anchor="w")
        self.empty_hint = ttk.Label(self.empty, style="Muted.TLabel", wraplength=420, justify="left")
        self.empty_hint.pack(fill="x", pady=(8, 16))
        self.empty_hint.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(100, min(520, e.width - 4))))
        self.empty_action = ttk.Button(self.empty, command=lambda: self.clear_search() if self.search_query()
                                       else self.add_files())
        self.empty_action.pack(anchor="w")
        self._appearance = None
        self.selected = None
        self.read_btn.state(["disabled"])

    def _text_tab(self, nb, title, on_scroll=None):
        frame = ttk.Frame(nb, style="Paper.TFrame", padding=8)
        nb.add(frame, text=title, padding=(0, 8, 0, 0))
        return widgets.document(frame, self.pal, on_scroll)

    def _set_meeting_images(self):
        self._tab_images, self._section_images, self._tools = widgets.meeting_images(self.root, self.pal)
        for widget, name in ((self.search_icon, "search"), (self.chat_all_btn, "chat"), (self.d_meta, "calendar"),
                             (self.settings_btn, "settings"), (self.edit_icon, "edit"), (self.proto_btn, "export")):
            widget.configure(image=self._tools.get(name, ""))
        self.read_btn.configure(image="" if self.reading else self._tools.get("book", ""))

    def _fit_tabs(self, _e=None):
        """На небольшом экране оставляем место всем пяти подписям."""
        nb = self.detail_nb
        wide = nb.winfo_width() >= round(620 * theme.ui_scale(nb))
        if wide != getattr(self, "_wide_heading", None):
            self._wide_heading = wide
            self.d_title.configure(style="Meeting.TLabel" if wide else "Compact.Meeting.TLabel")
            self.proto_btn.configure(text="Протокол Word" if wide else "В Word")
            self._fit_heading()
        images = self._tab_images if wide and self.pal["relief"] == "flat" else ()
        if images != getattr(self, "_visible_icons", None):
            self._visible_icons = images
            for i, tab in enumerate(nb.tabs()):
                nb.tab(tab, image=images[i] if images else "", compound="left")

    def _fit_heading(self, _e=None):
        """Длинные названия и описания можно целиком открыть щелчком или по F2."""
        style = ttk.Style(self.root)
        for widget, value, space in ((self.d_title, self._full_title, round(32 * theme.ui_scale(self.root))),
                                     (self.d_desc, self._full_desc, 6)):
            font = tkfont.Font(font=style.lookup(widget["style"] or "TLabel", "font"))
            width = max(80, widget.master.winfo_width() - space)
            widget.configure(text=widgets.fit_line(value, font, width))

    def _reader_width(self, _e=None):
        if self.reading:
            # На широком мониторе не растягиваем строку на всю ширину.
            inset = max(16, (self.reader.winfo_width() - round(950 * theme.ui_scale(self.root))) // 2)
            self.reader.configure(padding=(inset, 14, inset, 16))

    def toggle_reading(self, _e=None):
        """Скрыть список, не пересоздавая встречу. При возврате восстановить ширину панели."""
        if self.reading:
            self.reading = False
            self.reader.configure(padding=(18, 14, 20, 16))
            self.body.insert(0, self.sidebar, weight=0)
            self.body.sashpos(0, self._list_width)
            self.read_btn.configure(text="Режим чтения", image=self._tools.get("book", ""))
        elif self.selected:
            self.reading = True
            self._list_width = self.body.sashpos(0)
            self.body.forget(self.sidebar)
            self.read_btn.configure(text="←  К списку", image="")
            if self.root.focus_get() in (self.search_entry, self.records_tree.canvas):
                self.detail_nb.focus_set()

    def _exit_reading(self, _e=None):
        if self.reading:
            self.toggle_reading()

    def _toggle_private(self):
        try:
            self.toggle_confidential(self.selected)
        finally:
            # При ошибке записи или обязательной пометке по словарю показываем реальное состояние.
            self.confidential.set(bool(self.selected and self.is_confidential(self.selected)))

    # ------------------------------------------------------------------
    # Поиск
    # ------------------------------------------------------------------
    def _search_shortcut(self, event):
        # В Windows физическая клавиша F (VK_F) работает и в русской раскладке.
        if (event.keysym.lower() == "f" or (widgets.is_windows() and event.keycode == 0x46)) and not event.state & 8:
            return self.focus_search()

    def focus_search(self, _e=None):
        self._exit_reading()
        self.search_entry.focus_set()
        self._search_placeholder(False)
        self.search_entry.selection_range(0, "end")
        return "break"

    def clear_search(self, _e=None):
        self.focus_search()
        self.search_var.set("")
        self.refresh_records()
        return "break"

    def _open_result(self, _e=None):
        if self._search_job is not None:
            self.refresh_records()
        if self._search_stop is not None:
            self._open_pending = True
            return "break"
        if self.selected:
            self.records_tree.canvas.focus_set()
            if self.search_query():
                for text in (self.sum_text, self.task_text):
                    matches = text.tag_nextrange("found", "1.0")
                    if matches:
                        self.detail_nb.select(text.master)
                        text.see(matches[0])
                        return "break"
                self._find_in_transcript(reveal=True)
                if self._tr_match:
                    self.detail_nb.select(self.tr_text.master)
        return "break"

    def _search_placeholder(self, show):
        # Подсказки — поверх пустого поля, в запрос и буфер обмена они не попадают.
        if show and not self.search_var.get():
            k = theme.ui_scale(self.root)
            self.search_hint.place(x=round(34 * k), rely=.5, anchor="w")
            self.search_key.place(x=-round(12 * k), relx=1, rely=.5, anchor="e")
        else:
            self.search_hint.place_forget()
            self.search_key.place_forget()

    def show_update_button(self, version):
        self.update_btn.config(text=f"⬆  Обновить до {version}")
        self.update_btn.pack(side="bottom", fill="x", before=self.records_tree, pady=(10, 0))

    def hide_update_button(self):
        self.update_btn.pack_forget()

    def search_query(self):
        return self.search_var.get().strip()

    def _on_search(self, *_):
        self._search_placeholder(self.root.focus_get() != self.search_entry)
        if self.search_var.get():
            self.clear_btn.pack(side="right", before=self.search_entry, padx=(6, 0))
        else:
            self.clear_btn.pack_forget()
        self._cancel_search()
        self._open_pending = False
        self._search_job = self.root.after(150 if self.search_query() else 0, self.refresh_records)

    def _cancel_search(self):
        if self._search_job is not None:
            self.root.after_cancel(self._search_job)
            self._search_job = None
        if self._search_stop is not None:
            self._search_stop.set()
            self._search_stop = None

    def _load_records(self, query):
        """Первое чтение и поиск — в фоне. У каждого запроса своя копия индекса."""
        stop = self._search_stop = threading.Event()
        cache = self._record_meta.copy()

        def finish(items, hits):
            # Могли уже стереть запрос или даже набрать его заново.
            if stop is not self._search_stop:
                return
            self._search_stop = None
            self._record_meta = cache
            pending, self._open_pending = self._open_pending, False
            self._show_records(items, query, hits)
            if pending:
                self._open_result()

        def worker():
            try:
                items = rec_mod.list_recordings(self.rec_folder, meta_cache=cache)
                hits = daily.search_hits(self.rec_folder, query, items=items, cancelled=stop.is_set) if query else None
            except Exception:
                self.log.exception("Ошибка чтения списка встреч")
                items, hits = [], {}
            if not stop.is_set():
                self._ui_calls.put((finish, (items, hits)))

        threading.Thread(target=worker, name="meeting-search", daemon=True).start()

    # ------------------------------------------------------------------
    # Список встреч
    # ------------------------------------------------------------------
    SHORT = {"done": "Итоги", "text": "Текст", "audio": "Аудио", "error": "Ошибка"}

    @staticmethod
    def busy_chip(state):
        if state.endswith("%"):
            return state.split()[-1]
        return {"готовлю итоги": "итоги…", "итоги в очереди": "очередь", "в очереди": "очередь",
                "ждёт конца встречи": "пауза"}.get(state, "модель" if state.startswith("модель") else "в работе")

    @staticmethod
    def _progress_text(st):
        s = st["state"]
        if s == "running":
            return f"расшифровка {int(st['progress'] * 100)}%"
        if s == "downloading":
            return f"модель {int(st.get('downloaded_mb') or 0)} МБ"
        if s in ("queued", "loading"):
            return "в очереди"
        if s == "paused":
            return "ждёт конца встречи"

    def meeting_state(self, item, queued=None):
        """(текст состояния, ключ состояния)."""
        wav = item["path"]
        st = getattr(self, "tq", None) and self.tq.status.get(str(wav))
        progress = st and self._progress_text(st)
        if progress:
            return progress, "busy"
        if self.analysis_source is not None and str(self.analysis_source) == str(wav):
            return "готовлю итоги", "busy"
        if queued is None:
            queued = {w for w, _ in self.summary_jobs}
        if wav in queued:
            return "итоги в очереди", "busy"
        if st and st["state"] == "error":
            return "ошибка", "error"
        if item["has_summary"]:
            return "итоги готовы", "done"
        if item["has_transcript"]:
            return "есть расшифровка", "text"
        return "только запись", "audio"

    def refresh_records(self, *, items=None):
        if not hasattr(self, "records_tree"):
            return
        self._cancel_search()
        query = self.search_query()
        if query:
            self.list_count.configure(text="Поиск…")
            self._load_records(query)
        else:
            if items is None:
                items = rec_mod.list_recordings(self.rec_folder, meta_cache=self._record_meta)
            self._show_records(items, "", None)

    def _show_records(self, items, query, hits):
        if self._short_recordings:
            items = [it for it in items if it["path"] not in self._short_recordings]
        rows = []
        words = self.privacy_words()
        queued = {w for w, _ in self.summary_jobs}
        for it in items:
            stem = it["path"].stem
            if hits is not None and stem not in hits:
                continue
            state, key = self.meeting_state(it, queued)
            chip = self.SHORT.get(key) or self.busy_chip(state)
            info = " · ".join(x for x in (clock(stem), dur_text(it.get("duration_sec"))) if x)
            if hits is not None and hits.get(stem, {}).get("snippet"):
                info = hits[stem]["snippet"]                 # где именно нашлось
            lock = "🔒 " if privacy.is_confidential(it, words) else ""
            short = re.sub(r"\s*·\s*\d{2}\.\d{2}\.\d{4}$", "", display_title(it))   # дата уже есть в заголовке дня
            rows.append({"day": day_label(stem), "iid": str(it["path"]), "title": lock + (short or meeting_title(it)),
                         "info": info, "chip": chip, "key": key})
        lst = self.records_tree
        lst.set_rows(rows)
        count = f"{len(rows)} из {len(items)}" if query else str(len(rows))
        if self.list_count.cget("text") != count:
            self.list_count.config(text=count)
        sel = str(self.selected) if self.selected is not None else None
        if sel is None or not lst.exists(sel):
            last = str(self.rec_folder / (str(self.settings.get("last_selected", "")) + ".wav"))
            sel = last if lst.exists(last) else (rows[0]["iid"] if rows else None)
            self.selected = Path(sel) if sel else None
        if sel:
            lst.select(sel)
        if self.read_btn.instate(["disabled"]) == bool(sel):
            self.read_btn.state(["!disabled"] if sel else ["disabled"])
        self.show_meeting(self.selected)

    def meeting_rows(self):
        return self.records_tree.rows()

    def _refresh_progress(self):
        """На каждом шаге меняются только метка и строка прогресса. Новые файлы
        и конечное состояние покажет _transcribed по уведомлению из очереди."""
        for iid, st in self.tq.status.items():
            state = self._progress_text(st)
            if not state:
                continue
            self.records_tree.set_progress(iid, self.busy_chip(state))
            if self.selected is not None and str(self.selected) == iid:
                self._fill_action(self.selected, state, "busy")

    def on_meeting_selected(self, iid=None):
        self._open_pending = False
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
            self._exit_reading()
            self._player_show(None, {})
            self.detail.pack_forget()
            if self.search_query():
                self.empty_title.config(text="Встречи не найдены")
                self.empty_hint.config(text="Проверьте написание или попробуйте меньше слов.")
                self.empty_action.config(text="Сбросить поиск")
            else:
                self.empty_title.config(text="Здесь появятся ваши встречи")
                self.empty_hint.config(text="Начните запись кнопкой «Записать» или добавьте готовый аудио- "
                                       "или видеофайл. Автоматическую запись можно настроить в разделе «Основные».")
                self.empty_action.config(text="Добавить файл")
            self.empty.pack(fill="both", expand=True)
            self._shown = None
            return
        self.empty.pack_forget()
        if not self.detail.winfo_ismapped():
            self.detail.pack(fill="both", expand=True)
        wav = Path(wav)
        summary_path = self.summary_path(wav)
        txt, tr_json = tr_mod.output_paths(wav)
        summary_version = rec_mod.file_signature(summary_path)
        tr_version = rec_mod.file_signature(tr_json)
        has_text = bool(tr_version and txt.exists())
        has_summary = bool(summary_version)
        has_audio = wav.exists()
        state, key = self.meeting_state({"path": wav, "has_summary": has_summary, "has_transcript": has_text})
        meta_version = rec_mod.file_signature(wav.with_suffix(".json"))
        signature = (str(wav), key, summary_version, tr_version, meta_version, has_audio, has_text)
        if not force and signature == getattr(self, "_shown", None):
            if key == "busy":
                self._fill_action(wav, state, key)
            if self.search_query() != self._highlighted_query:
                self._highlight_search()
            return
        self._shown = signature
        meta = rec_mod.display_meta(wav, self._record_meta, meta_version)
        stem = wav.stem
        self._full_title = display_title(meta)
        when = f"{day_label(stem)}, {clock(stem)}" if clock(stem) else stem
        parts = [when, dur_text(meta.get("duration_sec"))]
        if meta.get("meeting") and meta["meeting"] not in self._full_title:
            parts.append(meta["meeting"])
        if meta.get("audio_deleted") or not has_audio:
            parts.append("аудио удалено" if meta.get("audio_deleted") else "нет аудио")
        closed = privacy.is_confidential(meta, self.privacy_words())
        self.confidential.set(closed)
        if meta.get("metadata_error"):
            parts.append("🔒 Описание не читается: только локальная обработка")
        elif closed:
            parts.append("🔒 только локальная обработка")
        if meta.get("status") == "partial":
            parts.append("Запись с пропусками: " + "; ".join(meta.get("errors", [])))
        elif meta.get("status") == "failed":
            parts.append("Не получен звук")
        sent = self.cloud_log.services_for(stem)
        if sent:
            parts.append("☁ обработано в облаке: " + ", ".join(sent))
        self.d_meta.config(text=" · ".join(p for p in parts if p))
        self._full_desc = (meta.get("description") or "").strip()
        self._fit_heading()
        if self._full_desc:
            self.d_desc.grid()
        else:
            self.d_desc.grid_remove()
        self._player_show(wav if has_audio else None, meta)
        self.proto_btn.state(["!disabled"] if has_text or has_summary else ["disabled"])
        self._fill_more_menu(wav, has_text, has_summary, has_audio)
        self._fill_action(wav, state, key)
        result = read_json(summary_path) if has_summary else None
        tasks = [t for t in (result or {}).get("tasks") or [] if isinstance(t, dict)]
        transcript = read_json(tr_json) if tr_version else None
        segments = (transcript or {}).get("segments") or []
        self._render_topics((result or {}).get("topics") or [])
        self._prepare_transcript(segments, has_audio)
        self._task_targets = self._locate_tasks(wav, (summary_version, tr_version), tasks, segments)
        linked = list(zip(tasks, self._task_targets))
        self._render_summary(result, linked, key)
        self._render_tasks(linked, bool(result))
        self._highlight_search()
        # У каждого голоса десятки виджетов. Строим их только при открытии вкладки.
        self._voices_pending = wav
        self._show_voices()
        self.render_chat(confidential=closed, has_audio=has_audio)

    def _highlight_search(self):
        """Подсветить совпадения во всех документах встречи, не перезагружая их при вводе."""
        query = self._highlighted_query = self.search_query()
        patterns = self._search_patterns = list(dict.fromkeys(daily._patterns(query)))
        self._tr_match = self._search_window = None
        self._tr_search_pending = bool(patterns)
        for text in (self.sum_text, self.task_text, self.tr_text):
            text.tag_remove("found", "1.0", "end")
            if patterns:
                text.tag_raise("found")
                text.tag_raise("now_word")
                text.tag_raise("sel")
            if text is self.tr_text:
                if text.winfo_ismapped():
                    self._find_in_transcript()
            elif patterns:
                self._tag_matches(text, "1.0", "end")
                first = text.tag_nextrange("found", "1.0")
                if first:
                    text.see(first[0])

    def _find_in_transcript(self, *, reveal=False):
        """Ищем при открытии вкладки или по Enter, если в итогах и задачах совпадений нет."""
        self._ensure_transcript()
        if not self._tr_search_pending and not (reveal and self._tr_match):
            return
        text = self.tr_text
        if not self._tr_match:
            # Нужна только первая позиция. Все остальные подсвечиваем при прокрутке.
            for pat in self._search_patterns:
                match = text.search(pat, "1.0", stopindex=self._tr_match or "end", nocase=True)
                if match:
                    self._tr_match = match
        # До первого Map ширина текста — один пиксель. Иначе see() вхолостую
        # рассчитывает переносы по одному символу, а потом повторяет всё заново.
        self._tr_search_pending = bool(self._tr_match) and not text.winfo_ismapped()
        if self._tr_match and not self._tr_search_pending:
            text.see(self._tr_match)
            self._highlight_visible()

    def _tag_matches(self, text, start, end):
        for pat in self._search_patterns:
            # В tkinter.Text.search нет ключа -all. Один вызов Tk на все совпадения.
            matches = text.tk.call(text, "search", "-all", "-nocase", "--", pat, start, end)
            if matches:
                ranges = []
                for idx in matches:
                    ranges.extend((idx, f"{idx}+{len(pat) - 1}c wordend"))
                text.tag_add("found", *ranges)

    def _highlight_visible(self):
        """Переносим подсветку вместе с прокруткой, с запасом на несколько шагов колеса."""
        text = self.tr_text
        if not self._tr_match or not text.winfo_ismapped():
            return
        top = int(text.index("@0,0").split(".")[0])
        bottom = int(text.index(f"@0,{text.winfo_height()}").split(".")[0])
        if self._search_window and self._search_window[0] <= top and bottom < self._search_window[1]:
            return
        start, end = self._search_window = max(1, top - 20), bottom + 21
        text.tag_remove("found", "1.0", "end")
        self._tag_matches(text, f"{start}.0", f"{end}.0")

    @staticmethod
    def _mtime(path):
        try:
            return Path(path).stat().st_mtime_ns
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
            if self.action_text.cget("text") != text:
                self.action_text.config(text=text)
            if cmd:
                self._action_cmd = cmd
                if self.action_btn.cget("text") != label:
                    self.action_btn.config(text=label)
                if not self.action_btn.winfo_manager():
                    self.action_btn.pack(side="right")
            else:
                self.action_btn.pack_forget()
            if not self.action_bar.winfo_manager():
                self.action_bar.pack(fill="x", before=self.detail_nb, pady=(12, 0))
        else:
            self.action_bar.pack_forget()

    def _fill_more_menu(self, wav, has_text, has_summary, has_audio):
        m = self.more_menu
        m.delete(0, "end")
        m.add_command(label="Изменить название и описание…", accelerator="F2", command=lambda: self.edit_details(wav))
        if has_summary:
            m.add_command(label="Копировать итоги", command=lambda: self._copy_document(self.sum_text))
        if has_text:
            m.add_command(label="Копировать расшифровку", command=lambda: self._copy_document(self.tr_text))
        m.add_separator()
        if has_text:
            m.add_command(label="Подготовить итоги заново", command=lambda: self.request_summary(wav, rerun=True))
        if has_audio:
            m.add_command(label="Расшифровать заново", command=lambda: self.transcribe_files([wav], force=True))
        if has_text:
            m.add_command(label="Протокол в браузере", command=lambda: self.open_html_protocol(wav))
            m.add_command(label="Открыть расшифровку (TXT)", command=lambda: self.open_path(tr_mod.output_paths(wav)[0]))
        if has_summary:
            m.add_command(label="Сохранить задачи в CSV…", command=lambda: self.export_tasks(wav))
        if has_text and self.crm_configured():
            m.add_command(label="Отправить в CRM", command=lambda: self.crm_push(wav, manual=True))
        if has_text and self.settings.get("kanban_token"):
            m.add_command(label="Отправить в Канбан", command=lambda: self.kanban_push(wav, manual=True))
        if has_audio:
            m.add_command(label="Открыть аудио в другой программе", command=lambda: self.open_path(wav))
        m.add_command(label="Показать в папке", command=lambda: self.show_in_folder(wav))
        m.add_separator()
        m.add_command(label="Удалить встречу…", command=lambda: self.delete_meeting(wav))

    # ------------------------------------------------------------------
    # Содержимое вкладок
    # ------------------------------------------------------------------
    def _copy_document(self, widget):
        if widget is self.tr_text:
            self._ensure_transcript()
        body = widget.get("1.0", "end-1c").strip()
        if body:
            self.root.clipboard_clear()
            self.root.clipboard_append(body)

    @staticmethod
    def _write(text, chunks, icons=None):
        text.configure(state="normal", cursor="")
        text.delete("1.0", "end")
        old = [t for t in text.tag_names() if t.startswith("ref") and t[3:].isdigit()]
        if old:
            text.tag_delete(*old)
        # Tk принимает несколько пар «текст, теги» за один вызов insert.
        batch = []
        for chunk, tags in chunks:
            if icons and tags and tags[-1] in icons:
                if batch:
                    text.insert("end", *batch)
                    batch.clear()
                # Изображение исключается из копируемого текста и перекрашивается без его перезаписи.
                name = tags[-1]
                text.image_create("end", image=icons[name], name=name)
                text.tag_add(tags[0], name)
            batch.extend((chunk, tags))
        if batch:
            text.insert("end", *batch)
        text.configure(state="disabled")
        text.yview_moveto(0)

    def _locate_tasks(self, wav, version, tasks, segments):
        """Для повторного перехода достаточно координат цитат. Сами документы в кэше не нужны."""
        if not tasks or not segments:
            return [None] * len(tasks)
        cached, targets = self._source_cache.get(wav, (None, []))
        if cached != version:
            targets = [self._task_target(source, segments) for source in task_sources(tasks, segments)]
            self._source_cache[wav] = version, targets
            if len(self._source_cache) > 32:
                del self._source_cache[next(iter(self._source_cache))]
        return targets

    def _task_target(self, source, segments):
        if source is None:
            return None
        index, span = source
        start, end = self._segments[index]
        at = start
        if span and index in self._word_starts:
            # В склеенной реплике поручение бывает заметно позже её начала.
            # Без меток слов лучше захватить контекст, чем отрезать начало.
            cues = word_cues(segments[index]["text"], start, end, self._word_starts[index], estimate=False)
            at = next((t for t, a, b in cues if a <= span[0] < b), start)
        return index, span, at

    def _task_lines(self, tasks, summary=False):
        """Номер, поручение, исполнитель, срок и цитата ведут к одной и той же реплике."""
        kind = "bullet" if summary else "task"
        for i, (task, source) in enumerate(tasks, 1):
            link, stamp = (), ""
            if source is not None:
                _, span, at = source
                link = ("task_link", f"ref{i - 1}")
                stamp = "   ↗  " + ("" if span else "≈") + self._clock(at)
            yield f"{i}.\t", (kind, "marker") + link
            yield str(task.get("task") or "Без названия") + "\n", (("bullet", "assignment") if summary else ("task",)) + link
            for value, tags in task_details(task, stamp):
                yield value, tags + link
            if not summary and task.get("evidence"):
                yield f"«{task['evidence']}»\n", ("details",) + link

    def _render_summary(self, result, tasks, key):
        if not result:
            hint = {"busy": "Итоги появятся здесь, когда встреча будет обработана.",
                    "text": "Нажмите «Подготовить итоги» — резюме, решения и задачи появятся здесь.",
                    "audio": "Сначала встречу нужно расшифровать."}.get(key, "Итогов нет.")
            self._write(self.sum_text, [(hint, ("muted",))])
            return
        out = []

        def section(title, lines, icon):
            if not lines:
                return
            out.append((title + "\n", ("h" if out else "first_h", icon)))
            for line in lines:
                out.append(("•\t", ("bullet", "marker")))
                out.append((line + "\n", ("bullet",)))
        section("Резюме", [str(x) for x in result.get("summary") or []] or ["Резюме не сформировано."], "notes")
        section("Решения", [str(d.get("text", "")) for d in result.get("decisions") or []
                            if isinstance(d, dict)], "decision")
        if tasks:
            out.append(("Задачи\n", ("h", "tasks")))
            out.extend(self._task_lines(tasks, summary=True))
        section("Открытые вопросы", [str(q.get("question", "")) for q in result.get("open_questions") or []
                                      if isinstance(q, dict)], "question")
        section("Проверьте", [f"{u.get('text', '')} — {u.get('reason', '')}".strip(" —")
                              for u in result.get("uncertain_fragments") or [] if isinstance(u, dict)], "review")
        out.append(("Итоги составил ИИ. Сверьте важные детали с расшифровкой.", ("note", "info")))
        self._write(self.sum_text, out, self._section_images)

    def _render_tasks(self, tasks, has_summary):
        """Переносим длинные поручения и сроки по словам, как в итогах."""
        out = []
        if not tasks:
            hint = "В итогах этой встречи нет задач." if has_summary else "Задачи появятся после подготовки итогов."
            out.append((hint, ("muted",)))
        out.extend(self._task_lines(tasks))
        self._write(self.task_text, out)
        title = f"Задачи  {len(tasks)}" if tasks else "Задачи"
        if self.detail_nb.tab(self.tasks_tab, "text") != title:
            self.detail_nb.tab(self.tasks_tab, text=title)

    @staticmethod
    def _task_at(event):
        for tag in event.widget.tag_names(f"@{event.x},{event.y}"):
            if tag.startswith("ref") and tag[3:].isdigit():
                return int(tag[3:])

    def _open_task_source(self, event):
        ref = self._task_at(event)
        if ref is None or event.widget.tag_ranges("sel"):
            return
        index, span, at = self._task_targets[ref]
        if self.player is not None and self.player.playing:
            self._cancel_clip()
            self.player.pause()  # автопрокрутка не должна увести от выбранной задачи
            self._player_update()
        text = self.tr_text
        self._ensure_transcript()
        self.detail_nb.select(text.master)
        text.focus_set()
        text.tag_remove("sel", "1.0", "end")
        self._last_seg = index
        start, _ = self._segments[index]
        self._mark_segment(index, jump=True)
        self._task_jump = index, max(start, at - 0.2)  # небольшой запас до первой согласной
        if span:
            self._show_word(span)
            # До первого <Map> у вкладки высота в один пиксель. Ранний see()
            # сдвинет имя говорящего и время за верхний край.
            if text.winfo_ismapped():
                text.see("now_word.first")

    def _segment_at(self, index):
        if self._segments:
            line = int(self.tr_text.index(index).split(".")[0])
            i = int(self._segment_lines.searchsorted(line, side="right")) - 1
            if 0 <= i < len(self._segments):
                return i

    def _play_segment(self, event):
        self._last_seg = self._segment_at(f"@{event.x},{event.y}")
        if self._last_seg is not None and not self.tr_text.tag_ranges("sel"):
            self.tr_text.focus_set()
            if self._task_jump and self._task_jump[0] == self._last_seg:
                self.play_from(self._task_jump[1])
            else:
                self.play_from(self._segments[self._last_seg][0])

    def _transcript_menu(self, event):
        """Правая кнопка по расшифровке: исправить голос у выделенных реплик."""
        self._last_seg = self._segment_at(f"@{event.x},{event.y}")
        menu = tk.Menu(self.tr_text, tearoff=False)
        if self.tr_text.tag_ranges("sel"):
            menu.add_command(label="Копировать", command=lambda: self.tr_text.event_generate("<<Copy>>"))
        menu.add_command(label="Копировать расшифровку", command=lambda: self._copy_document(self.tr_text))
        if self.selected and self.selected.exists():
            menu.add_command(label="Исправить голос у выделенного…", command=self.fix_selected_voice)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
            menu.destroy()

    def _prepare_transcript(self, segs, has_audio):
        """Для итогов и задач нужны времена, а сам текст Tk — только при чтении или поиске."""
        self._transcript_pending = segs, has_audio
        self._segments = []
        self._word_starts = {}
        self._last_seg = self._now_seg = self._now_word = self._task_jump = None
        self._cues = []
        for i, s in enumerate(segs):
            start, end = float(s.get("start", 0)), float(s.get("end", 0))
            self._segments.append((start, end if end > start else start + .5))
            if s.get("word_starts"):
                self._word_starts[i] = s["word_starts"]
        if not self.tr_text.winfo_ismapped() and self.tr_text.compare("end-1c", ">", "1.0"):
            self._write(self.tr_text, [])

    def _render_topics(self, topics):
        children = self.topic_tree.get_children()
        if children:
            self.topic_tree.delete(*children)
        self.topic_items = []
        for item in topics:
            if not isinstance(item, dict):
                continue
            try:
                start, end = float(item["start"]), float(item["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if start < 0 or end <= start or not item.get("title"):
                continue
            self.topic_items.append(item)
            self.topic_tree.insert("", "end", iid=str(len(self.topic_items) - 1),
                                   values=(f"{self._clock(start)}–{self._clock(end)}",
                                           str(item["title"]), str(item.get("summary") or "")))
        if self.topic_items:
            self.topic_tree.selection_set("0")
            self._topic_selected()
            self.topic_play_btn.state(["!disabled"])
        else:
            self.topic_evidence.config(
                text="Если итоги старые, выберите ⋯ → «Подготовить итоги заново», чтобы построить карту тем.")
            self.topic_play_btn.state(["disabled"])

    def _topic_selected(self, _event=None):
        selected = self.topic_tree.selection()
        if not selected:
            return
        item = self.topic_items[int(selected[0])]
        evidence = item.get("evidence", "")
        self.topic_evidence.config(text=f"Фраза из расшифровки: «{evidence}»" if evidence else "")
        self.topic_play_btn.config(text=f"Слушать с {self._clock(item['start'])}")

    def _play_topic(self):
        selected = self.topic_tree.selection()
        if not selected or self.selected is None:
            return
        item = self.topic_items[int(selected[0])]
        self._ensure_transcript()
        self.detail_nb.select(self.tr_text.master)
        self.play_from(float(item["start"]))

    def _ensure_transcript(self):
        if self._transcript_pending is None:
            return
        segs, has_audio = self._transcript_pending
        self._transcript_pending = None
        text = self.tr_text
        if not segs:
            self.fix_bar.pack_forget()
            self._write(text, [("Расшифровки пока нет.", ("muted",))])
            return
        # Тысячи отдельных тегов замедляют даже поиск обычного текста в Tk.
        # Номера логических строк не зависят от шрифта, ширины и переноса слов.
        out, lines = [], [1]
        for s in segs:
            speaker, body = s.get("speaker", ""), s.get("text", "")
            out.append((tr_mod.stamp(s.get("start", 0)) + "\t", ("time",)))
            out.append((speaker + "\n", ("me" if speaker == tr_mod.SPEAKERS[0] else "they",)))
            out.append((body + "\n", ("speech",)))
            lines.append(lines[-1] + 2 + speaker.count("\n") + body.count("\n"))
        self._segment_lines = np.array(lines)
        # Поиск сразу за уже закончившимися репликами, даже если голоса пересекаются.
        self._ends = np.maximum.accumulate([end for _, end in self._segments])
        self._write(text, out)
        if has_audio:
            if not self.fix_bar.winfo_manager():
                self.fix_bar.pack(side="bottom", fill="x", before=text, pady=(6, 0))
            text.tag_add("playable", "1.0", "end-1c")
        else:
            self.fix_bar.pack_forget()

    # ------------------------------------------------------------------
    # Проигрыватель
    # ------------------------------------------------------------------
    @staticmethod
    def _clock(sec):
        sec = int(sec)
        return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"

    def _player_show(self, wav, meta):
        p = self.player
        if p is not None and p.path is not None and p.path != wav:
            self._cancel_clip()
            if self._p_job is not None:
                self.root.after_cancel(self._p_job)
                self._p_job = None
            p.stop()
            p.path = None
        if wav is None:
            self._p_drag = False
            self.pbar.grid_remove()
            return
        self.pbar.grid()
        if p is None or p.path != wav:
            dur = float(meta.get("duration_sec") or 0)
            self.p_scale.configure(to=max(dur, 1))
            self.p_scale.set(0)
            self.p_time.config(text=f"0:00 / {self._clock(dur)}", width=2 * len(self._clock(dur)) + 3)
            self.play_btn.config(text="▶")

    def _ensure_player(self, wav):
        if self.player is None:
            self.player = player_mod.Player()
            self.player.set_speed(self._play_speed)
        if self.player.path != wav:
            self.player.load(wav)
            self.p_scale.configure(to=self.player.duration or 1)
            self.p_time.configure(width=2 * len(self._clock(self.player.duration)) + 3)

    @staticmethod
    def _speed_label(speed):
        return f"{speed:g}×".replace(".", ",")

    def _set_speed(self, speed):
        if self.player is not None:
            try:
                self.player.set_speed(speed)
            except player_mod.PlayerError as e:
                self.player.set_speed(self._play_speed)
                self._player_failed(self.selected, e)
                return
        self._play_speed = speed
        self.speed_btn.config(text=self._speed_label(speed))
        self.p_scale.focus_set()

    def play_selected_record(self):
        wav = self.current()
        if wav is None:
            return
        if not wav.exists():
            messagebox.showinfo("Встреча", "Аудио этой встречи удалено по сроку хранения; текст сохранён.",
                                parent=self.root)
            return
        self.play_btn.focus_set()
        self._cancel_clip()
        try:
            self._ensure_player(wav)
            self.player.toggle()
        except Exception as e:
            self._player_failed(wav, e)
            return
        self._player_update()

    def _cancel_clip(self):
        if self._clip_job is not None:
            self.root.after_cancel(self._clip_job)
            self._clip_job = None

    def play_from(self, sec=None, *, play=True, fraction=None):
        wav = self.selected
        if wav is None or not wav.exists():
            return
        self._cancel_clip()
        try:
            self._ensure_player(wav)
            if fraction is not None:
                sec = self.player.duration * fraction
            self.player.seek(max(0.0, min(sec, self.player.duration)))
            if play and not self.player.playing:
                self.player.play()
        except Exception as e:
            self._player_failed(wav, e)
            return
        self._player_update()

    def _player_failed(self, wav, err):
        """Показать причину ошибки воспроизведения и сохранить её в журнале."""
        self.log.warning("player failed for %s: %s", wav.name, err)
        self._journal_note("Прослушивание не удалось", str(err)[:300], "user")
        self.play_btn.config(text="▶")
        self.last_event_text = "Звук не воспроизводится — подробности в журнале"
        self.refresh_status()
        messagebox.showwarning("Прослушивание", "Не удалось воспроизвести запись.\n\n" + str(err)
                               + "\n\nПроверьте, что динамики или наушники подключены и выбраны в Windows. "
                               "Если на компьютере Kaspersky — добавьте Meeting Hub в доверенные программы.",
                               parent=self.root)

    def _player_step(self, event):
        if self._p_drag or not self.pbar.winfo_ismapped() or event.state & 0x2000D:  # Shift, Ctrl, Alt
            return
        loaded = self.player is not None and self.player.path == self.selected
        if not loaded and event.widget not in (self.p_scale, self.play_btn):
            return
        pos = self.player.position if loaded else 0
        self.play_from(pos + (5 if event.keysym == "Right" else -5), play=False)
        return "break"

    def _player_scrub(self, event):
        # У TScale обычный щелчок сдвигает бегунок лишь на единицу и запускает автоповтор.
        if not self._p_drag:
            self.p_scale.focus_set()
            self._p_drag = True
        value = float(self.p_scale.get(event.x, event.y))
        self.p_scale.set(value)
        self.p_time.config(text=f"{self._clock(value)} / {self._clock(float(self.p_scale.cget('to')))}")
        return "break"

    def _player_seek_release(self, event):
        if self._p_drag:
            self._p_drag = False
            # До первой загрузки длительность из описания записи может быть неточной.
            value = float(self.p_scale.get(event.x, event.y))
            self.play_from(play=False, fraction=value / float(self.p_scale.cget("to")))
        return "break"

    def _player_update(self):
        if self._p_job is not None:
            self.root.after_cancel(self._p_job)
            self._p_job = None
        p = self.player
        if p is None:
            return
        pos = p.position
        playing = p.playing
        button = "❚❚" if playing else "▶"
        if self.play_btn.cget("text") != button:
            self.play_btn.config(text=button)
        if not self._p_drag:
            self.p_scale.set(pos)
            label = f"{self._clock(pos)} / {self._clock(p.duration)}"
            if self.p_time.cget("text") != label:
                self.p_time.config(text=label)
        visible = self.tr_text.winfo_ismapped()
        if visible or not playing:
            self._highlight_segment(pos if pos < p.duration else None)
        if playing:
            self._p_job = self.root.after(120 if visible else 200, self._player_update)

    def _show_playhead(self, _event):
        """При входе во вкладку немедленно показать уже звучащее слово."""
        self._find_in_transcript()
        p = self.player
        if p is not None and p.path == self.selected and p.playing:
            self._highlight_segment(p.position, reveal=True)
        elif getattr(self, "_now_seg", None) is not None:
            self.tr_text.see("now_word.first" if self._now_word else "now.first")
        self._highlight_visible()

    def _highlight_segment(self, pos, reveal=False):
        self._task_jump = None
        current = None
        if pos is not None and self._segments:
            self._ensure_transcript()
            first = self._ends.searchsorted(pos, side="right")
            for i in range(first, len(self._segments)):
                start, end = self._segments[i]
                if start > pos:
                    if reveal and current is None:
                        self.tr_text.see(f"{self._segment_lines[i]}.0")
                    break
                if pos < end:
                    current = i
        if current is None:
            self._mark_segment(None)
            return
        text = self.tr_text
        if current != self._now_seg or not self._cues:
            self._mark_segment(current)
            start, end = self._segments[current]
            body = text.get(self._speech_start, "now.last").rstrip()
            self._cues = word_cues(body, start, end, self._word_starts.get(current))
        word = next(((a, b) for t, a, b in reversed(self._cues) if t <= pos), None)
        if word != self._now_word:
            self._show_word(word)
            reveal = True
        if reveal and not text.tag_ranges("sel"):
            text.see("now_word.first" if word else "now.first")

    def _show_word(self, span):
        # Один движущийся тег на весь документ; выделение для копирования не трогаем.
        text = self.tr_text
        text.tag_remove("now_word", "1.0", "end")
        self._now_word = span
        if span:
            text.tag_add("now_word", *(f"{self._speech_start}+{i}c" for i in span))

    def _mark_segment(self, now, jump=False):
        text = self.tr_text
        if not jump and now == getattr(self, "_now_seg", None):
            return
        self._cues = []
        self._show_word(None)
        text.tag_remove("now", "1.0", "end")
        if now is not None:
            first, last = f"{self._segment_lines[now]}.0", f"{self._segment_lines[now + 1]}.0"
            self._speech_start = str(text.tag_nextrange("speech", first, last)[0])
            text.tag_add("now", first, last)
            if jump:
                text.yview(first)
            elif not text.tag_ranges("sel"):
                text.see(first)
        self._now_seg = now

    # ------------------------------------------------------------------
    # Действия со встречей
    # ------------------------------------------------------------------
    def current(self):
        if self.selected is None:
            messagebox.showinfo("Встречи", "Сначала выберите встречу в списке.", parent=self.root)
        return self.selected

    def open_protocol(self):
        wav = self.current()
        if wav is None:
            return
        if wav in self._protocol_jobs:
            self._protocol_jobs[wav]["open"] = True
            return
        path = report_mod.docx_path(wav)
        if not path.exists() or self._mtime(path) < max(self._mtime(self.summary_path(wav)),
                                                         self._mtime(tr_mod.output_paths(wav)[1]),
                                                         self._mtime(wav.with_suffix(".json"))):
            self.make_protocol(wav, open_after=True)
        else:
            self.open_path(path)

    def open_html_protocol(self, wav):
        path = report_mod.protocol_paths(wav)[0]
        if not path.exists():
            self.make_protocol(wav)
        if path.exists():
            self.open_path(path)

    def show_in_folder(self, wav):
        target = wav if wav.exists() else tr_mod.output_paths(wav)[0]
        try:
            import subprocess
            subprocess.Popen(["explorer", "/select,", str(target)])
        except OSError:
            self.open_path(self.rec_folder)

    def export_tasks(self, wav):
        result = read_json(self.summary_path(wav)) or {}
        p = filedialog.asksaveasfilename(parent=self.root, defaultextension=".csv",
                                         initialfile=f"Задачи {wav.stem}.csv", filetypes=[("CSV", "*.csv")])
        if not p:
            return
        with open(p, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["Задача", "Ответственный", "Срок", "Основание"])
            for t in result.get("tasks") or []:
                if isinstance(t, dict):
                    w.writerow([t.get("task", ""), t.get("owner", ""), t.get("deadline", ""), t.get("evidence", "")])
        self.last_event_text = "Задачи сохранены: " + Path(p).name
        self.refresh_status()

    def delete_meeting(self, wav):
        files = sorted(p for p in wav.parent.glob(wav.stem + ".*") if p.name.split(".")[0] == wav.stem)
        if not files:
            return
        if not messagebox.askyesno(
                "Удалить встречу",
                f"Удалить встречу «{self._full_title}» вместе с записью, расшифровкой и итогами?\n\n"
                f"Файлов: {len(files)}. Восстановить будет нельзя.", icon="warning", parent=self.root):
            return
        self._protocol_jobs.pop(wav, None)
        self._source_cache.pop(wav, None)
        # Пока было открыто подтверждение, мог закончиться фоновый протокол.
        files = sorted(p for p in wav.parent.glob(wav.stem + ".*") if p.name.split(".")[0] == wav.stem)
        tq = getattr(self, "tq", None)
        if tq is not None and str(wav) == tq.current:
            tq.cancel(wav)
        if self.player is not None and self.player.path == wav:
            self._player_show(None, {})
        failed = []
        for p in files:
            try:
                p.unlink()
            except OSError:
                failed.append(p.name)
        self._journal_note("Встреча удалена", wav.stem + (f"; не удалось: {', '.join(failed)}" if failed else ""),
                           "user")
        self.selected = None
        self.refresh_records()

    # ------------------------------------------------------------------
    # Свои файлы, название и описание
    # ------------------------------------------------------------------
    def add_files(self, paths=None):
        paths = list(paths or filedialog.askopenfilenames(
            parent=self.root, title="Добавить аудио или видео встречи", filetypes=importer.filetypes()))
        if not paths:
            return
        win = tk.Toplevel(self.root)
        win.title("Добавляю файл")
        win.transient(self.root)
        win.resizable(False, False)
        frm = ttk.Frame(win, padding=18)
        frm.pack(fill="both", expand=True)
        label = ttk.Label(frm, text="", width=56)
        label.pack(anchor="w")
        bar = ttk.Progressbar(frm, maximum=100, length=420)
        bar.pack(fill="x", pady=(10, 4))
        ttk.Label(frm, text="Из видео берётся только звук. Исходный файл не меняется.",
                  style="Small.TLabel").pack(anchor="w")
        stop = threading.Event()
        ttk.Button(frm, text="Отмена", command=stop.set).pack(anchor="e", pady=(10, 0))
        win.protocol("WM_DELETE_WINDOW", stop.set)
        results, errors = [], []

        def should_stop():
            if stop.is_set():
                raise importer.Cancelled()

        def ui(fn, *a):
            self._ui_calls.put((fn, a))

        def show(i, name, frac):
            try:
                label.config(text=f"Файл {i} из {len(paths)}: {name}")
                bar["value"] = int(frac * 100)
            except tk.TclError:
                pass

        def finish():
            try:
                win.destroy()
            except tk.TclError:
                pass
            for wav in results:
                self._journal_note("Файл добавлен", wav.name, "user", file=wav.name)
            if errors:
                messagebox.showwarning("Добавить файл", "\n".join(errors), parent=self.root)
            self.refresh_records()
            if results:
                self.records_tree.select(str(results[-1]), notify=True)
                if self.auto_transcribe.get():
                    self.transcribe_files(results)
                if len(results) == 1:
                    self.root.after(300, lambda: self.edit_details(results[0]))

        def worker():
            for i, src in enumerate(paths, 1):
                name = Path(src).name
                ui(show, i, name, 0.0)
                try:
                    wav = importer.import_file(src, self.rec_folder,
                                               progress=lambda f, i=i, n=name: ui(show, i, n, f),
                                               should_stop=should_stop)
                    results.append(wav)
                except importer.Cancelled:
                    break
                except importer.ImportFailed as e:
                    errors.append(f"{name}: {e}")
                except Exception as e:
                    self.log.exception("Файл не добавлен")
                    errors.append(f"{name}: {e}")
            ui(finish)

        threading.Thread(target=worker, daemon=True).start()

    def edit_details(self, wav):
        if not wav:
            return
        wav = Path(wav)
        meta = privacy.read_meta(wav)
        win = tk.Toplevel(self.root)
        win.title("Название и описание")
        win.transient(self.root)
        win.grab_set()
        frm = ttk.Frame(win, padding=18)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="Название").pack(anchor="w")
        title = tk.StringVar(value=meeting_title({"path": wav, **meta}))
        entry = ttk.Entry(frm, textvariable=title, width=60)
        entry.pack(fill="x", pady=(2, 10))
        ttk.Label(frm, text="Описание (необязательно): о чём встреча, участники, проект").pack(anchor="w")
        desc = tk.Text(frm, width=60, height=5, wrap="word", font=(theme.FONT, 10))
        desc.pack(fill="x", pady=(2, 0))
        desc.insert("1.0", meta.get("description") or "")
        ttk.Label(frm, text="Описание попадёт в протокол и подскажет программе, о чём встреча.",
                  style="Small.TLabel").pack(anchor="w", pady=(4, 0))

        def save():
            fields = {"title": title.get().strip(), "description": desc.get("1.0", "end").strip()}
            if fields["title"] != meeting_title({"path": wav, **meta}):
                fields["title_by_user"], fields["title_auto"] = True, False        # своё название ИИ не трогает
            if fields["description"] != (meta.get("description") or "").strip():
                fields["description_by_user"], fields["description_auto"] = True, False
            try:
                importer.write_meta(wav, fields)
            except (OSError, ValueError) as e:
                messagebox.showerror("Описание встречи", f"Не удалось сохранить описание: {e}", parent=win)
                return
            win.destroy()
            for ext in (".protocol.html", ".protocol.docx"):
                if wav.with_name(wav.stem + ext).exists():
                    self.make_protocol(wav)
                    break
            # Новое название может уже не подходить под фильтр поиска.
            self._shown = None
            self.refresh_records()

        row = ttk.Frame(frm)
        row.pack(fill="x", pady=(14, 0))
        ttk.Button(row, text="Сохранить", style="Accent.TButton", command=save).pack(side="right")
        ttk.Button(row, text="Отмена", command=win.destroy).pack(side="right", padx=(0, 8))
        win.bind("<Escape>", lambda _e: win.destroy())
        entry.focus_set()
        entry.select_range(0, "end")

    # ------------------------------------------------------------------
    # Статус вверху
    # ------------------------------------------------------------------
    def status_view(self):
        """(текст, вид пилюли) — что сейчас происходит, одной фразой."""
        st = self.detector.state
        if self.recorder is not None:
            sec = int(self.recorder.elapsed())
            return f"●  Запись {sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}", "rec"
        if st == COUNTDOWN:
            return "Начинается встреча…", "meet"
        if st == ASKING:
            return "Это встреча?", "busy"
        if st == ENDING:
            return "Встреча закончилась?", "busy"
        if st == IN_MEETING:
            return "Встреча · запись не идёт", "busy"
        if not self.auto_detect.get():
            return "Автообнаружение выключено", "off"
        return "Жду встречу", "ok"

    def work_view(self):
        """Что обрабатывается в фоне: расшифровка и итоги — каждое своё, с очередью. "" — ничего."""
        parts = []
        if self._saving_threads:
            parts.append("сохраняю запись")
        tq = getattr(self, "tq", None)
        if tq is not None:
            states = [st for st in tq.status.values()]
            queued = sum(1 for st in states if st["state"] in ("queued", "loading"))
            cur = next((st for st in states if st["state"] in ("running", "downloading", "paused")), None)
            if cur is not None:
                if cur["state"] == "downloading":
                    text = f"скачиваю модель {int(cur.get('downloaded_mb') or 0)} МБ"
                elif cur["state"] == "paused":
                    text = "расшифровка на паузе"
                else:
                    text = f"расшифровка {int(cur['progress'] * 100)}%"
                parts.append(text + (f" (ещё {queued})" if queued else ""))
            elif queued:
                parts.append(f"расшифровка: в очереди {queued}")
        if self.voice_busy():
            parts.append("определяю голоса")
        if self._protocol_jobs:
            parts.append("готовлю протокол")
        jobs = len(self.summary_jobs)
        if self.analysis_running:
            parts.append("итоги" + (f" (ещё {jobs})" if jobs else ""))
        elif jobs:
            parts.append(f"итоги: в очереди {jobs}" + (" — после встречи" if self.detector.blocks_analysis else ""))
        if not parts:
            return ""
        text = " · ".join(parts)
        return "⟳  " + text[0].upper() + text[1:]

    def select_working(self):
        """Щелчок по метке обработки — показать встречу, которая сейчас обрабатывается."""
        tq = getattr(self, "tq", None)
        target = self.analysis_source
        if tq is not None and tq.current:
            target = tq.current
        if target is None and self._protocol_jobs:
            target = next(iter(self._protocol_jobs))
        if target is not None and self.records_tree.exists(str(target)):
            self.selected = Path(target)
            self.records_tree.select(str(target))
            self.show_meeting(self.selected, force=True)

    def _fit_status(self, _e=None):
        """Если фоновой задаче тесно между статусом и кнопками, выводим её под ними."""
        width = self._header.winfo_width()
        if not self.reading:
            compact = width < round(660 * theme.ui_scale(self.root)) and self.status.winfo_reqwidth() > width / 3
            label = "Чтение" if compact else "Режим чтения"
            if self.read_btn.cget("text") != label:
                self.read_btn.configure(text=label)
        if not self.work.winfo_manager():
            return
        needed = sum(w.winfo_reqwidth() for w in self._header.winfo_children()) + 74  # поля и зазоры
        side = self.work.pack_info()["side"]
        if needed > width and side != "bottom":
            self.work.pack(side="bottom", anchor="w", before=self.settings_btn, padx=0)
        elif needed <= width and side != "left":
            self.work.pack(side="left", after=self.status, padx=(8, 0))

    def refresh_status(self):
        text, kind = self.status_view()
        bg, fg = self.pal["pill"][kind]
        work = self.work_view()
        try:
            self.status.set(text, bg, fg, outer=self.pal["bg"], dot=kind == "ok")
            if work:
                wb, wf = self.pal["pill"]["busy"]
                self.work.set(work, wb, wf, outer=self.pal["bg"])
                if not self.work.winfo_manager():
                    self.work.pack(side="left", padx=(8, 0))
            elif self.work.winfo_manager():
                self.work.pack_forget()
            label = "■  Остановить" if self.recorder is not None else "●  Записать"
            if self.rec_btn.cget("text") != label:
                self.rec_btn.config(text=label)
            self._fit_status()
            if self.recorder is not None:
                for var, value in ((self._mic_on, not self.recorder.mic_muted),
                                   (self._sys_on, not self.recorder.system_muted),
                                   (self._rec_private, self.recorder.confidential)):
                    if var.get() != value:
                        var.set(value)
                if not self._sources.winfo_manager():
                    self._sources.pack(anchor="w")
            elif self._sources.winfo_manager():
                self._sources.pack_forget()
            sub = self.last_event_text or ""
            if self.detector.in_meeting and getattr(self.detector, "active_reason", ""):
                sub = " · ".join(filter(None, (self.detector.active_reason, sub)))
            paused = self.recorder is not None and self.recorder.mic_muted
            if paused:
                if self.recorder.mic_wait is not None:
                    sub = "Голос не записывается. " + self._mic_wait_hint
                elif self.recorder.mic_hold:
                    sub = "Микрофон выключен до ручного включения в Meeting Hub."
                elif self.recorder.auto_unmute_mic:
                    sub = "Микрофон на паузе. Запись голоса возобновится при речи."
                elif self._muted_speech_asked:
                    sub = "Слышна речь. Включите «Микрофон», чтобы записать свой голос."
                else:
                    sub = "Микрофон выключен. Ваш голос не записывается."
            levels = self._update_levels()
            if levels:
                sub = levels + ("   ·   " + sub if sub else "")
            if sub:
                style = "Warning.Small.TLabel" if paused else "Small.TLabel"
                if self.substatus.cget("text") != sub or self.substatus.cget("style") != style:
                    self.substatus.config(text=sub, style=style)
                pad = 3 if self.recorder is not None else 0
                if not self.substatus.winfo_manager() or self._substatus_pad != pad:
                    self._substatus_pad = pad
                    self.substatus.pack(fill="x", side="bottom", pady=(pad, 0))
            elif self.substatus.winfo_manager():
                self.substatus.pack_forget()
            if sub or self.recorder is not None:
                if not self._activity.winfo_manager():
                    self._activity.pack(fill="x", after=self._header)
            elif self._activity.winfo_manager():
                self._activity.pack_forget()
            if self.tray is not None:
                tip = text.replace("●", "").strip() + ("\n" + work.replace("⟳", "").strip() if work else "")
                self.tray.update("Meeting Hub · " + tip)
                if self._tray_panel is not None:
                    self._tray_panel.refresh()
            self._sync_mic_reminder()
        except tk.TclError:
            pass
        self.check_recording_health()

    def _sync_mic_reminder(self):
        # В открытой панели уже есть оранжевая метка. Вне панели показываем её и в тихом режиме.
        area = None
        if not self._closing and self._tray_panel is None and self.recorder is not None and self.recorder.mic_muted:
            area = theme.work_area(self.root, (0, 0))  # основной монитор Windows с областью уведомлений
        if self._mic_reminder is not None and self._mic_reminder.area != area:
            self._mic_reminder.destroy()
            self._mic_reminder = None
        if area is None:
            return
        if self._mic_reminder is None:
            from ui_tray import MicReminder
            self._mic_reminder = MicReminder(self.root, area)
            self._mic_reminder.show()
        else:
            self._mic_reminder.place_near_clock()

    def _update_levels(self):
        """Показываем уровень у соответствующего источника. Проблемы — отдельной строкой."""
        if self.recorder is None:
            return ""
        h = self.recorder.health()
        parts = []
        for name, control in self._source_controls.items():
            info = h.get(name, {})
            level = 0
            if info.get("error"):
                parts.append(f"{control.cget('text')}: ошибка записи")
            elif not info.get("started"):
                parts.append(f"{control.cget('text')}: подключаю…")
            elif control.instate(["selected"]):
                level = max(0, min(5, round(info.get("level", 0.0) * 5)))
            image = self._level_images[level]
            if getattr(control, "_level_image", None) is not image:
                control.configure(image=image)
                control._level_image = image
        return "   ".join(parts)

    # ------------------------------------------------------------------
    # Настройки
    # ------------------------------------------------------------------
    KEEP_CHOICES = [("всегда", 0), ("7 дней", 7), ("14 дней", 14), ("30 дней", 30), ("90 дней", 90),
                    ("180 дней", 180), ("365 дней", 365)]

    def open_settings_dialog(self):
        if getattr(self, "settings_win", None) is not None and self.settings_win.winfo_exists():
            self.settings_win.lift()
            return
        win = self.settings_win = tk.Toplevel(self.root)
        win.title("Настройки")
        win.transient(self.root)
        win.geometry(theme.size(win, 740, 640))
        win.minsize(*(int(v) for v in theme.size(win, 680, 480).split("x")))
        s = self.settings
        nb = ttk.Notebook(win, style="Settings.TNotebook")
        nb.pack(fill="both", expand=True, padx=14, pady=(14, 0))

        canvases = {}

        def wheel(e):
            cv, f = canvases.get(nb.select(), (None, None))
            if cv is not None and f.winfo_reqheight() > cv.winfo_height():
                cv.yview_scroll(-1 if e.delta > 0 else 1, "units")
        win.bind("<MouseWheel>", wheel)

        def page(title):
            outer = ttk.Frame(nb)
            nb.add(outer, text=title)
            page_bg = ttk.Style(win).lookup("TFrame", "background") or self.pal["bg"]
            cv = tk.Canvas(outer, highlightthickness=0, bd=0, background=page_bg)
            cv.pack(side="left", fill="both", expand=True)
            widgets.auto_scroll(cv)
            f = ttk.Frame(cv, padding=16)
            wid = cv.create_window((0, 0), window=f, anchor="nw")
            def fit(_e=None):
                # Высоту определяет содержимое: она меняется и при смене шрифта без изменения окна.
                cv.itemconfigure(wid, width=cv.winfo_width())
                cv.configure(scrollregion=cv.bbox("all"))
            f.bind("<Configure>", fit)
            cv.bind("<Configure>", fit)

            canvases[str(outer)] = (cv, f)
            return f

        def hint(parent, text):
            ttk.Label(parent, text=text, style="Small.TLabel", wraplength=540, justify="left").pack(
                anchor="w", padx=(28, 0), pady=(0, 10))

        def heading(parent, text, top=0):
            ttk.Label(parent, text=text, font=(theme.FONT, 10, "bold")).pack(anchor="w", pady=(top, 6))

        # 1. Основные
        p = page("Основные")
        full = tk.BooleanVar(value=self.record_meetings.get() and self.auto_transcribe.get()
                             and self.auto_summary.get())
        ttk.Checkbutton(p, text="Делать всё автоматически", variable=full).pack(anchor="w")
        hint(p, "Каждая встреча записывается, расшифровывается на этом компьютере и превращается в итоги "
                "и протокол. Участников нужно предупреждать о записи.")
        detect = tk.BooleanVar(value=self.auto_detect.get())
        ttk.Checkbutton(p, text="Замечать встречи сами", variable=detect).pack(anchor="w")
        hint(p, "Встреча начинается, когда открыто окно встречи и оно использует микрофон. "
                "Без этого запись — только кнопкой «Записать».")
        auto = tk.BooleanVar(value=daily.autostart_enabled())
        cb = ttk.Checkbutton(p, text="Запускать вместе с Windows", variable=auto)
        cb.pack(anchor="w")
        if not daily.autostart_supported():
            cb.state(["disabled"])
        hint(p, "Программа стартует в фоне со значком у часов — иначе встречи не записываются, пока она закрыта.")
        tray_var = tk.BooleanVar(value=bool(s.get("close_to_tray", True)))
        cb2 = ttk.Checkbutton(p, text="Крестик окна сворачивает в значок у часов", variable=tray_var)
        cb2.pack(anchor="w")
        if self.tray is None:
            cb2.state(["disabled"])
        hint(p, "Выйти полностью — нажмите на значок у часов → «Выход».")
        d_on = tk.BooleanVar(value=bool(s.get("dictation_enabled", True)))
        ttk.Checkbutton(p, text="Голосовой ввод по сочетанию клавиш", variable=d_on).pack(anchor="w")
        drow = ttk.Frame(p); drow.pack(anchor="w", padx=(28, 0))
        ttk.Label(drow, text="Сочетание").pack(side="left")
        d_key = tk.StringVar(value=s.get("dictation_hotkey") or dictation.DEFAULT_HOTKEY)
        d_field = ttk.Entry(drow, textvariable=d_key, width=20, state="readonly")
        d_field.pack(side="left", padx=8)
        d_status = ttk.Label(drow, text=getattr(self, "dictation_status", "") or (
            "выключен" if not s.get("dictation_enabled", True) else ""), style="Small.TLabel")

        def capture():
            """Записать сочетание: пользователь просто нажимает клавиши, программа сама их определяет."""
            old = d_key.get()
            own = s.get("dictation_hotkey") or dictation.DEFAULT_HOTKEY
            hk = getattr(self, "hotkey", None)
            if hk is not None:                    # своё сочетание на время записи отпускаем, иначе его не поймать
                hk.stop()
                self.hotkey = None
            d_key.set("Нажмите сочетание…")
            d_status.config(text="Esc — отмена")
            d_field.focus_set()

            def done(combo=None, msg=""):
                win.unbind("<KeyPress>")
                d_key.set(combo or old)
                d_status.config(text=msg)
                self.setup_dictation()             # вернуть рабочее сочетание (новое заработает после «Сохранить»)

            def key(e):
                if e.keysym == "Escape":
                    done(None, "")
                    return "break"
                try:
                    combo = dictation.combo_from_event(e.state, e.keysym, dictation.supported(), e.keycode)
                except dictation.DictationError as err:
                    d_status.config(text=str(err))
                    return "break"
                if combo is None:
                    return "break"                 # нажат только Ctrl/Alt/Shift — ждём основную клавишу
                if combo != own and not dictation.is_free(combo):
                    d_status.config(text=f"{combo} уже занято другой программой — нажмите другое")
                    return "break"
                done(combo, "свободно ✓ — нажмите «Сохранить»" if combo != own else "текущее сочетание")
                return "break"
            win.bind("<KeyPress>", key)
        ttk.Button(drow, text="Записать сочетание", command=capture).pack(side="left")
        d_status.pack(side="left", padx=(8, 0))
        mrow = ttk.Frame(p); mrow.pack(anchor="w", padx=(28, 0), pady=(4, 0))
        ttk.Label(mrow, text="Текст").pack(side="left")
        d_mode = tk.StringVar(value=dictation.MODES.get(s.get("dictation_mode", dictation.DEFAULT_MODE),
                                                        dictation.MODES[dictation.DEFAULT_MODE]))
        ttk.Combobox(mrow, textvariable=d_mode, values=list(dictation.MODES.values()), state="readonly",
                     width=34).pack(side="left", padx=8)
        d_auto = tk.BooleanVar(value=bool(s.get("dictation_auto_phrases", True)))
        ttk.Checkbutton(p, text="Писать по ходу речи: текст появляется в поле во время диктовки, без ИИ-обработки",
                        variable=d_auto).pack(anchor="w", padx=(28, 0))
        hint(p, "Поставьте курсор в поле, нажмите сочетание и дождитесь «Говорите». Нажмите ещё раз, чтобы закончить. "
                "Пока видно «Дописываю…», оставьте курсор на месте. Для обработки ИИ снимите галочку выше. "
                "Если ввод прервался, выберите "
                "«Скопировать диктовку» в меню значка у часов.")
        d_warm = tk.BooleanVar(value=bool(s.get("dictation_prewarm")))
        ttk.Checkbutton(p, text="Держать модель в памяти для быстрого старта диктовки",
                        variable=d_warm).pack(anchor="w", padx=(28, 0))
        hint(p, "Без этой галочки модель загружается, когда вы начинаете говорить, и освобождает память "
                "через 10 минут простоя. Первые слова могут появиться на несколько секунд позже.")

        # Оформление меняется сразу, но в настройки попадает только при сохранении.
        saved_theme = s.get("theme") if s.get("theme") in theme.ORDER else "system"
        saved_size = self.pal["reading_size"]

        def preview_theme():
            self.apply_theme(appearance.mode.get(), appearance.text_size.get())
            appearance.restyle(self.pal)
            for canvas, _body in canvases.values():
                canvas.configure(bg=self.pal["bg"])

        appearance = self._appearance = widgets.Appearance(page("Оформление"), saved_theme, self.pal, preview_theme)
        appearance.pack(fill="x")

        def cancel_settings():
            if (appearance.mode.get(), appearance.text_size.get()) != (saved_theme, saved_size):
                self.apply_theme(saved_theme, saved_size)
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", cancel_settings)

        # 2. Звук
        p = page("Звук")
        heading(p, "Проверка записи")
        ttk.Label(p, style="Muted.TLabel", wraplength=560, justify="left", text=(
            "Пять секунд говорите в микрофон и включите любой звук на компьютере (видео, музыку). "
            "Программа покажет, слышны ли вы и собеседники.")).pack(anchor="w")
        self.test_btn = ttk.Button(p, text="Проверить запись", style="Accent.TButton", command=self.test_recording)
        self.test_btn.pack(anchor="w", pady=(8, 16))
        soften_mic = tk.BooleanVar(value=bool(s.get("soften_mic", True)))
        ttk.Checkbutton(p, text="Приглушать микрофон в паузах между фразами", variable=soften_mic).pack(anchor="w")
        hint(p, "Дыхание и фон в записи станут тише. Когда вы заговорите или снова включите микрофон "
                "в записи, громкость вернётся. Собеседники слышат вас как обычно.")
        a_mic = tk.BooleanVar(value=bool(s.get("auto_unmute_mic", True)))
        ttk.Checkbutton(p, text="Возобновлять запись микрофона при речи", variable=a_mic).pack(anchor="w")
        hint(p, "После паузы запись вернётся с начала фразы. Может сработать и на чужой голос рядом. "
                "В меню у часов можно поставить паузу до включения микрофона во встрече или в Meeting Hub.")
        q_meet = tk.BooleanVar(value=bool(s.get("quiet_during_meeting", True)))
        ttk.Checkbutton(p, text="Во время встречи не показывать всплывающие окна и уведомления", variable=q_meet).pack(
            anchor="w")
        hint(p, "Свои уведомления программа отложит до конца встречи, системные уведомления Windows "
                "от других программ будут отключены на время встречи и вернутся после неё.")
        w_snd = tk.BooleanVar(value=bool(s.get("mute_win_sounds", True)))
        ttk.Checkbutton(p, text="Отключать звуки Windows на время записи", variable=w_snd).pack(anchor="w")
        hint(p, "Сообщения и «дзынь» уведомлений Windows не попадут в запись. После записи звуки возвращаются. "
                "Включить их раньше можно в меню значка у часов. Звуки мессенджеров и браузера это не отключает.")
        m_apps = tk.BooleanVar(value=bool(s.get("mute_apps", True)))
        ttk.Checkbutton(p, text="Заглушать звуки мессенджеров и почты на время записи", variable=m_apps).pack(anchor="w")
        hint(p, "Звук у перечисленных программ выключается только на время записи (как в микшере громкости "
                "Windows) и потом возвращается. Программа встречи не затрагивается.")
        m_list = tk.StringVar(value=s.get("mute_apps_list", appmute.DEFAULT_LIST))
        ttk.Entry(p, textvariable=m_list, width=62).pack(anchor="w", padx=(28, 0))
        hint(p, "Имена программ через запятую (как в диспетчере задач).")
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
        quality = ttk.Combobox(grid, textvariable=model, values=list(tr_mod.MODELS), state="readonly", width=12)
        quality.grid(row=3, column=1, sticky="w", padx=10, pady=(12, 4))
        mhint = ttk.Label(grid, style="Small.TLabel", text=tr_mod.MODELS.get(model.get(), ""))
        mhint.grid(row=4, column=0, columnspan=2, sticky="w")
        quality.bind("<<ComboboxSelected>>", lambda e: mhint.config(text=tr_mod.MODELS.get(e.widget.get(), "")))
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
        ttk.Label(p, style="Small.TLabel", wraplength=540, justify="left",
                  text="Нажмите «Подключить», затем войдите в Google и разрешите чтение событий календаря.").pack(
                      anchor="w", padx=(28, 0), pady=(4, 10))
        calendar_state = ttk.Label(p, text="Подключено" if self.google_calendar.connected else "Не подключено",
                                   style="Small.TLabel")
        calendar_state.pack(anchor="w", padx=(28, 0), pady=(0, 6))
        calendar_row = ttk.Frame(p)
        calendar_row.pack(anchor="w", padx=(28, 0))
        ttk.Button(calendar_row, text="Подключить", command=lambda: self.connect_google_calendar(
            calendar_state)).pack(side="left")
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
        try:
            minutes = int(rec_mod.minutes_available(self.rec_folder, self.recorder.elapsed() if self.recorder else 0))
            hint(p, f"С учётом временных файлов места ещё примерно на {minutes // 60} ч {minutes % 60} мин записи.")
        except OSError:
            pass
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
            old_privacy = self.privacy_words(), self.cloud_chat_on()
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
            warm_changed = bool(d_warm.get()) != bool(s.get("dictation_prewarm"))
            s.update(dictation_enabled=bool(d_on.get()), dictation_hotkey=d_key.get().strip(),
                     dictation_auto_phrases=bool(d_auto.get()), dictation_prewarm=bool(d_warm.get()),
                     dictation_mode=next((k for k, v in dictation.MODES.items() if v == d_mode.get()),
                                         dictation.DEFAULT_MODE))
            s.update(theme=appearance.mode.get(), reading_size=appearance.text_size.get(),
                     close_to_tray=bool(tray_var.get()), check_updates=bool(upd.get()),
                     keep_audio_days=dict(self.KEEP_CHOICES)[keep.get()], whisper_model=model.get(), asr_engine=engines[engine.get()],
                     language=lang.get(), ollama_model=llm.get().strip() or self.default_llm,
                     record_meetings=self.record_meetings.get(), auto_transcribe=self.auto_transcribe.get(),
                     auto_summary=self.auto_summary.get(), auto_detect=self.auto_detect.get(),
                     auto_pause=self.auto_pause.get(), voices_enabled=bool(voices_on.get()),
                     giga_enabled=bool(g_on.get()), giga_code=g_code.get().strip(),
                     kanban_auto=bool(k_auto.get()), crm_auto=bool(c_auto.get()), **self._crm_product_choice(c_prod.get()),
                     mute_win_sounds=bool(w_snd.get()), quiet_during_meeting=bool(q_meet.get()),
                     soften_mic=soften_mic.get(), auto_unmute_mic=bool(a_mic.get()), mute_apps=bool(m_apps.get()),
                     mute_apps_list=m_list.get().strip() or appmute.DEFAULT_LIST, mute_apps_all=bool(m_all.get()),
                     privacy_mask=bool(p_mask.get()),
                     kanban_transcript=bool(k_text.get()), privacy_words=p_words.get().strip())
            for old_key in ("salute_enabled", "salute_key", "salute_scope", "salute_insecure"):
                s.pop(old_key, None)                      # SaluteSpeech из программы убран
            self.save_settings()
            if self.recorder is not None:
                self.recorder.soften_mic = s["soften_mic"]
                self.recorder.set_auto_unmute(s["auto_unmute_mic"])
            if old_privacy != (self.privacy_words(), self.cloud_chat_on()):
                self._shown = None
                self.refresh_records()
            if dict_changed:
                self.setup_dictation()
            if d_on.get() and (warm_changed or old[:3] != (model.get(), lang.get(), engines[engine.get()])):
                if not d_warm.get():
                    self._release_dictation_engine()
                elif not dict_changed:
                    self._warm_dictation_engine()
            if hasattr(self, "_apply_quiet_mode"):
                self._apply_quiet_mode()      # галочка могла включиться/выключиться прямо во время встречи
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

    def sync_system_theme(self):
        """Пока настройки открыты, учитываем предпросмотр вместо сохранённого выбора."""
        if not self.root.winfo_viewable():
            return
        picker = self._appearance
        if picker is not None and picker.winfo_exists():
            name = picker.update_system_label()
            if picker.mode.get() == "system" and self.pal["name"] != name:
                picker.system_btn.invoke()     # обновить и образец, и фон страниц настроек
        elif self.settings.get("theme") not in theme.ORDER:
            self.apply_theme("system")

    def apply_theme(self, mode, text_size=None):
        """Перекрасить открытые виджеты на месте, сохранив позицию чтения и выделение."""
        size = self.pal["reading_size"] if text_size is None else theme.reading_size(text_size)
        name = theme.resolve(mode)
        if name != self.pal["name"]:
            self.pal = theme.apply(self.root, name, size)
            self.status.restyle(self.pal)
            self.work.restyle(self.pal)
            self._level_images = widgets.level_images(self.root, self.pal)
            self.records_tree.set_pal(self.pal)
            self._fit_heading()
            self._set_meeting_images()
            self._fit_tabs()
            for text in (self.sum_text, self.chat_log):
                for section in text.image_names():
                    text.image_configure(section, image=self._section_images[section])
            self.voices_canvas.configure(bg=self.pal["bg"])
            self.action_bar.configure(bg=self.pal["select"])
            self.action_text.configure(bg=self.pal["select"], fg=self.pal["select_fg"], font=(theme.FONT, 10))
            self.refresh_status()
        elif size != self.pal["reading_size"]:
            self.pal["reading_size"] = size
        else:
            return
        for text in (self.sum_text, self.task_text, self.tr_text):
            theme.text_style(text, self.pal, paper=True)
        self.chat_restyle()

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
