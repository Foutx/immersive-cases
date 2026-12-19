"""Операции с карточками и их материалами."""

FIELDS = {
    "title": "Название",
    "initial_lead": "Исходная зацепка",
    "venue": "Площадка",
    "city": "Город",
    "country": "Страна",
    "creator": "Автор",
    "mechanic": "Механика",
    "insight": "Прикладной инсайт",
    "application_conditions": "Условия применения",
}


DRAFT_MARK = "[ИИ-черновик] "


def create_case(db, title, lead):
    return db.execute(
        "INSERT INTO cases(title, initial_lead) VALUES (?, ?)", (title, lead)
    ).lastrowid


def get_case(db, case_id):
    row = db.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
    if row is None:
        raise ValueError(f"Карточка №{case_id} не найдена.")
    return row


def update_case(db, case_id, changes):
    if not changes or not changes.keys() <= FIELDS.keys():
        raise ValueError("Укажите поля карточки для изменения.")
    assignments = ", ".join(f"{field} = ?" for field in changes)
    result = db.execute(
        f"UPDATE cases SET {assignments} WHERE id = ?", (*changes.values(), case_id)
    )
    if result.rowcount == 0:
        raise ValueError(f"Карточка №{case_id} не найдена.")


def save_source(db, case_id, url, evidence):
    get_case(db, case_id)
    db.execute(
        """INSERT INTO sources(case_id, url, evidence) VALUES (?, ?, ?)
           ON CONFLICT(case_id, url) DO UPDATE SET
               evidence = coalesce(excluded.evidence, sources.evidence)""",
        (case_id, url, evidence),
    )


def save_video(db, case_id, url, start, end, evidence=None):
    get_case(db, case_id)
    db.execute(
        """INSERT INTO videos(case_id, url) VALUES (?, ?)
           ON CONFLICT(case_id, url) DO NOTHING""",
        (case_id, url),
    )
    row = db.execute(
        "SELECT start_seconds, end_seconds FROM videos WHERE case_id = ? AND url = ?",
        (case_id, url),
    ).fetchone()
    start = row["start_seconds"] if start is None else start
    end = row["end_seconds"] if end is None else end
    if end is not None and (start is None or end <= start):
        raise ValueError("Конец эпизода должен быть позже указанного начала.")
    db.execute(
        "UPDATE videos SET start_seconds = ?, end_seconds = ? WHERE case_id = ? AND url = ?",
        (start, end, case_id, url),
    )
    if evidence:
        db.execute(
            """UPDATE videos SET match_evidence = ?, checked_at = CURRENT_TIMESTAMP
               WHERE case_id = ? AND url = ?""",
            (evidence, case_id, url),
        )


def delete_case(db, case_id):
    """Удалить карточку со всеми материалами. Найденные поиском ссылки остаются доступными."""
    get_case(db, case_id)
    for table in ("sources", "videos", "search_attempts", "curator_decisions", "finding_links", "discovery_imports"):
        db.execute(f"DELETE FROM {table} WHERE case_id = ?", (case_id,))
    db.execute("DELETE FROM cases WHERE id = ?", (case_id,))


def remove_video(db, case_id, url):
    get_case(db, case_id)
    if db.execute("DELETE FROM videos WHERE case_id = ? AND url = ?", (case_id, url)).rowcount == 0:
        raise ValueError("Такого видео в карточке нет.")


def record_attempt(db, case_id, lead, method, url=None, evidence=None):
    if evidence and not url:
        raise ValueError("Для записи признаков совпадения укажите ссылку на ролик.")
    if url:
        save_video(db, case_id, url, None, None, evidence)
    else:
        get_case(db, case_id)
    db.execute(
        """INSERT INTO search_attempts(case_id, lead, method, outcome, result_note)
           VALUES (?, ?, ?, ?, ?)""",
        (case_id, lead, method, "found" if url else "no_result", url),
    )


def search_history(db, case_id):
    return db.execute(
        "SELECT * FROM search_attempts WHERE case_id = ? ORDER BY id", (case_id,)
    ).fetchall()


def read_card(db, case_id):
    case = get_case(db, case_id)
    sources = db.execute(
        "SELECT * FROM sources WHERE case_id = ? ORDER BY id", (case_id,)
    ).fetchall()
    videos = db.execute(
        "SELECT * FROM videos WHERE case_id = ? ORDER BY id", (case_id,)
    ).fetchall()
    return case, sources, videos


def latest_decision(db, case_id):
    return db.execute(
        "SELECT * FROM curator_decisions WHERE case_id = ? ORDER BY id DESC LIMIT 1",
        (case_id,),
    ).fetchone()


def case_photos(db, case_id):
    return db.execute(
        "SELECT id, url, preview IS NOT NULL AS local FROM photos WHERE case_id=? ORDER BY id",
        (case_id,),
    ).fetchall()


def acceptance_gaps(case, sources, videos, photos=()):
    """Что ещё нужно для принятия кейса."""
    required = ("title", "venue", "city", "country", "mechanic", "insight")
    missing = [FIELDS[field] for field in required if not (case[field] or "").strip()]
    drafts = [FIELDS[field] for field in FIELDS if (case[field] or "").startswith(DRAFT_MARK)]
    if drafts:
        missing.append("Проверка и снятие пометки ИИ-черновика: " + ", ".join(drafts))
    if not sources:
        missing.append("Подтверждающий источник")
    if not videos and not photos:
        missing.append("Видео или фото")
    return missing


def accept_case(db, case_id, rationale):
    if not rationale or not rationale.strip():
        raise ValueError("Укажите причину принятия.")
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    case, sources, videos = read_card(db, case_id)
    missing = acceptance_gaps(case, sources, videos, case_photos(db, case_id))
    if missing:
        raise ValueError("Для принятия заполните: " + ", ".join(missing))
    latest = latest_decision(db, case_id)
    if latest and latest["decision"] == "accepted":
        return False
    db.execute(
        "INSERT INTO curator_decisions(case_id, decision, rationale) VALUES (?, 'accepted', ?)",
        (case_id, rationale),
    )
    return True


def accepted_count(db):
    return db.execute(
        """SELECT count(*) FROM curator_decisions
           WHERE decision = 'accepted' AND id IN (
               SELECT max(id) FROM curator_decisions GROUP BY case_id
           )"""
    ).fetchone()[0]
