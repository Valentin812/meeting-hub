# -*- coding: utf-8 -*-
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import analyzer  # noqa: E402


def lines(n):
    return "\n".join(f"[00:{i // 60:02d}:{i % 60:02d}] Вы: реплика номер {i} " + "слово " * 20 for i in range(n))


class Split(unittest.TestCase):
    def test_short_is_single(self):
        self.assertEqual(len(analyzer.split_transcript("[00:00:01] Вы: привет")), 1)

    def test_long_is_split_within_limit_and_covers_everything(self):
        text = lines(200)
        chunks = analyzer.split_transcript(text, limit=3000)
        self.assertGreater(len(chunks), 3)
        self.assertTrue(all(len(c) <= 3000 for c in chunks))
        joined = "\n".join(chunks)
        for i in range(200):
            self.assertIn(f"реплика номер {i} ", joined)

    def test_chunks_overlap(self):
        chunks = analyzer.split_transcript(lines(60), limit=2000, overlap=2)
        last = chunks[0].splitlines()[-1]
        self.assertIn(last, chunks[1])

    def test_giant_line(self):
        chunks = analyzer.split_transcript("x" * 10000, limit=3000)
        self.assertEqual(sum(len(c) for c in chunks), 10000)


class TaskSources(unittest.TestCase):
    def test_quote_wins_over_title_and_can_cross_a_segment_boundary(self):
        segments = [{"text": "Отправить смету?"}, {"text": "Хорошо, я отправлю"},
                    {"text": "расчёты и договор в пятницу."}]
        tasks = [{"task": "Отправить смету", "evidence": "[00:12:34] Иван: «Я отправлю расчеты»"},
                 {"task": "Передать документы", "evidence": "ДОГОВОР — в пятницу!"}]
        sources = analyzer.task_sources(tasks, segments)
        self.assertEqual([(i, segments[i]["text"][a:b]) for i, (a, b) in sources],
                         [(1, "я отправлю"), (2, "договор в пятницу")])

    def test_old_summaries_and_ambiguous_source(self):
        segments = [{"text": "Смету пришлю в понедельник.", "speaker": "Иван"},
                    {"text": "Смету пришлю в пятницу.", "speaker": "Ольга"}]
        tasks = [{"task": "Прислать смету", "owner": "Иван"},
                 {"task": "Прислать смету", "deadline": "пятница"},
                 {"task": "Прислать смету", "evidence": "Смету пришлю"},
                 {"task": "Нужно исправить проект", "owner": "Ольга", "deadline": "пятница"}]
        self.assertEqual(analyzer.task_sources(tasks, segments), [(0, None), (1, None), None, None])
        self.assertEqual(analyzer.task_sources(tasks, []), [None] * 4)

    def test_repeated_quote_needs_independent_evidence(self):
        tasks = [{"task": "Сделать макет", "evidence": "покажу макет", "owner": "Ольга"},
                 {"task": "Позвонить Ивану", "owner": "Иван"}]
        segments = [{"text": "Покажу макет", "speaker": "Иван"}, {"text": "И я покажу макет", "speaker": "Ольга"},
                    {"text": "Ивану слово"}]
        self.assertEqual(analyzer.task_sources(tasks, segments), [(1, (4, 16)), None])


class Merge(unittest.TestCase):
    def test_dedupes_and_keeps_order(self):
        a = {"summary": ["Обсудили бюджет"], "decisions": [{"text": "Утвердить бюджет"}],
             "tasks": [{"task": "Отправить смету", "owner": "Иван"}]}
        b = {"summary": ["обсудили бюджет!"], "decisions": [{"text": "утвердить  бюджет."}, {"text": "Нанять"}],
             "tasks": [{"task": "Отправить смету", "owner": ""}], "open_questions": [{"question": "Когда?"}]}
        m = analyzer.merge_results([a, b])
        self.assertEqual(m["summary"], ["Обсудили бюджет"])
        self.assertEqual([d["text"] for d in m["decisions"]], ["Утвердить бюджет", "Нанять"])
        self.assertEqual(len(m["tasks"]), 1)
        self.assertEqual(m["tasks"][0]["owner"], "Иван")
        self.assertEqual(len(m["open_questions"]), 1)

    def test_ignores_junk_items(self):
        m = analyzer.merge_results([{"decisions": ["строка", None, {"text": "ок"}]}])
        self.assertEqual(len(m["decisions"]), 1)


class Analyze(unittest.TestCase):
    def test_short_single_call(self):
        calls = []

        def llm(system, user):
            calls.append(user)
            return {"summary": ["итог"], "decisions": []}
        r = analyzer.analyze_transcript("[00:00:01] Вы: привет", llm)
        self.assertEqual(len(calls), 1)
        self.assertEqual(r["summary"], ["итог"])

    def test_topic_intervals_require_valid_times_and_verbatim_evidence(self):
        transcript = ("[00:03:04] Вы: Реестр услуг обсуждаем сегодня.\n"
                      "[00:03:16] Собеседники: Тридцать тысяч операций по регистрации.\n"
                      "[00:03:30] Вы: Перейдём к следующему вопросу.")

        def llm(_system, _user):
            return {"summary": ["Обсудили реестр услуг."], "topics": [
                {"start": "00:03:04", "end": "00:03:16", "title": "Реестр услуг",
                 "summary": "Обсудили объём операций.", "evidence": "Реестр услуг обсуждаем сегодня"},
                {"start": "00:03:04", "end": "00:03:16", "title": "Выдуманная тема",
                 "summary": "Нет подтверждения.", "evidence": "Сроки утвердили окончательно"},
                {"start": "00:03:05", "end": "00:03:16", "title": "Неточная отметка",
                 "summary": "Не совпадает с расшифровкой.", "evidence": "Реестр услуг обсуждаем сегодня"},
            ]}

        result = analyzer.analyze_transcript(transcript, llm)
        self.assertEqual(result["topics"], [{
            "start": 184, "end": 196, "title": "Реестр услуг",
            "summary": "Обсудили объём операций.", "evidence": "Реестр услуг обсуждаем сегодня",
        }])

    def test_topic_duplicates_from_overlapping_chunks_are_joined(self):
        part = {"topics": [{"start": "00:01:00", "end": "00:02:00", "title": "Бюджет",
                            "summary": "Обсудили бюджет компании.", "evidence": "Бюджет компании обсуждаем."}]}
        chunks = [
            "[00:01:00] Вы: Бюджет компании обсуждаем.\n[00:02:00] Вы: Распределение бюджета.",
            "[00:01:00] Вы: Бюджет компании обсуждаем.\n[00:02:00] Вы: Распределение бюджета.",
        ]
        topics = analyzer._topics_from_parts([part, part], chunks)
        self.assertEqual(len(topics), 1)
        self.assertEqual((topics[0]["start"], topics[0]["end"]), (60, 120))

    def test_topic_quote_drops_speaker_and_keeps_verbatim_words_only(self):
        chunk = ("[00:00:10] Собеседник: Если мы внедрим автозадаток, то сделки пойдут быстрее и без задержек "
                 "по оплате в банке.\n[00:02:00] Вы: Дальше про мотивацию.")
        part = {"topics": [
            {"start": "00:00:10", "end": "00:02:00", "title": "Автозадаток", "summary": "Обсудили автозадаток.",
             "evidence": "Собеседник: Если мы внедрим автозадаток, то сделки пойдут быстрее и без задержек "
                         "по оплате в банке. А ещё мы всё утвердили"},
            {"start": "00:00:10", "end": "00:02:00", "title": "Выдумка", "summary": "Нет в тексте.",
             "evidence": "Собеседник: решили закрыть отдел до конца года"},
        ]}
        topics = analyzer._topics_from_parts([part], [chunk])
        self.assertEqual([t["title"] for t in topics], ["Автозадаток"])
        quote = topics[0]["evidence"]
        self.assertFalse(quote.startswith("Собеседник"))
        self.assertLessEqual(len(quote.split()), analyzer.TOPIC_QUOTE_WORDS)
        self.assertIn(analyzer._norm(quote), analyzer._norm(chunk))

    def test_topic_without_quote_uses_first_line_and_overlap_is_trimmed(self):
        first = "[00:00:00] Вы: Начнём с бюджета на следующий квартал.\n[00:05:00] Вы: Переходим к найму."
        second = "[00:05:00] Вы: Переходим к найму.\n[00:09:00] Собеседник: Нужны два юриста к марту."
        parts = [{"topics": [{"start": "00:00:00", "end": "00:09:00", "title": "Бюджет", "summary": "Про бюджет."}]},
                 {"topics": [{"start": "00:05:00", "end": "00:09:00", "title": "Найм", "summary": "Про найм.",
                              "evidence": None}]}]
        topics = analyzer._topics_from_parts(parts, [first + "\n[00:09:00] Вы: конец.", second])
        self.assertEqual([(t["title"], t["start"], t["end"], t["evidence"]) for t in topics],
                         [("Бюджет", 0, 300, "Начнём с бюджета на следующий квартал."),
                          ("Найм", 300, 540, "Переходим к найму.")])

    def test_short_topic_fragment_joins_previous_topic(self):
        chunk = "\n".join(f"[00:{m:02d}:{s:02d}] Вы: Реплика номер {m} {s} про обсуждение сделки."
                          for m, s in ((0, 0), (3, 0), (3, 20), (6, 0)))
        part = {"topics": [
            {"start": "00:00:00", "end": "00:03:00", "title": "Сделки", "summary": "Про сделки.",
             "evidence": "Реплика номер 0 0 про обсуждение сделки"},
            {"start": "00:03:00", "end": "00:03:20", "title": "Обрывок", "summary": "Короткий кусок.",
             "evidence": "Реплика номер 3 0 про обсуждение сделки"},
            {"start": "00:03:20", "end": "00:06:00", "title": "Итоги", "summary": "Подвели итоги.",
             "evidence": "Реплика номер 3 20 про обсуждение сделки"},
        ]}
        topics = analyzer._topics_from_parts([part], [chunk])
        self.assertEqual([(t["title"], t["start"], t["end"]) for t in topics],
                         [("Сделки", 0, 200), ("Итоги", 200, 360)])

    def test_long_runs_per_chunk_then_merges_summary(self):
        seen = []

        def llm(system, user):
            seen.append(system[:20])
            if system == analyzer.MERGE_PROMPT:
                return {"summary": ["общий итог"]}
            return {"summary": ["часть"], "tasks": [{"task": f"задача {len(seen)}"}]}
        r = analyzer.analyze_transcript(lines(300), llm)
        self.assertGreater(len(seen), 3)
        self.assertEqual(r["summary"], ["общий итог"])
        self.assertEqual(len(r["tasks"]), len(seen) - 1)

    def test_merge_failure_keeps_part_summaries(self):
        def llm(system, user):
            if system == analyzer.MERGE_PROMPT:
                raise RuntimeError("нет памяти")
            return {"summary": [f"часть {len(user)}"]}
        r = analyzer.analyze_transcript(lines(300), llm)
        self.assertTrue(r["summary"])

    def test_cancel(self):
        ev = threading.Event()

        def llm(system, user):
            ev.set()
            return {"summary": ["x"]}
        with self.assertRaises(InterruptedError):
            analyzer.analyze_transcript(lines(300), llm, ev)

    def test_parse_json_with_noise(self):
        self.assertEqual(analyzer.parse_json('Вот: {"a": 1} конец'), {"a": 1})
        # GigaChat иногда переносит строку прямо внутри цитаты.
        self.assertEqual(analyzer.parse_json('{"summary": ["первая\nвторая\tчасть"]}'),
                         {"summary": ["первая\nвторая\tчасть"]})
        self.assertEqual(analyzer.parse_json('```json\n{"a": "x\ny"}\n```'), {"a": "x\ny"})
        with self.assertRaises(ValueError):
            analyzer.parse_json("совсем не json")


if __name__ == "__main__":
    unittest.main()


class TitleTests(unittest.TestCase):
    def test_title_from_single_call_and_cleanup(self):
        def llm(system, user):
            return {"title": "«Планёрка по релизу.»", "description": "  Обсудили сроки\nи тесты. ", "summary": ["x"]}
        r = analyzer.analyze_transcript("[00:00:01] Вы: привет", llm)
        self.assertEqual(r["title"], "Планёрка по релизу")
        self.assertEqual(r["description"], "Обсудили сроки и тесты.")

    def test_title_from_merge_step_wins(self):
        def llm(system, user):
            if system == analyzer.MERGE_PROMPT:
                return {"title": "Итоговое название", "description": "Общее описание", "summary": ["общий"]}
            return {"title": "часть", "summary": ["ч"]}
        r = analyzer.analyze_transcript(lines(300), llm)
        self.assertEqual(r["title"], "Итоговое название")
        self.assertEqual(r["description"], "Общее описание")

    def test_placeholder_titles_dropped_and_limits(self):
        self.assertEqual(analyzer.clean_title("Название встречи"), "")
        self.assertEqual(analyzer.clean_title("..."), "")
        self.assertLessEqual(len(analyzer.clean_title("слово " * 40)), 70)
        self.assertLessEqual(len(analyzer.clean_description("слово " * 100)), 262)


class AutoNameTests(unittest.TestCase):
    def test_auto_name_respects_user_edits(self):
        import importer
        import json
        import tempfile
        import shutil
        from pathlib import Path
        tmp = Path(tempfile.mkdtemp())
        try:
            wav = tmp / "20261026_100000.wav"
            meta = wav.with_suffix(".json")
            meta.write_text(json.dumps({"window": "Room | MRM meet"}), encoding="utf-8")
            res = {"title": "Планёрка по релизу", "description": "Обсудили сроки."}
            self.assertTrue(importer.auto_name(wav, res))
            m = json.loads(meta.read_text(encoding="utf-8"))
            self.assertEqual((m["title"], m["description"], m["window"]), ("Планёрка по релизу · 26.10.2026", "Обсудили сроки.",
                                                                           "Room | MRM meet"))
            # пользователь поменял название — повторные итоги его не затрут, описание обновится
            importer.write_meta(wav, {"title": "Моё название", "title_by_user": True})
            importer.auto_name(wav, {"title": "Другое", "description": "Новое описание."})
            m = json.loads(meta.read_text(encoding="utf-8"))
            self.assertEqual((m["title"], m["description"]), ("Моё название", "Новое описание."))
            importer.write_meta(wav, {"description_by_user": True, "description": "Своё"})
            self.assertFalse(importer.auto_name(wav, {"title": "Ещё", "description": "Ещё"}))
            self.assertFalse(importer.auto_name(wav, {}))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
