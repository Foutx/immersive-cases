"""Автоматический путь: поиск по теме → группировка находок по проектам → карточки → черновик от ИИ.

Карточки получаются черновиками: видео не отмечается просмотренным, кейс не принимается.
"""

from . import cards, discovery, enrich, llm, video_search, web_search

SYSTEM = (
    "Ты помогаешь исследователю отбирать реализованные иммерсивные проекты (инсталляции, интерактивные "
    "экспонаты, постановочные среды) из результатов веб-поиска. Используй только заголовки, ссылки и "
    "фрагменты из запроса. Ответ — один JSON-объект."
)

TASK = """Тема поиска: {topic}

Находки (id | заголовок | ссылка | фрагмент):
{rows}

Сгруппируй находки по РАЗНЫМ реальным проектам. Верни JSON {{"projects": [...]}}, где каждый проект:
- title: название работы в оригинальном написании;
- relevance: число 0-10, насколько реализованный проект совпадает с темой по механике;
- realized: true, если проект реально показан посетителям (а не концепт, статья про технологию или каталог);
- source_ids: id страниц, подтверждающих проект и место показа (сайт автора, музея, площадки, статья про него);
- video_ids: id находок, где главное содержание — видео этого проекта (YouTube, Vimeo, видеостраница).
Одна находка относится только к одному проекту и только к одному типу. Не включай находки, которые не относятся ни к одному проекту."""


def build_messages(topic, findings):
    rows = "\n".join(f"{f['id']} | {f['title']} | {f['url']} | {f['snippet'][:300]}" for f in findings)
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": TASK.format(topic=topic, rows=rows)}]


def triage(db, run, ask=llm.ask_json, model=None):
    """Вернуть проекты по убыванию релевантности. Идентификаторы проверяются по базе."""
    topic = db.execute("SELECT topic FROM discovery_runs WHERE id=?", (run,)).fetchone()[0]
    findings = db.execute("SELECT id,title,url,snippet FROM findings WHERE run_id=? ORDER BY id", (run,)).fetchall()
    if not findings:
        raise ValueError("В запуске нет находок для отбора.")
    valid = {f["id"] for f in findings}
    reply = ask(build_messages(topic, findings), model)
    used, projects = set(), []
    for item in reply.get("projects") or []:
        if not isinstance(item, dict) or not str(item.get("title") or "").strip() or item.get("realized") is False:
            continue
        sources = [i for i in item.get("source_ids") or [] if isinstance(i, int) and i in valid and i not in used]
        videos = [i for i in item.get("video_ids") or [] if isinstance(i, int) and i in valid
                  and i not in used and i not in sources]
        if not sources:
            continue
        used.update(sources, videos)
        try:
            relevance = float(item.get("relevance"))
        except (TypeError, ValueError):
            relevance = 0.0
        projects.append({"title": str(item["title"]).strip(), "relevance": relevance,
                         "sources": sources, "videos": videos})
    return sorted(projects, key=lambda p: -p["relevance"])


def run_auto(db, topic, english=None, limit=5, top=1, min_relevance=6.0, model=None,
             lookup=web_search.search, translator=web_search.translate, ask=llm.ask_json, fetch=enrich.fetch_page,
             raw_fetch=video_search.players.fetch_raw, checker=video_search.players.check):
    run = discovery.discover(db, topic, english, limit, lookup, translator)
    outcome = {"run": run, "cases": [], "skipped": [], "errors": []}
    try:
        projects = triage(db, run, ask, model)
    except ValueError as error:
        outcome["errors"].append(str(error))
        return outcome
    existing = {row[0].casefold() for row in db.execute("SELECT title FROM cases")}
    for project in projects:
        if len(outcome["cases"]) >= top:
            break
        if project["relevance"] < min_relevance:
            outcome["skipped"].append(f"{project['title']} — слабое совпадение ({project['relevance']:g})")
            continue
        if project["title"].casefold() in existing:
            outcome["skipped"].append(f"{project['title']} — карточка с таким названием уже есть")
            continue
        case_id = None
        try:
            case_id = discovery.attach(db, project["sources"], project["videos"], title=project["title"])
            db.commit()
            existing.add(project["title"].casefold())
            result = enrich.enrich(db, case_id, fetch=fetch, ask=ask, model=model)
            db.commit()
            found = video_search.run(db, case_id, lookup, raw_fetch, checker, ask, model)
            db.commit()
            outcome["cases"].append((case_id, project, result, found))
        except ValueError as error:
            db.rollback()
            note = f" (карточка №{case_id} создана без описания)" if case_id else ""
            outcome["errors"].append(f"{project['title']}: {error}{note}")
    return outcome


def summary(outcome):
    lines = [f"Поиск №{outcome['run']} (все находки: python -m catalog results {outcome['run']})"]
    for case_id, project, result, found in outcome["cases"]:
        lines.append(f"\nКарточка №{case_id}: {project['title']} (совпадение {project['relevance']:g}/10)")
        total = len(project["videos"]) + video_search.count_saved(found)
        lines.append(f"  Источников: {len(project['sources'])}, видео: {total}"
                     + ("" if total else " — ролик ещё нужно найти"))
        lines.append("  " + video_search.summary(found, case_id).replace("\n", "\n  "))
        lines.append("  " + enrich.summary(result, case_id).replace("\n", "\n  "))
    lines += [f"Пропущено: {s}" for s in outcome["skipped"]]
    lines += [f"Ошибка: {e}" for e in outcome["errors"]]
    if not outcome["cases"]:
        lines.append("Новых карточек не создано.")
    lines.append("\nОткрыть: python -m catalog show --id НОМЕР. Принятие кейса и проверка видео — за вами.")
    return "\n".join(lines)
