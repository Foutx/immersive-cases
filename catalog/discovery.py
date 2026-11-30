"""Журнал поисковых запусков и перенос выбранных находок в каталог."""

import json
import re
from urllib.parse import urldefrag

from . import cards, web_search


def execute_query(db, run_id, query, purpose, parent_id, lookup):
    with db:
        query_id = db.execute(
            """INSERT INTO discovery_queries(run_id,query,purpose,parent_id,outcome)
               VALUES (?,?,?,?,'pending')""", (run_id, query, purpose, parent_id)
        ).lastrowid
    try:
        hits = lookup(query, purpose)
    except ValueError as error:
        with db:
            db.execute("UPDATE discovery_queries SET outcome='error',error=? WHERE id=?",
                       (str(error), query_id))
        return []
    saved = []
    with db:
        for hit in hits:
            url = urldefrag(hit.url).url
            db.execute("""INSERT INTO findings(run_id,url,title,snippet) VALUES (?,?,?,?)
                          ON CONFLICT(run_id,url) DO NOTHING""", (run_id, url, hit.title, hit.snippet))
            finding = db.execute("SELECT id FROM findings WHERE run_id=? AND url=?", (run_id, url)).fetchone()[0]
            db.execute("INSERT OR IGNORE INTO query_hits VALUES (?,?)", (query_id, finding))
            saved.append((finding, hit.title))
        db.execute("UPDATE discovery_queries SET outcome=? WHERE id=?", ("found" if saved else "empty", query_id))
    return saved


def leads(results):
    seen = set()
    for finding, title in results:
        # Музеи часто публикуют заголовки вида «Название работы | Площадка».
        parts = re.split(r"\s+[|–—-]\s+|\s*\|\s*", title)
        for part in reversed(parts):
            clue = part.strip()
            if 3 <= len(clue) <= 90 and clue.casefold() not in seen:
                seen.add(clue.casefold())
                yield finding, clue


def discover(db, topic, english=None, limit=5, lookup=web_search.search, translator=web_search.translate):
    if not 1 <= limit <= 12:
        raise ValueError("Лимит поиска должен быть от 1 до 12.")
    with db:
        run = db.execute("INSERT INTO discovery_runs(topic,provider) VALUES (?,'Exa MCP')", (topic,)).lastrowid
    if english is None:
        try:
            english = translator(topic)
        except ValueError as error:
            with db:
                db.execute("""INSERT INTO discovery_queries(run_id,query,purpose,outcome,error)
                              VALUES (?,?,'translation','error',?)""", (run, topic, str(error)))
    primary = [(f"{topic} — интерактивная инсталляция, проект художника или музея", "project")]
    if english:
        primary.extend([(f"{english} interactive installation artist museum", "project"),
                        (f'My visit to this exhibit: "{english}" visitor walkthrough video', "video")])
    else:
        primary.append((f"Я на выставке: {topic}. Видео посетителя", "video"))
    projects = []
    for query, purpose in primary[:limit]:
        found = execute_query(db, run, query, purpose, None, lookup)
        if purpose == "project":
            projects.extend(found)
    for (finding, clue), _ in zip(leads(projects), range(max(0, limit - len(primary)))):
        query = f"{clue} — {english or topic} visitor video walkthrough"
        execute_query(db, run, query, "video", finding, lookup)
    with db:
        db.execute("UPDATE discovery_runs SET finished=1 WHERE id=?", (run,))
    return run


def report(db, run):
    row = db.execute("SELECT * FROM discovery_runs WHERE id=?", (run,)).fetchone()
    if row is None:
        raise ValueError("Запуск не найден.")
    lines = [f"Поиск №{run} — {row['topic']} ({row['provider']})"]
    if not row["finished"]:
        lines.append("Выполнение не завершено.")
    queries = db.execute("SELECT * FROM discovery_queries WHERE run_id=? ORDER BY id", (run,))
    for q in queries:
        origin = f" по находке #{q['parent_id']}" if q["parent_id"] else ""
        lines.append(f"Запрос #{q['id']}{origin} [{q['outcome']}] {q['query']}")
        if q["error"]:
            lines.append(f"  {q['error']}")
    results = db.execute("""SELECT f.*, group_concat(h.query_id) AS queries FROM findings f
                            JOIN query_hits h ON h.finding_id=f.id WHERE f.run_id=?
                            GROUP BY f.id ORDER BY f.id""", (run,))
    for f in results:
        lines.append(f"#{f['id']} {f['title']} (запросы {f['queries']})\n  {f['url']}\n  {f['snippet']}")
    return "\n".join(lines)


def attach(db, source_ids, video_ids, case_id=None, title=None):
    if not source_ids and not video_ids:
        raise ValueError("Выберите хотя бы один источник или видео.")
    if set(source_ids) & set(video_ids):
        raise ValueError("Выберите для каждой находки один тип материала.")
    db.execute("BEGIN IMMEDIATE")
    selection = None
    if case_id is None:
        selection = json.dumps([title, sorted(set(source_ids)), sorted(set(video_ids))])
        previous = db.execute("SELECT case_id FROM discovery_imports WHERE selection=?", (selection,)).fetchone()
        if previous:
            return previous[0]
    for kind, ids in (("source", source_ids), ("video", video_ids)):
        for finding in dict.fromkeys(ids):
            row = db.execute("""SELECT f.url, r.topic FROM findings f JOIN discovery_runs r ON r.id=f.run_id
                                WHERE f.id=?""", (finding,)).fetchone()
            if row is None:
                raise ValueError(f"Находка #{finding} отсутствует.")
            if case_id is None:
                case_id = cards.create_case(db, title, row["topic"])
            if kind == "video":
                cards.save_video(db, case_id, row["url"], None, None)
            else:
                cards.save_source(db, case_id, row["url"], None)
            db.execute("INSERT OR IGNORE INTO finding_links VALUES (?,?,?)", (finding, case_id, kind))
    if selection:
        db.execute("INSERT INTO discovery_imports VALUES (?,?)", (selection, case_id))
    return case_id


def origins(db, case_id):
    return db.execute("""SELECT r.id AS run, q.query, f.url FROM finding_links l
                         JOIN findings f ON f.id=l.finding_id JOIN discovery_runs r ON r.id=f.run_id
                         JOIN query_hits h ON h.finding_id=f.id JOIN discovery_queries q ON q.id=h.query_id
                         WHERE l.case_id=? ORDER BY f.id,q.id""", (case_id,)).fetchall()
