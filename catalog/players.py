"""Поиск встроенных видеоплееров на страницах источников и проверка доступности роликов.

Ссылка найдена — не значит, что ролик можно посмотреть: доступность проверяется отдельно
(oEmbed у YouTube и Vimeo). Содержимое ролика не просматривается.
"""

import html
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from . import cards

HEADERS = {"User-Agent": "Mozilla/5.0 ImmersiveCaseCatalog/0.1"}
YOUTUBE = re.compile(r"(?:youtube(?:-nocookie)?\.com/(?:embed/|shorts/|v/|watch\?(?:[^\"'<>\s]*?&)?v=)|youtu\.be/)"
                     r"([A-Za-z0-9_-]{11})")
VIMEO = re.compile(r"(?:player\.vimeo\.com/video/|vimeo(?:pro)?\.com/(?:[\w-]+/)*?)(\d{6,12})")
DIRECT = re.compile(r"https?://[^\s\"'<>\\]+?\.(?:mp4|webm|m3u8)(?:\?[^\s\"'<>\\]*)?", re.I)
OEMBED = {"youtube": "https://www.youtube.com/oembed?format=json&url=",
          "vimeo": "https://vimeo.com/api/oembed.json?url="}
MAX_VIDEOS = 5
SERVICE_FILE = re.compile(r"favicon|icon|logo|sprite|loader|spinner|placeholder|background|[/_-]bg[._-]|"
                          r"mu-plugins|/themes/|/assets/|/static/|cursor|button|banner", re.I)
MAX_DIRECT = 2
ORDER = {"youtube": 0, "vimeo": 0, "direct": 1}


def canonical(kind, video_id, code=None):
    if kind == "vimeo":
        return f"https://vimeo.com/{video_id}" + (f"/{code}" if code else "")
    return f"https://www.youtube.com/watch?v={video_id}"


def vimeo_code(tail):
    """Код скрытого ролика Vimeo: .../ID/код или ...ID?h=код."""
    match = re.match(r"/([0-9a-f]{8,12})\b", tail) or re.match(r"\?(?:[^\"'<>\s]*?&)?h=([0-9a-f]{8,12})", tail)
    return match.group(1) if match else None


def extract_videos(raw, direct=True):
    """Вернуть уникальные ролики страницы в порядке появления: [{'kind','id','url'}]."""
    text = html.unescape(raw.replace("\\/", "/"))
    found = []
    for match in YOUTUBE.finditer(text):
        found.append((match.start(), "youtube", match.group(1), canonical("youtube", match.group(1)), None))
    for match in VIMEO.finditer(text):
        code = vimeo_code(text[match.end():match.end() + 80])
        found.append((match.start(), "vimeo", match.group(1), canonical("vimeo", match.group(1), code), code))
    for match in (DIRECT.finditer(text) if direct else ()):
        if SERVICE_FILE.search(match.group(0)):
            continue
        found.append((match.start(), "direct", match.group(0), match.group(0), None))
    unique, seen = [], {}
    for _, kind, video_id, url, code in sorted(found, key=lambda f: f[0]):
        key = (kind, video_id)
        if key not in seen:
            seen[key] = {"kind": kind, "id": video_id, "url": url, "code": code}
            unique.append(seen[key])
        elif code and not seen[key]["code"]:  # та же ссылка встретилась ещё раз, уже с кодом
            seen[key].update(url=url, code=code)
    return unique


def fetch_raw(url):
    try:
        with urlopen(Request(url, headers=HEADERS), timeout=30) as response:
            return response.read(2_000_001).decode("utf-8", errors="replace")
    except (OSError, URLError) as error:
        raise ValueError(f"не удалось открыть {url}: {error}") from error


def check(video):
    """Проверить доступность. Статусы: available, restricted, unavailable, unknown."""
    if video["kind"] not in OEMBED:
        return {"status": "unknown", "note": "доступность не проверялась"}
    try:
        request = Request(OEMBED[video["kind"]] + quote(video["url"], safe=""), headers=HEADERS)
        with urlopen(request, timeout=20) as response:
            data = json.loads(response.read(200_000).decode("utf-8", errors="replace"))
        title = str(data.get("title") or "")[:100]
        return {"status": "available", "note": f"доступен, название «{title}»" if title else "доступен"}
    except HTTPError as error:
        if error.code == 401:
            return {"status": "restricted", "note": "встраивание закрыто владельцем (HTTP 401)"}
        if error.code in (403, 404) and video["kind"] == "vimeo":
            return {"status": "unknown", "note": f"Vimeo не подтвердил ролик (HTTP {error.code}): возможно, он скрыт "
                                                 "или нужен код доступа; откройте ссылку и проверьте"}
        if error.code in (403, 404):
            return {"status": "unavailable", "note": f"недоступен или удалён (HTTP {error.code})"}
        return {"status": "unknown", "note": f"проверка не удалась (HTTP {error.code})"}
    except (OSError, URLError, ValueError) as error:
        return {"status": "unknown", "note": f"проверка не удалась: {error}"}


def find_players(db, case_id, fetch=fetch_raw, checker=check):
    """Найти ролики на страницах источников карточки и сохранить найденное вместе с путём."""
    case, sources, videos = cards.read_card(db, case_id)
    if not sources:
        raise ValueError("В карточке нет источников: нечего просматривать.")
    known = {v["url"] for v in videos}
    result = {"saved": [], "rejected": [], "known": [], "errors": [], "pages": 0, "skipped": 0}
    candidates, seen = [], set()
    for source in sources:
        try:
            page = fetch(source["url"])
        except ValueError as error:
            result["errors"].append(str(error))
            continue
        result["pages"] += 1
        for video in extract_videos(page):
            key = (video["kind"], video["id"])
            if key not in seen:
                seen.add(key)
                candidates.append(dict(video, page=source["url"]))
    candidates.sort(key=lambda v: ORDER[v["kind"]])  # платформы раньше прямых файлов; порядок на странице сохраняется
    direct_saved = 0
    for video in candidates:
        if video["url"] in known:
            result["known"].append(dict(video, note="уже в карточке"))
            continue
        if len(result["saved"]) >= MAX_VIDEOS or (video["kind"] == "direct" and direct_saved >= MAX_DIRECT):
            result["skipped"] += 1
            continue
        video.update(checker(video))
        if video["status"] in ("unavailable", "restricted"):
            result["rejected"].append(video)
        else:
            result["saved"].append(video)
            direct_saved += video["kind"] == "direct"
    lead = f"Встроенные ролики на страницах источников карточки «{case['title']}»"
    for video in result["saved"]:
        method = f"Встроенный плеер ({video['kind']}) на странице {video['page']}; {video['note']}"
        cards.record_attempt(db, case_id, lead, method, video["url"])
    for video in result["rejected"]:
        db.execute("""INSERT INTO search_attempts(case_id,lead,method,outcome,result_note)
                      VALUES (?,?,?,'no_result',?)""",
                   (case_id, lead, f"Встроенный плеер ({video['kind']}) на странице {video['page']}; "
                                   f"{video['note']}", video["url"]))
    if not (result["saved"] or result["rejected"] or result["known"]):
        cards.record_attempt(db, case_id, lead, f"Просмотрено страниц источников: {result['pages']}; "
                                               "встроенных роликов нет")
    return result


def summary(result, case_id):
    lines = [f"Карточка №{case_id}: просмотрено страниц источников — {result['pages']}."]
    for label, key in (("Сохранено", "saved"), ("Уже было в карточке", "known"),
                       ("Не сохранено (ролик не открывается)", "rejected")):
        for video in result[key]:
            lines.append(f"{label}: {video['url']} — {video['note']}\n    найдено на {video['page']}")
    if not any(result[k] for k in ("saved", "known", "rejected")):
        lines.append("Встроенных роликов не найдено: нужен отдельный поиск по названию и городу.")
    if result["skipped"]:
        lines.append(f"Не сохранено сверх лимита ({MAX_VIDEOS} роликов, из них {MAX_DIRECT} прямых файла): {result['skipped']}")
    lines += [f"Страница пропущена: {e}" for e in result["errors"]]
    lines.append("Содержимое роликов не просмотрено: таймкод и совпадение с проектом проверяет исследователь.")
    return "\n".join(lines)
