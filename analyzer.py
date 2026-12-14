# -*- coding: utf-8 -*-
"""Итоги встречи по расшифровке: длинный текст режется на части, части объединяются.

Локальная модель (Ollama) видит ограниченный кусок текста, поэтому часовая встреча целиком не помещается.
Здесь: разбиение по репликам, анализ каждой части, слияние без повторов и общее резюме из резюме частей.
Модель подключается как llm(system, user) -> dict, поэтому её можно заменить (например, на ГигаЧат).
"""
import json
import re
import urllib.request

OLLAMA_URL = "http://localhost:11434/api/chat"
CHUNK_CHARS = 6000
OVERLAP_LINES = 3
LISTS = ("decisions", "tasks", "open_questions", "uncertain_fragments")
KEYS = {"decisions": "text", "tasks": "task", "open_questions": "question", "uncertain_fragments": "text"}

SYSTEM_PROMPT = """Ты — помощник по протоколированию рабочих встреч на русском языке.
Работай ТОЛЬКО с фактами из переданной расшифровки. Не выдумывай решения, задачи, имена, суммы и сроки.
Распознавание речи может содержать ошибки. Если смысл неясен, пометь фрагмент как требующий проверки.
Различай:
- summary: короткое резюме без повторов;
- decisions: только явно принятые решения;
- tasks: только явные поручения/действия. Если ответственный или срок не назван, оставь поле пустым;
- open_questions: вопросы, которые остались без ответа или требуют уточнения.
Верни строго JSON без markdown и без текста вокруг, по схеме:
{
 "title": "название встречи по сути, 3–7 слов, без кавычек и точки",
 "description": "1–2 предложения: о чём была встреча",
 "summary": ["..."],
 "decisions": [{"text":"...", "evidence":"дословный короткий фрагмент"}],
 "tasks": [{"task":"...", "owner":"", "deadline":"", "evidence":"дословный короткий фрагмент", "confidence":"high|medium|low"}],
 "open_questions": [{"question":"...", "evidence":"дословный короткий фрагмент"}],
 "uncertain_fragments": [{"text":"...", "reason":"..."}]
}
Не превращай предложение или обсуждение в решение, если согласие не выражено явно.
Фразы «просит добавить», «можно добавить», «надо бы», «обсудили» сами по себе НЕ доказывают, что решение принято.
Если нет явного подтверждения согласия, не добавляй фразу в decisions.
Если неясно, было ли поручение принято, добавь фрагмент в uncertain_fragments, а не в tasks.
Не выдумывай формулировки вроде «отменять не нужно», если этого нет в расшифровке.
Не дублируй одну и ту же фразу в decisions и tasks без отдельного явного основания.
В evidence приводи только короткую цитату, реально присутствующую в расшифровке.
Для каждой задачи скопируй в evidence дословную фразу с поручением из одной реплики, без времени и имени говорящего.
"""

MERGE_PROMPT = """Ты — помощник по протоколированию встреч на русском языке.
Тебе дали краткие резюме последовательных частей одной встречи. Объедини их в итоговое резюме:
5–8 коротких пунктов без повторов, только факты из переданных резюме, ничего не выдумывай.
Также придумай название встречи по сути (3–7 слов, без кавычек и точки) и описание в 1–2 предложения.
Верни строго JSON без markdown: {"title": "...", "description": "...", "summary": ["..."]}
"""


class Cancelled(InterruptedError):
    pass


def ollama_chat(model, system, user, cancel_event=None, num_ctx=8192):
    payload = {
        "model": model, "stream": True, "format": "json",
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "options": {"temperature": 0.1, "num_thread": 2, "num_ctx": num_ctx},
    }
    req = urllib.request.Request(OLLAMA_URL, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    chunks = []
    response = urllib.request.urlopen(req, timeout=900)
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise Cancelled("Анализ остановлен для встречи.")
            line = response.readline()
            if not line:
                break
            part = json.loads(line.decode("utf-8"))
            if part.get("error"):
                raise RuntimeError(part["error"])
            text = part.get("message", {}).get("content", "")
            if text:
                chunks.append(text)
            if part.get("done"):
                break
    finally:
        response.close()
    if cancel_event is not None and cancel_event.is_set():
        raise Cancelled("Анализ остановлен для встречи.")
    return parse_json("".join(chunks))


def parse_json(content):
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", content, re.S)
        if not match:
            raise ValueError("Модель вернула ответ, который не удалось прочитать как JSON.")
        data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("Модель вернула не объект JSON.")
    return data


def split_transcript(text, limit=CHUNK_CHARS, overlap=OVERLAP_LINES):
    """Разбить по строкам (репликам) на части не длиннее limit; соседние части перекрываются на несколько строк."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(text) <= limit:
        return [text.strip()]
    chunks, cur, size = [], [], 0
    for ln in lines:
        while len(ln) > limit:                       # очень длинная строка без переносов
            if cur:
                chunks.append("\n".join(cur)); cur, size = [], 0
            chunks.append(ln[:limit]); ln = ln[limit:]
        if size + len(ln) + 1 > limit and cur:
            chunks.append("\n".join(cur))
            cur = cur[-overlap:] if overlap else []
            size = sum(len(x) + 1 for x in cur)
        cur.append(ln); size += len(ln) + 1
    if cur:
        chunks.append("\n".join(cur))
    return chunks


def _norm(s):
    return re.sub(r"[\W_]+", " ", str(s).lower()).strip()


def task_sources(tasks, segments):
    """Для каждой задачи — (индекс реплики, границы цитаты) или None.
    У приблизительного совпадения границ нет. Смещения — в исходном тексте реплики.
    Поиск локальный: учитывает и старые итоги без цитат, и повторную расшифровку."""
    if not tasks or not segments:
        return [None] * len(tasks)

    def normalize(text):
        return _norm(text or "").replace("ё", "е")

    def terms(text):
        # Начала слов: «проверить» / «проверю», «смета» / «смету».
        return {word if word.isdecimal() else word[:4] for word in text.split()
                if (len(word) >= 4 or word.isdecimal()) and word not in common}

    common = {"надо", "нужно", "давайте", "чтобы", "будет", "только", "еще", "потом", "тогда", "можно"}

    def query(task):
        quote = normalize(re.sub(r"\[\d+:\d\d:\d\d\]\s*[^:\n]*:", " ", str(task.get("evidence") or "")))
        title = normalize(task.get("task"))
        evidence, action = terms(quote), terms(title)
        details = (terms(normalize(task.get("owner"))) | terms(normalize(task.get("deadline")))) - action - evidence
        return quote, title, evidence, action, details

    queries = [query(task) for task in tasks]
    lines = [" " + normalize(s.get("text")) + " " for s in segments]
    locations = {}

    def exact(i, phrase):
        # Нормализация убрала знаки препинания. Вернёмся к исходным символам
        # по номеру слова, в том числе если конец цитаты — в следующей реплике.
        line = lines[i]
        needle = " " + phrase + " "
        if needle not in line:
            line += lines[i + 1][1:]
        first = line.count(" ", 0, line.index(needle))
        spans = [m.span() for m in re.finditer(r"[^\W_]+", segments[i]["text"])]
        if first >= len(spans):
            return i, None
        last = min(len(spans) - 1, first + phrase.count(" "))
        return i, (spans[first][0], spans[last][1])

    def index_words():
        # Индекс только для слов из задач и только при отсутствии однозначной цитаты.
        owners = set()
        for _, _, evidence, action, details in queries:
            owners.update(details)
            for word in evidence | action | details:
                locations[word] = set()
        for i, line in enumerate(lines):
            words = terms(line)
            if owners:
                words.update(owners & terms(normalize(segments[i].get("speaker"))))
            for word in words:
                if word in locations:
                    locations[word].add(i)

    def locate(quote, title, evidence, action, details):
        matches = []
        for phrase, keys in ((quote, evidence), (title, action)):
            if " " not in phrase or not keys:
                continue
            needle = " " + phrase + " "
            matches = [i for i, line in enumerate(lines) if needle in line]
            if not matches and phrase == quote:
                # Распознавание могло разрезать одну фразу на две реплики.
                first = " " + phrase.split()[0] + " "
                matches = [i for i in range(len(lines) - 1)
                           if first in lines[i] and needle in lines[i] + lines[i + 1][1:]]
            if len(matches) == 1:
                return exact(matches[0], phrase)
            if matches:
                break

        # При пересказе или повторе цитаты нужны несколько признаков.
        # Один срок или одно имя сами по себе не доказывают, где дали задачу.
        if not locations:
            index_words()
        candidates = set(matches)
        if not matches:
            seen = set()
            for word in action | evidence | details:
                candidates.update(seen & locations[word])
                seen.update(locations[word])
        best, index = 0, None
        for i in candidates:
            words = terms(lines[i])
            hits = len(words & evidence)
            main = len(words & action)
            extra = len((words | terms(normalize(segments[i].get("speaker")))) & details) if details else 0
            if not matches and hits < 2 and (main < 1 or main + extra < 2 or main * 3 < len(action)):
                continue
            score = 3 * hits + 2 * main + 2 * extra
            if score > best:
                best, index = score, i
            elif score == best:
                index = None  # при неоднозначности не отправляем к случайной реплике
        if index is None:
            return None
        return exact(index, phrase) if matches else (index, None)

    return [locate(*q) for q in queries]


def clean_title(text, limit=70):
    t = re.sub(r"\s+", " ", str(text or "")).strip().strip("\"'«»“”„ ").rstrip(".!")
    if t.lower() in ("название встречи", "встреча", "без названия", "..."):
        return ""
    return (t[:limit].rsplit(" ", 1)[0] if len(t) > limit else t).strip()


def clean_description(text, limit=260):
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if t in ("...", "описание"):
        return ""
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return t


def merge_results(parts):
    out = {"title": "", "description": "", "summary": [], **{k: [] for k in LISTS}}
    for p in parts:
        out["title"] = out["title"] or clean_title(p.get("title"))
        out["description"] = out["description"] or clean_description(p.get("description"))
    seen = {k: set() for k in LISTS}
    for p in parts:
        for line in p.get("summary") or []:
            if _norm(line) and _norm(line) not in {_norm(x) for x in out["summary"]}:
                out["summary"].append(line)
        for k in LISTS:
            for item in p.get(k) or []:
                if not isinstance(item, dict):
                    continue
                key = _norm(item.get(KEYS[k], ""))
                if key and key not in seen[k]:
                    seen[k].add(key)
                    out[k].append(item)
    return out


def analyze_transcript(transcript, llm, cancel_event=None, progress=None):
    """Итоги встречи. llm(system, user) -> dict. Для длинных текстов — по частям и общее резюме."""
    chunks = split_transcript(transcript)
    parts = []
    for i, chunk in enumerate(chunks):
        if cancel_event is not None and cancel_event.is_set():
            raise Cancelled("Анализ остановлен для встречи.")
        head = "Проанализируй расшифровку встречи. Верни JSON по схеме из системного сообщения."
        if len(chunks) > 1:
            head += f" Это часть {i + 1} из {len(chunks)}: анализируй только её."
        parts.append(llm(SYSTEM_PROMPT, head + "\n\nРАСШИФРОВКА:\n" + chunk))
        if progress:
            progress((i + 1) / len(chunks))
    merged = merge_results(parts)
    if len(chunks) > 1:
        bullets = [f"Часть {i + 1}: " + " ".join(map(str, p.get("summary") or [])) for i, p in enumerate(parts)]
        try:
            final = llm(MERGE_PROMPT, "РЕЗЮМЕ ЧАСТЕЙ:\n" + "\n".join(bullets))
            if final.get("summary"):
                merged["summary"] = [str(x) for x in final["summary"]]
            merged["title"] = clean_title(final.get("title")) or merged["title"]
            merged["description"] = clean_description(final.get("description")) or merged["description"]
        except Cancelled:
            raise
        except Exception:
            pass                                     # остаются объединённые резюме частей
    return merged
