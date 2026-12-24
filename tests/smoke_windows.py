# -*- coding: utf-8 -*-
"""Дымовой тест на настоящей Windows (GitHub Actions, windows-latest).

Проверяет, что вызовы Windows API (окна, реестр микрофона) работают на этой версии Python,
а интерфейс собирается, проходит несколько циклов опроса, показывает все виды
всплывающих окон и корректно закрывается. Реальную встречу он не заменяет.
"""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def check_signals():
    import win_signals
    obs = win_signals.observe()
    print(f"windows: {len(obs.windows)}; mic: {obs.mic!r}; error: {obs.mic_error!r}")
    assert isinstance(obs.windows, list)
    assert isinstance(obs.mic, set), f"микрофон не проверяется: {obs.mic_error}"
    start = time.perf_counter()
    for _ in range(20):
        win_signals.observe()
    per_tick = (time.perf_counter() - start) / 20 * 1000
    print(f"::notice title=signals::windows={len(obs.windows)} mic={obs.mic!r} error={obs.mic_error!r} "
          f"observe={per_tick:.1f} ms")
    assert per_tick < 500, "опрос слишком медленный"


def check_real_audio():
    """Есть ли на этой машине звуковые устройства: на раннере GitHub их обычно нет — только сообщаем."""
    import recorder
    ok, why = recorder.available()
    detail = why
    if ok:
        try:
            import soundcard as sc
            detail = f"mic={sc.default_microphone()!r} speaker={sc.default_speaker()!r}"
        except Exception as e:
            detail = f"нет устройств: {e}"
    try:
        import soundcard, importlib.metadata as md
        src = Path(soundcard.__file__).with_name("mediafoundation.py").read_text(encoding="utf-8")
        detail += (f"; soundcard {md.version('soundcard')}, numpy {md.version('numpy')}"
                   f"; fromstring={'fromstring' in src} CoInitialize={'CoInitialize' in src}")
    except Exception as e:
        detail += f"; версия: {e}"
    print(f"::notice title=audio::soundcard available={ok}; {detail}")
    assert ok, why


def check_com_threads():
    """Воспроизводим ошибку v5.1 и проверяем исправление.

    Главный поток с Tk работает в STA; поток без своей инициализации COM не может
    обратиться к звуковым устройствам. Поток с SoundcardBackend.thread_enter() — может.
    """
    import threading
    import tkinter as tk
    import recorder
    root = tk.Tk()
    root.withdraw()
    try:
        import soundcard as sc
        out = {}

        def probe(key, init):
            token = recorder.SoundcardBackend.thread_enter() if init else None
            try:
                sc.all_microphones(include_loopback=True)
                out[key] = "ok"
            except Exception as e:
                out[key] = recorder.describe_error(e)
            finally:
                recorder.SoundcardBackend.thread_exit(token)

        for key, init in (("без COM", False), ("с COM", True)):
            th = threading.Thread(target=probe, args=(key, init))
            th.start()
            th.join(10)
        real = recorder.self_test(1.0)
        print(f"::notice title=com::{out}; self_test={ {k: v['error'] for k, v in real.items()} }")
        assert out.get("с COM") == "ok", out
        for info in real.values():
            assert "0x800401f0" not in info["error"].lower(), real
    finally:
        root.destroy()


COM_ORDER_PROBE = r"""
import sys, threading, tkinter as tk
sys.path.insert(0, sys.argv[1])
root = tk.Tk(); root.withdraw()
import recorder
recorder.SoundcardBackend()          # как в приложении: soundcard импортируется после Tk
import soundcard as sc
out = {}
def probe(key, init):
    token = recorder.SoundcardBackend.thread_enter() if init else None
    try:
        sc.all_microphones(include_loopback=True); out[key] = "ok"
    except Exception as e:
        out[key] = recorder.describe_error(e)
    finally:
        recorder.SoundcardBackend.thread_exit(token)
for key, init in (("без COM", False), ("с COM", True)):
    th = threading.Thread(target=probe, args=(key, init)); th.start(); th.join(10)
print(repr(out))
"""


def check_com_order():
    """Порядок как в приложении (Tk → soundcard) в отдельном процессе."""
    import subprocess
    res = subprocess.run([sys.executable, "-c", COM_ORDER_PROBE, str(ROOT)], capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=60,
                         env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    out = (res.stdout.strip().splitlines() or [""])[-1]
    print(f"::notice title=com-order::rc={res.returncode} {out} {res.stderr.strip()[-300:]}")
    assert "'с COM': 'ok'" in out, out


def tk_vars(root):
    """Переменные закрытых диалогов должны исчезать сразу, до сборки мусора в потоке записи."""
    return {str(name) for name in root.tk.call("info", "globals", "PY_VAR*")}


def check_appearance(app):
    """Реальные нажатия в настройках: предпросмотр не должен заново открывать встречу."""
    from tkinter import ttk, font
    from unittest.mock import patch
    import theme
    import widgets

    def children(parent):
        for child in parent.winfo_children():
            yield child
            yield from children(child)

    def open_picker():
        app.open_settings_dialog()
        controls = list(children(app.settings_win))
        nb = next(w for w in controls if isinstance(w, ttk.Notebook))
        nb.select(next(t for t in nb.tabs() if nb.tab(t, "text") == "Оформление"))
        app.root.update()
        return next(w for w in controls if isinstance(w, widgets.Appearance))

    def press(label):
        next(w for w in children(app.settings_win) if isinstance(w, (ttk.Button, ttk.Radiobutton))
             and w.cget("text") == label).invoke()
        app.root.update()

    original = app.pal["name"], app.pal["reading_size"]
    text = app.tr_text
    app.detail_nb.select(text.master)
    app.root.update()
    app._write(text, [("Текст реплики\n" * 100, ())])
    existing = tk_vars(app.root)
    picker = open_picker()
    app.settings_win.geometry(theme.size(app.root, 680, 480))
    labels = [w for w in children(picker) if isinstance(w, ttk.Radiobutton) and w.cget("value") in theme.ORDER]
    assert len(labels) == len(theme.ORDER)
    text.yview("40.0")
    text.tag_add("sel", "41.0", "41.5")
    app.root.update()
    start = text.index("@0,0")
    assert start != "1.0"
    assert picker.mode.get() == "system" and original[0] == theme.resolve("system")
    with patch.object(theme, "windows_dark", return_value=True) as dark:
        app.sync_system_theme()
        app.root.update()
        assert app.pal["name"] == "graphite" and "Графит" in picker.system_btn.cget("text")
        assert picker.sample.cget("bg") == theme.THEMES["graphite"]["surface"]
        press("Графит")    # тот же цвет, но теперь задан явно
        dark.return_value = False
        app.sync_system_theme()
        assert app.pal["name"] == "graphite" and "Офис" in picker.system_btn.cget("text")
        picker.system_btn.invoke()
        app.root.update()
        assert app.pal["name"] == "office"
        assert text.index("@0,0") == start and text.get("sel.first", "sel.last") == "Текст"
    for mode in theme.ORDER:
        picker.tiles[mode].event_generate("<Button-1>", x=10, y=10)
        app.root.update()
        assert app.pal["name"] == mode and picker.mode.get() == mode
        assert all(w.winfo_width() >= w.winfo_reqwidth() for w in labels), mode
        assert app.detail_nb.select() == str(text.master) and text.index("@0,0") == start
        assert text.get("sel.first", "sel.last") == "Текст"
    press("Крупный")
    assert font.Font(font=text.cget("font")).actual("size") == 13
    assert app.settings.get("theme", "system") == "system" and "reading_size" not in app.settings
    press("Отмена")
    assert not tk_vars(app.root) - existing, "После отмены остались переменные настроек"
    assert (app.pal["name"], app.pal["reading_size"]) == original
    assert text.index("@0,0") == start and text.get("sel.first", "sel.last") == "Текст"
    with patch.object(theme, "windows_dark", return_value=original[0] == "office"):
        app.sync_system_theme()
        app.root.update()
        assert app.pal["name"] != original[0] and app.pal["name"] == theme.resolve("system")
        assert text.index("@0,0") == start and text.get("sel.first", "sel.last") == "Текст"
    open_picker()
    press("Офис")
    press("Компактный")
    soften = next(w for w in children(app.settings_win) if isinstance(w, ttk.Checkbutton)
                  and w.cget("text").startswith("Приглушать микрофон"))
    assert soften.instate(["selected"])
    soften.invoke()
    warm = next(w for w in children(app.settings_win) if isinstance(w, ttk.Checkbutton)
                and w.cget("text").startswith("Держать модель"))
    assert not warm.instate(["selected"])
    warm.invoke()
    press("Сохранить")
    assert not tk_vars(app.root) - existing, "После сохранения остались переменные настроек"
    saved = app.load_settings()
    assert saved["theme"] == "office" and saved["reading_size"] == 10
    assert saved["soften_mic"] is False
    assert saved["dictation_prewarm"] is True
    with patch.object(theme, "windows_dark", return_value=True):
        app.sync_system_theme()
        assert app.pal["name"] == "office"

    # При прокрутке длинной расшифровки подсветка должна доезжать до конца.
    with patch.object(app, "search_query", return_value="текст"):
        app._highlight_search()
        text.yview_moveto(1)
        app.root.update()
        assert "found" in text.tag_names("100.1") and text.bbox("100.1")
        text.yview_moveto(0)
        app.root.update()
        assert "found" in text.tag_names("1.1") and text.bbox("1.1")
    app._highlight_search()
    assert not text.tag_ranges("found")


def check_meeting_list(app):
    """Длинный список не должен создавать отдельные окна и рисунки для всех встреч."""
    from unittest.mock import patch
    root, lst = app.root, app.records_tree
    canvas = lst.canvas
    rows = [dict(day=str(i // 3), iid=str(i), title=f"Встреча {i}", info="10:00", key="text", chip="Текст")
            for i in range(300)]
    with patch.object(lst, "on_select") as select:
        lst.set_rows(rows)
        root.update()
        assert len(canvas.find_all()) < len(rows)
        canvas.yview_moveto(1)
        root.update()
        y = canvas.winfo_height() - 15
        canvas.event_generate("<ButtonPress-1>", x=20, y=y)
        canvas.event_generate("<ButtonRelease-1>", x=20, y=y)
        root.update()
        select.assert_called_once_with("299")
        lst.move(-1)
        select.assert_called_with("298")
        lst.select("0")
        root.update()
        assert canvas.yview()[0] == 0 and len(canvas.find_all()) < len(rows)
    app.refresh_records()
    root.update()


def check_reading(app):
    """Поиск и чтение на демоданных в минимальном окне. Настоящий звук и буфер обмена не нужны."""
    from unittest.mock import Mock, patch
    import theme

    root = app.root

    def wait_search():
        deadline = time.monotonic() + 5
        while app._search_stop is not None:
            assert time.monotonic() < deadline, "Не дождались фонового поиска"
            root.update()
            root.after(5)
        root.update()

    def highlighted(stamp):
        return app.tr_text.get("now.first", "now.last").startswith(stamp + "\t")

    def click(text, index):
        text.see(index)
        root.update()
        x, y, *_ = text.bbox(index)
        for event in ("<Motion>", "<ButtonPress-1>", "<ButtonRelease-1>"):
            text.event_generate(event, x=x + 1, y=y + 1)
        root.update()

    recording = app.selected
    root.geometry(theme.size(root, 900, 560))
    shutil.copytree(ROOT / "tests" / "data" / "demo", app.rec_folder, dirs_exist_ok=True)
    app.refresh_records()
    root.update()
    assert app.search_var.get() == "" and not app.search_query()
    app.focus_search()
    app.detail_nb.select(app.sum_text.master)
    root.update()
    app.search_var.set("нет такого")
    app._open_result()
    app.clear_search()
    root.update()
    assert len(app.meeting_rows()) == 4 and not app._open_pending
    app.search_var.set("следующая планёрка")
    app._open_result()       # Enter раньше таймера поиска
    wait_search()
    assert app.selected.stem == "20261026_100500"
    assert app.d_title.cget("text") == "Планёрка отдела продаж"
    assert app.proto_btn.winfo_width() >= app.proto_btn.winfo_reqwidth()
    assert app.task_text.tag_ranges("found") and app.sum_text.tag_ranges("found")
    assert not app.tr_text.get("1.0", "end-1c")  # в итогах есть совпадение, не грузим вкладку целиком
    app.detail_nb.select(app.tr_text.master)
    root.update()
    assert app.tr_text.tag_ranges("found") and app.tr_text.bbox("found.first")
    app.detail_nb.select(app.sum_text.master)
    root.update()
    # Совпадение только в последней реплике: Enter сам откроет вкладку и прокрутит её после Map.
    app.search_var.set("сначала")
    app._open_result()
    wait_search()
    assert app.detail_nb.select() == str(app.tr_text.master)
    assert app.tr_text.get("found.first", "found.last") == "сначала" and app.tr_text.bbox("found.first")
    app.tr_text.yview_moveto(0)
    root.update()
    app._open_result()
    root.update()
    assert app.tr_text.bbox("found.first")
    app.detail_nb.select(app.sum_text.master)
    root.update()
    with patch.object(root, "clipboard_clear"), patch.object(root, "clipboard_append") as put:
        app.more_menu.invoke("Копировать итоги")
        copied = put.call_args.args[0]
        assert copied.startswith("Резюме") and "Иван, Ольга" in copied and "следующая планёрка" in copied
    app.detail_nb.select(app.tasks_tab)
    app.apply_theme("dark", 13)
    root.update()
    assert app.task_text.xview() == (0.0, 1.0)
    task = app.task_text
    task.tag_add("sel", "1.0", "1.end")
    selected = task.get("sel.first", "sel.last")
    width = app.body.sashpos(0)
    app.read_btn.invoke()
    root.update()
    assert not app.sidebar.winfo_ismapped() and app.detail_nb.select() == str(app.tasks_tab)
    app.read_btn.invoke()
    root.update()
    assert app.sidebar.winfo_ismapped() and app.body.sashpos(0) == width
    assert task.get("sel.first", "sel.last") == selected
    # Удалённое по сроку аудио не мешает найти реплику старой задачи без цитаты.
    tr = app.tr_text
    click(task, "ref1.first+3c")
    assert app.detail_nb.select() == str(tr.master)
    assert highlighted("00:00:59") and tr.bbox("now.first")
    assert not tr.tag_ranges("playable") and not app.pbar.winfo_ismapped()
    app.detail_nb.select(app.chat_tab)
    root.update()
    assert app.chat_entry.winfo_ismapped() and app.chat_btn.winfo_ismapped()
    app.chat_var.set("Черновик.")
    app._use_example(app.EXAMPLES[0])
    assert app.chat_var.get().startswith("Черновик.") and not app.chat_busy and not app.chat_histories
    app.chat_entry.focus_force()
    app.chat_entry.event_generate("<F11>")
    root.update()
    assert app.reading
    app.chat_entry.event_generate("<Control-KeyPress>", keycode=0x46)   # физическая F в любой раскладке
    root.update()
    assert not app.reading and root.focus_get() == app.search_entry
    assert not app.tr_text.tag_ranges("playable") and not app.chat_game.winfo_ismapped()
    app.search_var.set("нет такого")
    app.refresh_records()
    wait_search()
    assert not app.meeting_rows() and app.empty_action.winfo_ismapped()
    app.empty_action.invoke()
    root.update()
    assert len(app.meeting_rows()) == 4 and not app.search_query()

    # У записи со звуком щелчок по реплике ведёт к её началу. Проверяем на временной записи smoke.
    for suffix in (".transcript.json", ".txt", ".summary.json"):
        shutil.copyfile(ROOT / "tests" / "data" / "demo" / ("20261026_100500" + suffix), recording.with_suffix(suffix))
    transcript = recording.with_suffix(".transcript.json")
    data = json.loads(transcript.read_text(encoding="utf-8"))
    data["segments"][1]["text"] += "\nЕщё одна строка реплики."
    data["segments"][4]["end"] = 67  # голоса перекрываются
    data["segments"][5]["word_starts"] = [59.05, 59.5, 60., 60.3, 60.6, 61.3, 62., 62.4, 64.5, 65.2]
    transcript.write_text(json.dumps(data), encoding="utf-8")
    summary = recording.with_suffix(".summary.json")
    data = json.loads(summary.read_text(encoding="utf-8"))
    data["tasks"][1]["evidence"] = "собрать вопросы"
    data["topics"] = [{"start": 11, "end": 24, "title": "Выпуск новой версии",
                       "summary": "Сборка готова, предложили выпустить её в пятницу.",
                       "evidence": "По релизу: сборка готова, все проверки зелёные."}]
    summary.write_text(json.dumps(data), encoding="utf-8")
    app.refresh_records()
    app.records_tree.select(str(recording), notify=True)
    app.detail_nb.select(app.sum_text.master)
    root.update()
    assert app.selected == recording and app.pbar.winfo_ismapped()
    assert app.topic_tree.item("0", "values")[:2] == ("0:11–0:24", "Выпуск новой версии")
    assert "все проверки зелёные" in app.topic_evidence.cget("text")
    with patch.object(app, "play_from") as play:
        app._play_topic()
        play.assert_called_once_with(11.0)
        assert app.detail_nb.select() == str(tr.master)
    app.detail_nb.select(app.sum_text.master)
    root.update()
    # По команде копирования текст доступен и без открытия вкладки.
    with patch.object(root, "clipboard_clear"), patch.object(root, "clipboard_append") as put:
        app.more_menu.invoke("Копировать расшифровку")
        assert "Ещё одна строка реплики." in put.call_args.args[0]
    app.detail_nb.select(tr.master)
    root.update()
    tr.tag_add("sel", "4.1", "8.0")  # вторая реплика с переносом + третья, до начала четвёртой
    assert app.selected_segments() == [1, 2]
    tr.tag_remove("sel", "1.0", "end")
    with patch.object(app, "tq", Mock(status={str(recording): {"state": "running", "progress": .42}}), create=True):
        app.refresh_records()
        tr.tag_add("sel", "5.0", "5.end")
        app.tq.status[str(recording)]["progress"] = .75
        app._refresh_progress()
        assert "75%" in app.action_text.cget("text")
        assert tr.get("sel.first", "sel.last") == "Ещё одна строка реплики."
    app.refresh_records()
    root.update()
    app.detail_nb.select(app.sum_text.master)
    root.update()
    app.show_meeting(recording, force=True)
    assert not tr.get("1.0", "end-1c")  # отложенная отрисовка не оставляет текст предыдущей встречи
    # Изменившиеся итоги и новая расшифровка должны сбрасывать координаты перехода.
    original = summary.read_bytes()
    data["tasks"][1]["evidence"] = "сборка готова"
    summary.write_text(json.dumps(data), encoding="utf-8")
    app.refresh_records()
    assert app._task_targets[1][0] == 1
    original_tr = transcript.read_bytes()
    edited = json.loads(original_tr)
    edited["segments"][1]["text"] = "Иное обсуждение."
    edited["segments"][2]["text"] += " Сборка готова."
    transcript.write_text(json.dumps(edited), encoding="utf-8")
    app.refresh_records()
    assert app._task_targets[1][0] == 2
    summary.write_bytes(original)
    transcript.write_bytes(original_tr)
    app.refresh_records()
    with patch.object(app, "play_from") as play:
        click(app.sum_text, "ref0.first+3c")
        play.assert_not_called()
        assert highlighted("00:00:35") and tr.bbox("now.first")
        click(tr, "now.first+1lines+1c")
        play.assert_called_once_with(35)
        app.detail_nb.select(app.tasks_tab)
        click(task, "ref1.first+3c")
        assert tr.get("now_word.first", "now_word.last") == "собрать вопросы"
        assert "1:04" in task.get("ref1.first", "ref1.last")
        click(tr, "now_word.first")
        assert 64.2 < play.call_args.args[0] <= 64.5
    with patch.object(app, "player", Mock(path=recording, duration=70., position=0., playing=False)) as player:
        player.seek.side_effect = lambda pos: setattr(player, "position", pos)
        scale = app.p_scale
        # При первом щелчке исходная длительность из метаданных неточна.
        for event in ("<ButtonPress-1>", "<ButtonRelease-1>"):
            x, y = scale.coords(.75 * float(scale.cget("to")))
            scale.event_generate(event, x=int(x), y=int(y))
        assert abs(player.position - 52.5) < .5 and not player.play.called
        scale.configure(to=player.duration)
        scale.focus_force()
        root.update()
        for event, pos in (("<ButtonPress-1>", .75), ("<B1-Motion>", .5), ("<ButtonRelease-1>", .5)):
            x, y = scale.coords(player.duration * pos)
            scale.event_generate(event, x=int(x), y=int(y))
        middle = player.position
        assert abs(middle - 35) < .5
        scale.event_generate("<Right>")
        assert player.position == middle + 5 and not player.play.called
        scale.event_generate("<Left>")
        assert player.position == middle
        app.detail_nb.select(app.sum_text.master)
        root.update()
        player.position, player.playing = 59.1, True
        app._player_update()
        app.detail_nb.select(tr.master)
        root.update()
        assert tr.get("now_word.first", "now_word.last") == "Давай"
        assert tr.bbox("now_word.first") and highlighted("00:00:59")
        player.position = 64.3
        app._player_update()
        assert tr.get("now_word.first", "now_word.last") == "сначала"
        tr.tag_add("sel", "now_word.first", "now_word.last")
        player.position = 66.5
        app._player_update()
        assert highlighted("00:00:48")
        player.position = 68
        app._player_update()
        assert not tr.tag_ranges("now") and not tr.tag_ranges("now_word")
        assert tr.get("sel.first", "sel.last") == "сначала"
        tr.tag_remove("sel", "1.0", "end")
        player.position = 65.9
        app._player_update()
        assert tr.get("now_word.first", "now_word.last") == "вопросы."
        tr.focus_force()
        tr.event_generate("<Left>")
        assert abs(player.position - 60.9) < .001 and player.playing, player.position
        position = player.position
        menu = root.nametowidget(str(app.speed_btn.cget("menu")))
        menu.invoke("1,5×")
        player.set_speed.assert_called_once_with(1.5)
        assert player.position == position and player.playing
        app.focus_search()
        app.search_entry.focus_force()
        app.search_entry.event_generate("<Right>")
        assert player.position == position
        app.search_var.set("нет такого")
        app.refresh_records()
        wait_search()
        player.stop.assert_called_once()


def check_window(app):
    """Возврат из трея и смена размера не должны оставлять пустые поля вокруг панелей."""
    from unittest.mock import patch
    root = app.root
    with patch.object(app, "check_updates"):
        root.withdraw()
        root.update()
        root.geometry("1050x690")
        app.show_window()
        root.update()
    assert app.body.winfo_ismapped()
    assert (app.body.winfo_width(), app.body.winfo_height()) == (root.winfo_width(), root.winfo_height())
    sash = app.body.sashpos(0)
    app.body.event_generate("<ButtonPress-1>", x=sash + 1, y=100)
    app.body.event_generate("<B1-Motion>", x=sash - 9, y=100)
    root.update()
    assert app.body.sashpos(0) == sash
    app.body.event_generate("<ButtonRelease-1>", x=sash - 9, y=100)
    root.update()
    assert app.body.sashpos(0) == sash - 10
    app.body.sashpos(0, sash)
    app.body.event_generate("<ButtonPress-1>", x=sash + 1, y=100)
    app.body.event_generate("<B1-Motion>", x=sash - 9, y=100)
    root.update()
    root.focus_force()
    root.event_generate("<Escape>")
    app.body.event_generate("<ButtonRelease-1>", x=sash - 9, y=100)
    root.update()
    assert app.body.sashpos(0) == sash
    app.body.event_generate("<ButtonPress-1>", x=sash + 1, y=100)
    app.body.event_generate("<B1-Motion>", x=sash - 9, y=100)
    root.update()
    root.withdraw()
    root.update()
    root.deiconify()
    root.update()
    assert app.body.sashpos(0) == sash


def check_popup(root, win):
    root.update()
    left, top, right, bottom = win._area
    x, y = win.winfo_rootx(), win.winfo_rooty()
    assert left <= x and top <= y and x + win.winfo_width() <= right and y + win.winfo_height() <= bottom
    for btn in win.bar.winfo_children():
        assert btn.winfo_ismapped() and btn.winfo_width() >= btn.winfo_reqwidth()
        assert btn.winfo_height() >= btn.winfo_reqheight()


def check_tray_panel(app):
    """Панель работает и с закрытым главным окном, в том числе при смене состояния под курсором."""
    from unittest.mock import patch
    from meeting_detector import Candidate
    import theme

    root, rec = app.root, app.recorder
    root.withdraw()
    root.update()
    images = set(root.tk.call("image", "names"))
    assert app.tray and app.tray.on_menu
    room = Candidate("window+mic", "chrome.exe", "Room test | MRM meet - Google Chrome")
    with patch.object(app.detector, "candidate", room), patch.object(theme, "windows_dark", return_value=True), \
            patch.object(rec, "elapsed", return_value=3725) as elapsed:
        app.tray.on_menu(480, 450)
        app.drain_ui_calls()
        root.update()
        menu = app._tray_panel
        assert menu and menu.winfo_ismapped() and root.state() == "withdrawn"
        canvas = menu.canvas
        assert canvas.cget("bg") == theme.THEMES["graphite"]["surface"]
        assert "restore" not in menu.rows and "copy" not in menu.rows
        assert canvas.itemcget("timer", "text") == "01:02:05"
        items = canvas.find_all()
        elapsed.return_value += 1
        app.refresh_status()
        assert canvas.itemcget("timer", "text") == "01:02:06" and canvas.find_all() == items

        def click_at(x, y, before_release=None):
            canvas.event_generate("<ButtonPress-1>", x=x, y=y)
            if before_release:
                before_release()
            canvas.event_generate("<ButtonRelease-1>", x=x, y=y)
            root.update()
            assert menu.winfo_ismapped()

        def click(key, before_release=None):
            x1, y1, x2, y2 = canvas.bbox(menu.rows[key].item)
            click_at((x1 + x2) // 2, (y1 + y2) // 2, before_release)

        # Промах между крупными кнопками не должен остановить запись или выбрать другую паузу.
        bottom = menu.rows["record"].bounds[3]
        for key in ("mic", "meeting_mic", "hold"):
            left, top, right, end = menu.rows[key].bounds
            assert end - top >= menu._px(52 if key == "mic" else 42)
            assert right - left >= canvas.winfo_width() * .9 and top - bottom >= menu._px(6)
            click_at((left + right) // 2, (bottom + top) // 2)
            assert app.recorder is rec and not rec.mic_muted
            bottom = end

        left, top, right, bottom = menu.rows["mic"].bounds
        screen_y = menu.winfo_rooty() + top
        inset = menu._px(8)
        click("mic")
        assert rec.mic_muted and not rec.mic_hold
        click("mic", lambda: rec.set_mic_muted(False))
        assert not rec.mic_muted
        click("hold")
        assert rec.mic_muted and rec.mic_hold and "hold" not in menu.rows
        assert menu.winfo_rooty() + menu.rows["mic"].bounds[1] == screen_y
        click_at(left + inset, top + inset)
        assert not rec.mic_muted and not rec.mic_hold
        with patch.object(app, "_journal_note"), patch("meeting_mic.wait_for_unmute", return_value=False):
            click_at(left + inset, menu.rows["meeting_mic"].bounds[3] - inset)
            wait = rec.mic_wait
            assert wait and rec.mic_hold and rec.mic_muted
            items = canvas.find_all()
            app._meeting_mic_result(rec, wait, "off")
            assert "Жду включения" in canvas.itemcget("mic_hint", "text")
            assert canvas.find_all() == items and "Жду включения" in app.substatus.cget("text")
            assert menu.winfo_rooty() + menu.rows["mic"].bounds[1] == screen_y
            click_at(right - inset, menu.rows["hold"].bounds[1] + inset)
            assert wait.is_set() and rec.mic_hold and not rec.mic_wait
            click_at(right - inset, bottom - inset)
            assert not rec.mic_muted
        for key, flag in (("system", "system_muted"), ("private", "confidential")):
            click(key)
            assert getattr(rec, flag)
            click(key)
            assert not getattr(rec, flag)
        with patch.dict(app.settings, quiet_during_meeting=True):
            click("hold")
            assert app._mic_reminder is None
            menu.event_generate("<Home>")
            menu.event_generate("<Down>")
            assert menu.selected == "record"
            menu.event_generate("<Escape>")
            root.update()
            assert app._tray_panel is None and not menu.winfo_exists() and root.state() == "withdrawn"
            badge = app._mic_reminder
            assert badge and badge.winfo_ismapped() and badge.attributes("-topmost")
            assert badge.winfo_width() >= badge.width and badge.winfo_height() >= badge.height
            left, top, right, bottom = theme.work_area(root, (0, 0))
            assert left <= badge.winfo_rootx() <= right - badge.width
            assert top <= badge.winfo_rooty() <= bottom - badge.height
            app.refresh_status()
            assert app._mic_reminder is badge
            app.toggle_mic_mute(muted=False)
            assert app._mic_reminder is None and not badge.winfo_exists()
        assert not set(root.tk.call("image", "names")) - images
    root.deiconify()
    root.update()


def check_ui():
    # Работаем на копии, чтобы не трогать файл обучения в репозитории.
    work = Path(tempfile.mkdtemp())
    for name in ("app.py", "meeting_detector.py", "win_signals.py", "training_store.py", "recorder.py",
                 "support.py", "audio_check.py"):
        shutil.copy(ROOT / name, work / name)
    shutil.copy(ROOT / "tests" / "data" / "meeting_hub_training_v49.json", work / "meeting_hub_training.json")
    # Первый запуск: мастер откроется сам; согласие на запись даём заранее, чтобы не было модального вопроса.
    (work / "meeting_hub_settings.json").write_text(
        '{"recording_consent":true,"mute_apps":false,"mute_win_sounds":false,"quiet_during_meeting":false,'
        '"dictation_enabled":false,"check_updates":false,"auto_transcribe":false,"auto_detect":false}',
        encoding="utf-8")
    sys.path.insert(0, str(work))
    import tkinter as tk
    import importlib
    app_mod = importlib.import_module("app")
    from meeting_detector import Candidate, COUNTDOWN, ASKING, ENDING, IN_MEETING, IDLE

    import numpy as np

    class FakeSource:
        device = "fake"

        def read(self, frames):
            time.sleep(frames / 16000)
            return np.full(frames, 0.2, dtype=np.float32)

        def close(self):
            pass

    class FakeBackend:
        def open(self, name, rate):
            return FakeSource()

        def close(self):
            pass

    app_mod.rec_mod.AutoBackend = FakeBackend
    root = tk.Tk()
    app = app_mod.App(root)
    seen = []

    def guard(fn):
        """Ошибка в шаге — сразу видимый провал (с текстом в аннотации), а не зависание до таймаута."""
        def run(*a):
            try:
                fn(*a)
            except BaseException as e:                # noqa: BLE001
                import traceback
                traceback.print_exc()
                print(f"::error title=smoke step {fn.__name__}::{type(e).__name__}: {e}", flush=True)
                seen.append("FAILED")
                try:
                    app.quit_app()             # завершить и поток значка в трее
                except Exception:
                    root.destroy()
        run.__name__ = fn.__name__
        return run

    def step(n=0):
        from unittest.mock import patch
        if n < 4:
            root.after(300, guard(step), n + 1)
            return
        # Останавливаем цикл опроса, чтобы реальные окна раннера не меняли состояние во время проверки.
        if app._tick_job is not None:
            root.after_cancel(app._tick_job)
            app._tick_job = None
        assert app.wizard is not None and app.wizard.winfo_exists(), "мастер первого запуска не открылся"
        wizard_vars = {str(app.wizard.consent), str(app.wizard.old_var)}
        app.wizard.finish()
        assert app.settings.get("first_run_done") and app.wizard is None
        existing = tk_vars(root)
        assert not existing & wizard_vars, "Остались переменные мастера"
        det = app.detector
        for kind in (COUNTDOWN, ASKING, ENDING):
            det.state = kind
            det.candidate = Candidate("window+mic", "chrome.exe", "Meet – abc - Google Chrome", "Google Meet")
            now = time.time()
            det.countdown_until = det.ask_until = det.ending_until = now + 5
            app.refresh_prompt()
            root.update()
            assert app.prompt is not None and app.prompt.kind == kind, kind
            check_popup(root, app.prompt)
            app.prompt.set_text("Очень длинное название " * 12, "Подробности события\n" * 50)
            check_popup(root, app.prompt)
            assert app.prompt._scroll.winfo_ismapped()
            seen.append(kind)
        app.user_action("keep_meeting")
        assert det.state == IN_MEETING
        app.user_action("manual_end")
        assert det.state == IDLE and app.prompt is None
        assert not tk_vars(root) - existing, "Остались переменные окна обнаружения встречи"
        with patch.object(app_mod.theme, "work_area", return_value=(32, 24, 620, 420)):
            win = app.toast("Проблема записи\n" * 60, action=("Включить", lambda: None))
            check_popup(root, win)
            assert win._scroll.winfo_ismapped()
            choice = app_mod.RecordingChoice(root, Path("20260101_120000.wav"), 67, lambda w, keep: w.destroy())
            check_popup(root, choice)
            assert (choice.winfo_rooty() + choice.winfo_height() <= win.winfo_rooty()
                    or choice.winfo_rootx() + choice.winfo_width() <= win.winfo_rootx())
            choice.keep()
            win.destroy()
            win = app.toast("🎙 Говорите…", compact=True)
            check_popup(root, win)
            win.label.config(text="Дописываю…")
            check_popup(root, win)
            assert win.label.winfo_width() >= win.label.winfo_reqwidth()
            win.destroy()
            app.update_toast(("8.0.0", {}, ""))
            check_popup(root, app._update_toast)
            app._update_toast.destroy()
            app._update_toast = None
        # Запись по встрече: поддельные устройства, настоящие потоки и файлы.
        app.record_meetings.set(True)
        app.user_action("manual_start")
        assert app.recorder is not None, app.last_event_text
        root.after(1500, guard(finish_recording))

    def finish_recording():
        import theme
        from unittest.mock import patch
        root.geometry(theme.size(root, 900, 560))
        app.refresh_status()
        root.update()
        assert "Запись" in app.status.cget_text(), app.status.cget_text()
        assert app._sources.winfo_ismapped() and app.rec_btn.winfo_width() >= app.rec_btn.winfo_reqwidth()
        assert app._sources.winfo_width() >= app._sources.winfo_reqwidth()
        with patch.object(app, "work_view", return_value="Расшифровка на паузе · в очереди ещё 3 встречи"):
            width = app.body.sashpos(0)
            app.body.sashpos(0, root.winfo_width() - 50)
            app.refresh_status()
            root.update()
            assert app.work.winfo_ismapped() and app.work.winfo_width() >= app.work.winfo_reqwidth()
            assert app.rec_btn.winfo_width() >= app.rec_btn.winfo_reqwidth()
            assert app.sidebar.winfo_width() == app.body.sashpos(0)
            assert app.records_tree.winfo_width() <= app.sidebar.winfo_width()
            app.body.sashpos(0, width)
        mic, system, private = app._sources.winfo_children()[1:]
        assert mic.cget("image") and system.cget("image")
        for control, flag in ((mic, "mic_muted"), (system, "system_muted"), (private, "confidential")):
            initial = getattr(app.recorder, flag)
            control.invoke()
            assert getattr(app.recorder, flag) != initial
            if control in (mic, system):
                assert str(control.cget("image")[0]) == str(app._level_images[0])
            if control is mic:
                assert "при речи" in app.substatus.cget("text")
                app.toggle_mic_mute(hold=True)
                assert "ручного включения" in app.substatus.cget("text")
            control.invoke()
            assert getattr(app.recorder, flag) == initial
        check_tray_panel(app)
        app.toggle_mic_mute(hold=True)
        assert app._mic_reminder is not None
        app.user_action("manual_end")
        assert app.recorder is None and app._mic_reminder is None
        wait_saved()

    def wait_saved(n=0):
        app.drain_ui_calls()
        if app._saving_threads and n < 150:
            root.after(200, guard(wait_saved), n + 1)
            return
        assert not app._saving_threads, "запись не сохранилась"
        win = app._short_prompt
        assert win is not None and len(app._short_recordings) == 1
        check_popup(root, win)
        assert not app.meeting_rows() and not getattr(app, "tq", None)
        assert "30 с" in win.timer.cget("text")
        next(btn for btn in win.bar.winfo_children() if btn.cget("text") == "Оставить").invoke()
        assert app._short_prompt is None and not app._short_recordings
        app.refresh_records()
        rows = app.meeting_rows()
        assert len(rows) == 1, rows
        # Новый интерфейс: карточка встречи, настройки, журнал открываются без ошибок.
        root.update()
        app.on_meeting_selected()
        app.show_meeting(app.selected, force=True)
        assert app.d_title.cget("text"), "пустой заголовок встречи"
        check_window(app)
        check_meeting_list(app)
        check_appearance(app)
        app.open_journal_window()
        root.update()
        app.journal_win.destroy()
        root.update()
        check_reading(app)
        seen.append("recorded")
        app.quit_app()

    root.after(500, guard(step))
    root.after(240_000, lambda: (print("::error title=smoke::UI test did not finish in 4 min", flush=True),
                                 seen.append("TIMEOUT"), root.destroy()))
    root.mainloop()
    assert seen == [COUNTDOWN, ASKING, ENDING, "recorded"], seen
    wavs = list((work / "recordings").glob("*.wav"))
    assert len(wavs) == 1 and wavs[0].stat().st_size > 16000, wavs
    files = sorted(p.name for p in work.iterdir())
    print("files after run:", files)
    assert any(".v4-backup-" in f for f in files), "нет резервной копии данных v4.9"
    assert "meeting_hub.log" in files, "нет журнала"


if __name__ == "__main__":
    if os.name != "nt":
        print("Пропуск: тест только для Windows")
        sys.exit(0)
    import traceback
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    for check in (check_signals, check_com_order, check_real_audio, check_com_threads, check_ui):
        try:
            check()
        except Exception:
            # Аннотация видна в интерфейсе GitHub и через API, даже когда сам лог недоступен.
            text = traceback.format_exc().strip().replace("%", "%25").replace("\r", "").replace("\n", "%0A")
            print(f"::error title={check.__name__}::{text}", flush=True)
            os._exit(1)                                  # не ждём фоновые потоки — иначе тест мог зависнуть
    import threading
    alive = [t.name for t in threading.enumerate() if t is not threading.main_thread() and not t.daemon]
    if alive:
        print(f"::warning title=smoke::не фоновые потоки при выходе: {alive}", flush=True)
    print("SMOKE OK", flush=True)
    os._exit(0)
