"""Вкладка «Спросить ИИ»: вопросы по выбранной встрече (или по всем) к локальной Ollama."""
import json
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import chat
import privacy
import theme
import transcriber as tr_mod
import widgets


class ChatUI:
    EXAMPLES = ("О чём договорились?", "Кто за что отвечает и какие сроки?", "Какие вопросы остались открытыми?")

    def _chat_panel(self, parent):
        # Сначала резервируем место под ввод: при крупном тексте прокручивается только история.
        controls = ttk.Frame(parent)
        controls.pack(side="bottom", fill="x")
        paper = ttk.Frame(parent, style="Paper.TFrame", padding=8)
        paper.pack(fill="both", expand=True)
        return widgets.document(paper, self.pal), controls

    def build_chat_tab(self, nb):
        self.chat_tab = ttk.Frame(nb, padding=(0, 8, 0, 0))
        nb.add(self.chat_tab, text="Спросить ИИ")
        self.chat_histories = {}
        self.chat_busy = False
        self.chat_cancel = threading.Event()
        self.chat_log, controls = self._chat_panel(self.chat_tab)
        row = ttk.Frame(controls)
        row.pack(fill="x", pady=(6, 0))
        self.chat_var = tk.StringVar()
        self.chat_entry = ttk.Entry(row, textvariable=self.chat_var, width=4)
        self.chat_entry.pack(side="left", fill="x", expand=True)
        self.chat_entry.bind("<Return>", lambda _e: self.chat_send())
        self.chat_btn = ttk.Button(row, text="Спросить", style="Accent.TButton", command=self.chat_send)
        self.chat_btn.pack(side="left", padx=(6, 0))
        ttk.Button(row, text="Очистить", style="Tool.TButton", width=0, command=self.chat_clear).pack(side="left", padx=(6, 0))
        for i, question in enumerate(self.EXAMPLES):
            self.chat_log.tag_bind(f"example{i}", "<ButtonRelease-1>", lambda _e, q=question: self._use_example(q))
            self.chat_log.tag_bind(f"example{i}", "<Enter>", lambda _e, n=i: self._example_hover(n))
            self.chat_log.tag_bind(f"example{i}", "<Leave>", lambda _e: self._example_hover(None))
        self.chat_game = ttk.Button(controls, text="Игра «Кто говорит?»", style="Tool.TButton",
                                    command=lambda: self.voice_game(self.selected))
        self.chat_note = ttk.Label(controls, style="Small.TLabel", wraplength=560, justify="left",
                                    text=self.chat_note_text())
        self.chat_note.pack(anchor="w", pady=(4, 0))
        controls.bind("<Configure>", lambda e: self.chat_note.configure(wraplength=max(200, e.width - 6)))
        self.render_chat()

    def _example_hover(self, index):
        self.chat_log.configure(cursor="hand2" if index is not None else "")
        self.chat_log.tag_remove("hover_example", "1.0", "end")
        if index is not None:
            self.chat_log.tag_add("hover_example", *self.chat_log.tag_ranges(f"example{index}"))

    def _use_example(self, question):
        """Это заготовка вопроса: не отправляем её и не затираем написанное пользователем."""
        if self.chat_log.tag_ranges("sel"):
            return
        draft = self.chat_var.get().strip()
        if draft and draft not in self.EXAMPLES:
            question = draft + " " + question
        self.chat_var.set(question)
        self.chat_entry.focus_set()
        self.chat_entry.icursor("end")
        self.chat_entry.xview_moveto(1)

    def chat_restyle(self):
        theme.text_style(self.chat_log, self.pal, paper=True)
        if getattr(self, "all_chat_log", None) is not None and self.all_chat_log.winfo_exists():
            theme.text_style(self.all_chat_log, self.pal, paper=True)

    # ---- журнал
    def _chat_key(self, *, confidential=None):
        sel = getattr(self, "selected", None)
        cloud = bool(sel and self.cloud_chat_on())
        if cloud and (self.is_confidential(sel) if confidential is None else confidential):
            cloud = False
        return (str(sel) if sel is not None else "", cloud)

    def _chat_write(self, text, tag=None):
        self.chat_log.config(state="normal")
        self.chat_log.insert("end", text, tag or ())
        self.chat_log.see("end")
        self.chat_log.config(state="disabled")

    def render_chat(self, *, confidential=None, has_audio=None):
        """Показать диалог выбранной встречи (вызывается при смене встречи)."""
        if not hasattr(self, "chat_log"):
            return
        # Карточка уже прочитала описание. Перед отправкой chat_send проверит его заново.
        key = self._chat_key(confidential=confidential)
        if self.chat_busy and self._chat_shown == key:
            return                                     # идёт ответ — не стираем его на полуслове
        self._chat_shown = key
        if has_audio is None:
            has_audio = getattr(self, "selected", None) and self.selected.exists()
        if has_audio:
            self.chat_game.pack(anchor="w", before=self.chat_note, pady=(6, 0))
        else:
            self.chat_game.pack_forget()
        if hasattr(self, "chat_note"):
            self.chat_note.config(text=self.chat_note_text())
        hist = self.chat_histories.get(key, [])
        chunks = []
        if not hist:
            chunks.append(("Спросить о встрече\n", ("first_h", "spark")))
            chunks.append(("Выберите вопрос или напишите свой.\n", ("hint",)))
            for i, question in enumerate(self.EXAMPLES):
                chunks.append(("→\t" + question + "\n", ("example", f"example{i}")))
        for m in hist:
            chunks.append(("Вы: ", ("me",)) if m["role"] == "user" else ("ИИ: ", ("ai",)))
            chunks.append((m["content"] + "\n\n", ()))
        self._write(self.chat_log, chunks, self._section_images)
        if hist:
            self.chat_log.see("end")

    def chat_clear(self):
        self.chat_histories.pop(self._chat_key(), None)
        self.render_chat()

    # ---- вопрос
    def _chat_context(self, wav, question):
        if wav is None:
            return ""
        wav = Path(wav)
        meta, result, text = privacy.read_meta(wav), {}, ""
        try:
            result = json.loads(self.summary_path(wav).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        try:
            text = tr_mod.output_paths(wav)[0].read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            pass
        limit = chat.CLOUD_CONTEXT_CHARS if self.cloud_chat_on() and not self.is_confidential(wav) \
            else chat.MAX_CONTEXT_CHARS
        return chat.build_context(meta.get("title") or result.get("title"), meta.get("description"),
                                  chat.summary_text(result), text, question, limit=limit)

    def chat_note_text(self):
        who = ("Отвечает GigaChat (текст проходит маскирование личных данных); конфиденциальные встречи — "
               "только локальная модель." if self.cloud_chat_on() else "Отвечает локальная модель на этом компьютере.")
        return who + " Модель может ошибаться — важное проверяйте по расшифровке."

    def cloud_chat_on(self):
        return bool(self.settings.get("giga_enabled") and self.giga_pass_available())

    def chat_send(self):
        question = self.chat_var.get().strip()
        if not question or self.chat_busy:
            return
        wav = self.selected
        key = self._chat_key()
        if key != self._chat_shown:
            self.render_chat()
        context = self._chat_context(wav, question)
        if not context.strip():
            self._chat_write("В этой встрече пока нет ни расшифровки, ни итогов — спрашивать не о чем.\n", "hint")
            return
        hist = self.chat_histories.setdefault(key, [])
        messages = chat.build_messages(context, hist, question)
        if not hist:
            self._write(self.chat_log, [])
        hist.append({"role": "user", "content": question})
        self.chat_var.set("")
        self._chat_write("Вы: ", "me")
        self._chat_write(question + "\n\n")
        self._chat_write("ИИ: ", "ai")
        self.chat_busy = True
        self.chat_btn.config(state="disabled")
        self.chat_cancel.clear()
        model = self.settings.get("ollama_model") or self.default_llm
        put = self._ui_calls.put

        def work():
            answer, error = "", ""
            try:
                router = self.llm_router(model)
                answer = router.stream(
                    messages, lambda t: put((self._chat_piece, (key, t))), self.chat_cancel,
                    meeting=Path(wav).stem if wav else None,
                    local_only=not key[1] or self.is_confidential(wav))
                if "запасной" in router.name:
                    put((self._chat_piece, (key, "\n(GigaChat недоступен — ответила локальная модель)")))
            except Exception as e:
                error = str(e)
            put((self._chat_done, (key, answer, error)))
        threading.Thread(target=work, name="ai-chat", daemon=True).start()

    def _chat_piece(self, key, text):
        # Приходят десятки фрагментов в секунду. Сравниваем с открытым диалогом,
        # не открывая файл описания заново для каждого фрагмента.
        if key == self._chat_shown:
            self._chat_write(text)

    def _chat_done(self, key, answer, error):
        self.chat_busy = False
        self.chat_btn.config(state="normal")
        hist = self.chat_histories.setdefault(key, [])
        if error:
            hint = ("Не удалось связаться с локальной моделью. Откройте ⚙ → «Расшифровка и итоги» → "
                    f"«Установить ИИ…». Подробности: {error[:150]}")
            if key == self._chat_shown:
                self._chat_write(hint + "\n\n", "hint")
            if hist and hist[-1]["role"] == "user":
                hist.pop()
            return
        hist.append({"role": "assistant", "content": answer.strip() or "(пустой ответ)"})
        if key == self._chat_shown:
            self._chat_write("\n\n")


    # ---- отдельный чат по всем встречам
    def open_all_chat(self):
        old = getattr(self, "all_chat_win", None)
        if old is not None and old.winfo_exists():
            old.lift()
            return
        win = self.all_chat_win = tk.Toplevel(self.root)
        win.title("Чат по всем встречам")
        win.geometry(theme.size(win, 720, 560))
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        self.all_chat_log, controls = self._chat_panel(frame)
        log = self.all_chat_log
        row = ttk.Frame(controls)
        row.pack(fill="x", pady=(8, 0))
        var = tk.StringVar()
        entry = ttk.Entry(row, textvariable=var)
        entry.pack(side="left", fill="x", expand=True)
        btn = ttk.Button(row, text="Спросить", style="Accent.TButton")
        btn.pack(side="left", padx=(6, 0))
        note = ("Отвечает по итогам всех встреч. "
                + ("Конфиденциальные встречи не используются. " if self.cloud_chat_on() else "")
                + "Модель может ошибаться — важное проверяйте.")
        ttk.Label(controls, text=note, style="Small.TLabel", wraplength=680, justify="left").pack(anchor="w", pady=(6, 0))
        state = {"busy": False, "hist": []}

        def write(text, tag=None):
            if not log.winfo_exists():
                return
            log.config(state="normal")
            log.insert("end", text, tag or ())
            log.see("end")
            log.config(state="disabled")

        write("Спросите, например: «Что решили по бюджету?», «Какие у меня задачи на этой неделе?»\n", "hint")
        log.config(state="disabled")
        cancel = threading.Event()
        put = self._ui_calls.put

        def done(answer, error):
            state["busy"] = False
            if btn.winfo_exists():
                btn.config(state="normal")
            if error:
                write("Не удалось получить ответ: " + error[:150] + "\n\n", "hint")
                if state["hist"] and state["hist"][-1]["role"] == "user":
                    state["hist"].pop()
                return
            state["hist"].append({"role": "assistant", "content": answer.strip() or "(пустой ответ)"})
            write("\n\n")

        def send(_e=None):
            question = var.get().strip()
            if not question or state["busy"]:
                return
            cloud = self.cloud_chat_on()
            skip = privacy.confidential_stems(self.rec_folder, self.privacy_words()) if cloud else set()
            scope = (cloud, frozenset(skip))
            if state.get("scope") != scope:
                state.update(scope=scope, hist=[])  # прошлые ответы могли содержать закрытые встречи
            limit = chat.CLOUD_CONTEXT_CHARS if cloud else chat.MAX_CONTEXT_CHARS
            context = chat.all_meetings_context(self.rec_folder, question, limit=limit, skip=skip)
            if not context.strip():
                write("Подходящих итогов встреч не нашлось.\n", "hint")
                return
            messages = chat.build_messages(context, state["hist"], question)
            state["hist"].append({"role": "user", "content": question})
            var.set("")
            write("Вы: ", "me")
            write(question + "\n\n")
            write("ИИ: ", "ai")
            state["busy"] = True
            btn.config(state="disabled")
            cancel.clear()
            model = self.settings.get("ollama_model") or self.default_llm

            def work():
                answer, error = "", ""
                try:
                    router = self.llm_router(model)
                    answer = router.stream(
                        messages, lambda t: put((write, (t,))), cancel, meeting="все встречи",
                        local_only=not cloud or bool(privacy.confidential_stems(self.rec_folder, self.privacy_words()) - skip))
                    if "запасной" in router.name:
                        put((write, ("\n(GigaChat недоступен — ответила локальная модель)",)))
                except Exception as e:
                    error = str(e)
                put((done, (answer, error)))
            threading.Thread(target=work, name="ai-chat-all", daemon=True).start()

        btn.config(command=send)
        entry.bind("<Return>", send)
        win.bind("<Destroy>", lambda e: cancel.set() if e.widget is win else None)
        entry.focus_set()
