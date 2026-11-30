"""Поиск роликов для известного проекта: встроенные плееры, затем целевой поиск по названию и месту.

Порядок: 1) плееры на страницах источников; 2) если у карточки всё ещё нет видео — запросы по названию,
автору, площадке и городу (включая формулировки посетителя); 3) проверка доступности; 4) оценка совпадения
по заголовку. Содержимое роликов не просматривается.
"""

from urllib.parse import urlsplit

from . import cards, llm, players, web_search

PLATFORMS = ("youtube.com", "youtu.be", "vimeo.com", "vimeopro.com", "facebook.com", "instagram.com",
             "tiktok.com", "rutube.ru", "vk.com", "dailymotion.com", "bilibili.com")
MAX_QUERIES, MAX_PAGES, MAX_CHECKS, MAX_SAVED, MIN_MATCH = 4, 6, 12, 3, 5


def facts(case, sources):
    clean = lambda v: (v or "").replace(cards.DRAFT_MARK, "").strip()
    data = {k: clean(case[k]) for k in ("title", "creator", "venue", "city", "country", "mechanic")}
    notes = [s["evidence"] for s in sources if s["evidence"]]
    data["source_notes"] = " ".join(notes)
    return data


def template_queries(data):
    title, extra = data["title"], " ".join(x for x in (data["venue"], data["city"]) if x)
    queries = [f'"{title}" {data["creator"]} video'.replace("  ", " "),
               f"{title} {extra} installation video".replace("  ", " "),
               f"{title} {data['city']} visitors interactive installation".replace("  ", " ")]
    return list(dict.fromkeys(q.strip() for q in queries))


def make_queries(data, ask, model):
    prompt = ("Составь до 4 коротких поисковых запросов для поиска видео этого реализованного проекта на "
              "YouTube, Vimeo и в соцсетях. Включи оригинальное и местное название, варианты написания автора, "
              "город и формулировку от лица посетителя (что делал человек). Используй только эти данные, "
              "ничего не выдумывай. Ответ — JSON {\"queries\": [...]}.\n"
              + "\n".join(f"{k}: {v}" for k, v in data.items() if v))
    try:
        reply = ask([{"role": "user", "content": prompt}], model)
        queries = [str(q).strip() for q in reply.get("queries") or [] if str(q).strip()]
    except ValueError:
        queries = []
    return list(dict.fromkeys(queries or template_queries(data)))[:MAX_QUERIES]


def is_platform(url):
    host = (urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in PLATFORMS)


def rate(data, candidates, ask, model):
    """Оценка совпадения по заголовкам. Возвращает {индекс: (оценка, причина)} или {} при сбое."""
    rows = "\n".join(f"{i} | {c['url']} | {c['title']} | {c['snippet'][:200]} | {c['note']}"
                     for i, c in enumerate(candidates))
    prompt = ("Проект:\n" + "\n".join(f"{k}: {v}" for k, v in data.items() if v) +
              "\n\nКандидаты в ролики (индекс | ссылка | заголовок | фрагмент | проверка):\n" + rows +
              "\n\nОцени от 0 до 10, насколько каждый кандидат вероятно показывает именно этот проект на "
              "этой площадке. Опирайся только на заголовок и фрагмент. Если ролик явно показывает тот же проект (название и автор совпадают), но площадка в заголовке не названа, "
              "оценка 6–8: у проекта бывает несколько показов. Низкая оценка — если это другой проект, другой автор или "
              "явно другая площадка. Ответ — JSON {\"ratings\": [{\"i\": индекс, \"match\": число, \"reason\": \"...\"}]}.")
    try:
        reply = ask([{"role": "user", "content": prompt}], model)
    except ValueError:
        return {}
    ratings = {}
    for item in reply.get("ratings") or []:
        try:
            i, score = int(item["i"]), float(item["match"])
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= i < len(candidates):
            ratings[i] = (score, str(item.get("reason") or "")[:160])
    return ratings


def search_videos(db, case_id, search=web_search.search, fetch=players.fetch_raw, checker=players.check,
                  ask=llm.ask_json, model=None):
    case, sources, videos = cards.read_card(db, case_id)
    data = facts(case, sources)
    known = {v["url"] for v in videos}
    result = {"queries": [], "saved": [], "rejected": [], "errors": []}
    candidates, seen, pages = [], set(), 0

    def add(video, title, snippet, via, hit_url):
        key = (video["kind"], video["id"]) if video["kind"] != "social" else video["url"]
        if key in seen or video["url"] in known:
            return
        seen.add(key)
        candidates.append(dict(video, title=title, snippet=snippet, via=via, hit_url=hit_url))

    for query in make_queries(data, ask, model):
        result["queries"].append(query)
        try:
            hits = search(query, "video")
        except ValueError as error:
            result["errors"].append(f"Запрос «{query}»: {error}")
            if web_search.is_rate_limit(error) or web_search.LIMIT_HINT == str(error):
                break  # дальше упираться в лимит бессмысленно
            continue
        for hit in hits:
            if is_platform(hit.url):
                found = players.extract_videos(hit.url)
                video = found[0] if found else {"kind": "social", "id": hit.url, "url": hit.url}
                add(video, hit.title, hit.snippet, f"запрос «{query}»", hit.url)
            elif pages < MAX_PAGES:
                pages += 1
                try:
                    for video in players.extract_videos(fetch(hit.url), direct=False):
                        add(video, hit.title, hit.snippet, f"плеер на странице {hit.url} (запрос «{query}»)", hit.url)
                except ValueError as error:
                    result["errors"].append(str(error))
    candidates = candidates[:MAX_CHECKS]
    for c in candidates:
        state = checker(c)
        c["status"], c["note"] = state["status"], state["note"]
    alive = [c for c in candidates if c["status"] not in ("unavailable", "restricted")]
    result["rejected"] += [dict(c, reason=c["note"]) for c in candidates if c not in alive]
    ratings = rate(data, alive, ask, model) if alive else {}
    for i, c in enumerate(alive):
        score, reason = ratings.get(i, (None, "не оценено ИИ"))
        c["score"], c["reason"] = score, reason
    if ratings:
        chosen = sorted((c for c in alive if c["score"] is not None and c["score"] >= MIN_MATCH),
                        key=lambda c: -c["score"])[:MAX_SAVED]
    else:
        chosen = alive[:MAX_SAVED]
    result["saved"] = chosen
    result["rejected"] += [dict(c, reason=f"низкое совпадение ({c['score']}): {c['reason']}")
                           for c in alive if c not in chosen and c["score"] is not None]
    lead = f"Поиск видео для «{data['title']}»"
    for c in chosen:
        score = f"; оценка совпадения {c['score']:g}/10 — {c['reason']}" if c["score"] is not None else "; совпадение не оценено"
        cards.record_attempt(db, case_id, lead, f"Найдено через {c['via']}; {c['note']}{score}", c["url"])
    for c in result["rejected"]:
        db.execute("""INSERT INTO search_attempts(case_id,lead,method,outcome,result_note)
                      VALUES (?,?,?,'no_result',?)""", (case_id, lead, f"Через {c['via']}; {c['reason']}", c["url"]))
    if not chosen:
        cards.record_attempt(db, case_id, lead, f"Запросов: {len(result['queries'])}; подходящих роликов нет")
    return result


def run(db, case_id, search=web_search.search, fetch=players.fetch_raw, checker=players.check,
        ask=llm.ask_json, model=None, use_search=True):
    embedded = players.find_players(db, case_id, fetch=fetch, checker=checker)
    searched = None
    if use_search and not cards.read_card(db, case_id)[2]:
        searched = search_videos(db, case_id, search, fetch, checker, ask, model)
    return {"embedded": embedded, "search": searched}


def count_saved(found):
    return len(found["embedded"]["saved"]) + (len(found["search"]["saved"]) if found["search"] else 0)


def summary(found, case_id):
    lines = [players.summary(found["embedded"], case_id)]
    s = found["search"]
    if s is None:
        return "\n".join(lines)
    lines.append(f"Целевой поиск: запросов — {len(s['queries'])}.")
    lines += [f"  «{q}»" for q in s["queries"]]
    for c in s["saved"]:
        mark = f"{c['score']:g}/10 — {c['reason']}" if c["score"] is not None else "не оценено"
        lines.append(f"Сохранено: {c['url']} — {c['note']}; совпадение {mark}\n    найдено через {c['via']}")
    for c in s["rejected"][:5]:
        lines.append(f"Отклонено: {c['url']} — {c['reason']}")
    if not s["saved"]:
        lines.append("Подходящих роликов не найдено.")
    lines += [f"Ошибка поиска: {e}" for e in s["errors"][:3]]
    return "\n".join(lines)
