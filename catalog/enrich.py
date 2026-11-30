"""Черновое заполнение карточки по ссылкам на источники с помощью LLM.

Результат — черновик для проверки исследователем. Модуль не отмечает просмотр видео
и не принимает кейс.
"""

import re
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import cards, llm

DRAFT_MARK = cards.DRAFT_MARK
PAGE_LIMIT = 12_000
SOURCE_LIMIT = 4
FILLABLE = ("venue", "city", "country", "creator", "mechanic", "insight", "application_conditions")

SYSTEM = (
    "Ты помогаешь исследователю описывать реализованные иммерсивные проекты (инсталляции, интерактивные "
    "экспонаты, постановочные среды). Используй только текст источников из запроса. Ничего не выдумывай. "
    "Если сведения в источниках отсутствуют, возвращай null. Названия, имена авторов и площадок сохраняй "
    "в оригинальном написании. Описание пиши по-русски. Ответ — один JSON-объект."
)

SCHEMA_HINT = """Верни JSON с ключами:
- original_title: название работы в оригинальном написании или null;
- russian_title: общепринятое русское название или транслитерация, либо null;
- venue, city, country: площадка, город, страна показа (по-русски, площадка допускается в оригинале) или null;
- creator: автор или студия или null;
- mechanic: что посетитель видит, слышит или делает и за счёт чего возникает эффект (2-3 предложения) или null;
- insight: один конкретный приём, который можно перенести в другой проект, и какую задачу он решает, или null;
- application_conditions: известные сведения о пространстве, аудитории и оборудовании. Для каждого параметра,
  которого нет в источниках (высота потолка, тип проектора, бюджет, монтаж), напиши «не установлено»;
- notes: что в источниках противоречиво или требует проверки (список строк)."""


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head"}

    def __init__(self):
        super().__init__()
        self.parts, self.depth = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.depth += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if not self.depth and data.strip():
            self.parts.append(data.strip())


def page_text(raw, limit=PAGE_LIMIT):
    parser = _Text()
    parser.feed(raw)
    return re.sub(r"\s+", " ", " ".join(parser.parts))[:limit]


def fetch_page(url):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 ImmersiveCaseCatalog/0.1"})
    error = None
    for _ in range(3):
        try:
            with urlopen(request, timeout=60) as response:
                raw = response.read(2_000_001).decode("utf-8", errors="replace")
            return page_text(raw)
        except HTTPError as caught:
            error = caught
            break
        except (OSError, URLError) as caught:
            error = caught
    raise ValueError(f"не удалось открыть {url}: {error}")


def build_messages(case, pages, video_urls):
    blocks = [f"Рабочее название карточки: {case['title']}", f"Исходная зацепка: {case['initial_lead']}"]
    for url, text in pages:
        blocks.append(f"=== Источник {url}\n{text}")
    if video_urls:
        blocks.append("Ссылки на видео (содержимое не просмотрено, фактов из них не бери):\n" + "\n".join(video_urls))
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": "\n\n".join(blocks) + "\n\n" + SCHEMA_HINT}]


def clean(value):
    if isinstance(value, str) and value.strip() and value.strip().casefold() not in ("null", "none"):
        return value.strip()
    return None


def saved_snippet(db, url):
    row = db.execute("SELECT snippet FROM findings WHERE url=? AND trim(snippet)<>'' ORDER BY id DESC LIMIT 1",
                     (url,)).fetchone()
    return row[0] if row else None


def enrich(db, case_id, fetch=fetch_page, ask=llm.ask_json, overwrite=False, model=None, manual_text=None):
    case, sources, videos = cards.read_card(db, case_id)
    if not sources and not manual_text:
        raise ValueError("В карточке нет источников: добавьте ссылку командой add-source или attach.")
    pages, failures = [], []
    if manual_text:
        pages.append(("(текст страницы, вставленный исследователем)", manual_text[:PAGE_LIMIT]))
    for row in sources[:SOURCE_LIMIT]:
        try:
            pages.append((row["url"], fetch(row["url"])))
        except ValueError as error:
            snippet = saved_snippet(db, row["url"])
            if snippet:
                pages.append((row["url"] + " (страница не открылась, только фрагмент из поисковой выдачи)", snippet))
                failures.append(str(error) + " — использован фрагмент из выдачи")
            else:
                failures.append(str(error))
    if not pages:
        raise ValueError("Ни один источник не открылся: " + "; ".join(failures))
    reply = ask(build_messages(case, pages, [v["url"] for v in videos]), model)
    changes = {}
    for field in FILLABLE:
        value = clean(reply.get(field))
        if value and (overwrite or not (case[field] or "").strip()):
            changes[field] = DRAFT_MARK + value
    original = clean(reply.get("original_title"))
    russian = clean(reply.get("russian_title"))
    if original and sources:
        cards.save_source(db, case_id, sources[0]["url"], f"Оригинальное название: {original}"
                          + (f"; по-русски: {russian}" if russian and russian != original else ""))
    if changes:
        cards.update_case(db, case_id, changes)
    notes = reply.get("notes") if isinstance(reply.get("notes"), list) else []
    return {"changes": changes, "original_title": original, "russian_title": russian,
            "notes": [str(n) for n in notes], "failures": failures}


def summary(result, case_id):
    lines = [f"Карточка №{case_id}: черновик от ИИ сохранён, поля помечены «{DRAFT_MARK.strip()}»."]
    if result["original_title"]:
        lines.append(f"Оригинальное название: {result['original_title']}"
                     + (f" ({result['russian_title']})" if result["russian_title"] and result["russian_title"] != result["original_title"] else ""))
    lines.append("Заполнено: " + (", ".join(cards.FIELDS[f] for f in result["changes"]) or "ничего нового"))
    lines += [f"Проверить: {n}" for n in result["notes"]]
    lines += [f"Источник пропущен: {f}" for f in result["failures"]]
    lines.append("Видео не просмотрено и кейс не принят: это шаги исследователя и куратора.")
    return "\n".join(lines)
