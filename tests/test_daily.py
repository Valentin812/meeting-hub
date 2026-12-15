# -*- coding: utf-8 -*-
"""Хранение аудио, проверка обновлений, поиск по встречам, список записей без аудио."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import daily  # noqa: E402
import recorder  # noqa: E402

DAY = 86400


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()).resolve()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def rec(self, stem, age_days, transcript=True, meta=None, text="", summary=None):
        wav = self.dir / f"{stem}.wav"
        wav.write_bytes(b"RIFF" + b"\0" * 1000)
        t = time.time() - age_days * DAY
        os.utime(wav, (t, t))
        wav.with_suffix(".json").write_text(json.dumps(meta or {"meeting": "Встреча", "duration_sec": 60}),
                                            encoding="utf-8")
        if transcript:
            wav.with_suffix(".txt").write_text(text or "[00:00:00] Вы: привет", encoding="utf-8")
            (self.dir / f"{stem}.transcript.json").write_text(
                json.dumps({"segments": [{"text": text or "привет"}]}), encoding="utf-8")
        if summary is not None:
            (self.dir / f"{stem}.summary.json").write_text(json.dumps(summary), encoding="utf-8")
        return wav


class Cleanup(Base):
    def test_incomplete_transcript_keeps_audio(self):
        for i, contents in enumerate(('{"segments":[]}', '{"segments":[{"text":"  "}]}', '{', '[]')):
            wav = self.rec(f"20260901_10000{i}", 40)
            wav.with_suffix(".transcript.json").write_text(contents, encoding="utf-8")
        self.rec("20260901_100005", 40).with_suffix(".txt").write_text("", encoding="utf-8")
        self.assertEqual(daily.audio_cleanup(self.dir, 30), ([], 0))

    def test_deletes_only_old_audio_with_transcript(self):
        old = self.rec("20260901_100000", 40)
        old_no_text = self.rec("20260902_100000", 40, transcript=False)
        fresh = self.rec("20261020_100000", 2)
        removed, freed = daily.audio_cleanup(self.dir, 30)
        self.assertEqual(removed, [old])
        self.assertGreater(freed, 1000)
        self.assertFalse(old.exists())
        self.assertTrue(old_no_text.exists() and fresh.exists())
        self.assertTrue(old.with_suffix(".txt").exists())                       # текст остаётся
        self.assertTrue(json.loads(old.with_suffix(".json").read_text(encoding="utf-8"))["audio_deleted"])

    def test_keep_forever_and_protect(self):
        old = self.rec("20260901_100000", 400)
        self.assertEqual(daily.audio_cleanup(self.dir, 0), ([], 0))
        self.assertEqual(daily.audio_cleanup(self.dir, 30, protect=[old])[0], [])
        self.assertTrue(old.exists())

    def test_ignores_foreign_files(self):
        other = self.dir / "моя песня.wav"
        other.write_bytes(b"RIFF")
        t = time.time() - 100 * DAY
        os.utime(other, (t, t))
        daily.audio_cleanup(self.dir, 30)
        self.assertTrue(other.exists())

    def test_list_keeps_meeting_after_audio_removed(self):
        self.rec("20260901_100000", 40)
        self.rec("20261020_100000", 1)
        daily.audio_cleanup(self.dir, 30)
        items = recorder.list_recordings(self.dir)
        self.assertEqual([i["path"].stem for i in items], ["20261020_100000", "20260901_100000"])
        gone = items[1]
        self.assertTrue(gone["audio_deleted"])
        self.assertEqual(gone["size"], 0)
        self.assertEqual(gone["duration_sec"], 60)

    def test_list_reuses_only_unchanged_metadata(self):
        wav = self.rec("20260901_100000", 1)
        other = self.rec("20260902_100000", 2)
        cache = {}
        recorder.list_recordings(self.dir, meta_cache=cache)
        wav.with_suffix(".json").write_text('{"title":"edited", "confidential":true}', encoding="utf-8")
        wav.with_suffix(".summary.json").write_text("{}", encoding="utf-8")
        wav.with_suffix(".txt").unlink()
        with mock.patch.object(recorder.privacy, "read_meta", wraps=recorder.privacy.read_meta) as read:
            items = recorder.list_recordings(self.dir, meta_cache=cache)
            read.assert_called_once_with(wav)
        self.assertEqual(items[1]["title"], "edited")
        self.assertTrue(items[1]["confidential"] and items[1]["has_summary"])
        self.assertFalse(items[1]["has_transcript"])
        other.unlink()
        other.with_suffix(".transcript.json").unlink()
        wav.with_suffix(".json").write_text("{", encoding="utf-8")
        item, = recorder.list_recordings(self.dir, meta_cache=cache)
        self.assertTrue(item["metadata_error"] and item["confidential"])
        self.assertNotIn(other, cache)


class Updates(unittest.TestCase):
    REL = [{"tag_name": "v6.0.1", "assets": [], "html_url": "u1"},
           {"tag_name": "v6.2.0", "html_url": "u2",
            "assets": [{"name": "MeetingHub-v6.2.0-portable.zip", "browser_download_url": "zip"},
                       {"name": "MeetingHubSetup-v6.2.0.exe", "browser_download_url": "setup"}]},
           {"tag_name": "v7.0.0", "draft": True}]

    def test_versions(self):
        self.assertGreater(daily.parse_version("6.10.0"), daily.parse_version("6.9.9"))
        self.assertEqual(daily.parse_version("v6.1"), (6, 1, 0))

    def test_newer_found(self):
        version, asset, page = daily.check_update("6.1.0", fetch=lambda: self.REL)
        self.assertEqual((version, asset["url"], asset["name"], page), ("6.2.0", "setup", "MeetingHubSetup-v6.2.0.exe", "u2"))

    def test_up_to_date(self):
        self.assertIsNone(daily.check_update("6.2.0", fetch=lambda: self.REL))
        self.assertIsNone(daily.check_update("6.1.0", fetch=lambda: []))


class Search(Base):
    def test_interrupted_search_stops_before_reading_next_meeting(self):
        for i in range(3):
            self.rec(f"2026100{i + 1}_100000", 1)
        with mock.patch.object(daily, "_texts", wraps=daily._texts) as load:
            self.assertIsNone(daily.search_hits(self.dir, "привет", cancelled=lambda: load.called))
            self.assertEqual(load.call_count, 1)

    def test_search_reuses_list_titles_with_current_transcripts(self):
        wav = self.rec("20261001_100000", 1, meta={"title": "Планёрка"})
        items = recorder.list_recordings(self.dir)
        wav.with_suffix(".txt").write_text("Уточним стоимость.", encoding="utf-8")
        with mock.patch.object(daily, "_read_raw", wraps=daily._read_raw) as read:
            hits = daily.search_hits(self.dir, "планёрка стоимость", items=items)
            self.assertIn("стоимость", hits[wav.stem]["snippet"])
            self.assertNotIn(mock.call(wav.with_suffix(".json")), read.call_args_list)

    def test_finds_by_title_transcript_and_summary(self):
        self.rec("20261001_100000", 1, meta={"window": "Планёрка отдела продаж"})
        self.rec("20261002_100000", 1, text="[00:00:01] Собеседники: обсудим бюджет на ноябрь")
        self.rec("20261003_100000", 1, summary={"tasks": [{"task": "Подготовить смету"}]})
        self.assertEqual(daily.search(self.dir, "планёрка"), {"20261001_100000"})
        self.assertEqual(daily.search(self.dir, "Бюджет ноябрь"), {"20261002_100000"})
        self.assertEqual(daily.search(self.dir, "смету"), {"20261003_100000"})
        self.assertEqual(daily.search(self.dir, "бюджет декабрь"), set())
        self.assertIsNone(daily.search(self.dir, "  "))

    def test_word_endings_ranking_and_snippet(self):
        write = lambda name, text: (self.dir / name).write_text(text, encoding="utf-8")
        write("20261010_100000.json", json.dumps({"title": "Релиз в ноябре"}, ensure_ascii=False))
        write("20261010_100000.txt", "[00:00:03] Вы: Привет\n[00:00:11] Собеседники: По релизу сборка готова")
        write("20261011_100000.json", json.dumps({"title": "Планёрка"}, ensure_ascii=False))
        write("20261011_100000.txt", "[00:00:03] Вы: " + "слово " * 40 + "обсудили релизы и сроки " + "ещё " * 40)
        hits = daily.search_hits(self.dir, "релизом")
        self.assertEqual(set(hits), {"20261010_100000", "20261011_100000"})
        self.assertGreater(hits["20261010_100000"]["score"], hits["20261011_100000"]["score"])   # название весомее
        self.assertIn("релизу", hits["20261010_100000"]["snippet"])
        long = hits["20261011_100000"]["snippet"]
        self.assertTrue("релизы" in long and len(long) <= 112, long)
        self.assertNotIn("[00:00", hits["20261010_100000"]["snippet"])
        self.assertEqual(set(daily.search_hits(self.dir, "релиз сроки")), {"20261011_100000"})
        self.assertEqual(daily.search_hits(self.dir, "ноябре релиз")["20261010_100000"]["snippet"], "Собеседники: По релизу сборка готова")
        self.assertEqual(daily.search_hits(self.dir, "несуществующее"), {})

    def test_escaped_json_is_searchable(self):
        wav = self.rec("20261004_100000", 1)
        wav.with_suffix(".json").write_text(json.dumps({"window": "Совещание"}, ensure_ascii=True), encoding="utf-8")
        self.assertEqual(daily.search(self.dir, "совещание"), {"20261004_100000"})

    def test_find_task_by_assignee_and_deadline(self):
        self.rec("20261001_100000", 1, summary={"tasks": [
            {"task": "Собрать вопросы", "owner": "Ольга", "deadline": "четверг", "evidence": "обещаю уточнить"}]})
        self.rec("20261002_100000", 1, summary={"tasks": [{"task": "Проверка", "owner": "Ольга"}]})
        self.assertEqual(daily.search(self.dir, "ольга четверг"), {"20261001_100000"})
        self.assertEqual(daily.search(self.dir, "обещаю"), {"20261001_100000"})
        self.assertEqual(daily.search(self.dir, "ольга пятница"), set())


class Autostart(unittest.TestCase):
    def test_command(self):
        self.assertEqual(daily.autostart_command(r"C:\A B\MeetingHub.exe"), '"C:\\A B\\MeetingHub.exe" --minimized')

    def test_roundtrip_registry(self):
        # Никогда не подменять настоящий автозапуск пользователя путём к тестовому Python.
        registry = mock.MagicMock()
        values = {}
        registry.SetValueEx.side_effect = lambda k, name, r, kind, v: values.update({name: (v, kind)})
        registry.QueryValueEx.side_effect = lambda k, name: values.get(name, ("", 1))
        registry.DeleteValue.side_effect = lambda k, name: values.pop(name)
        with mock.patch.dict(sys.modules, {"winreg": registry}), mock.patch.object(daily, "os") as system:
            system.name = "nt"
            self.assertFalse(daily.autostart_enabled())
            daily.set_autostart(True, r"C:\nowhere\MeetingHub.exe")
            self.assertTrue(daily.autostart_enabled())
            self.assertEqual(values[daily.RUN_NAME][0], '"C:\\nowhere\\MeetingHub.exe" --minimized')
            daily.set_autostart(False)
            self.assertFalse(daily.autostart_enabled())


class UpdateOfferTests(unittest.TestCase):
    def test_offer(self):
        f = daily.update_offer
        self.assertEqual(f("7.8.0", {}, 100, False), "show")
        self.assertEqual(f("7.8.0", {}, 100, True), "wait")
        self.assertEqual(f("7.8.0", {"skip_version": "7.8.0"}, 100, False), "hide")
        snooze = {"update_snooze_until": 200, "update_snooze_version": "7.8.0"}
        self.assertEqual(f("7.8.0", snooze, 100, False), "hide")
        self.assertEqual(f("7.8.0", snooze, 300, False), "show")
        self.assertEqual(f("7.9.0", snooze, 100, False), "show")      # новая версия — снова предлагаем



if __name__ == "__main__":
    unittest.main()
