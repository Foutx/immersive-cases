"""Локальный сайт каталога: просмотр карточек, ролики с таймкодами, правка полей и приёмка.

Сервер слушает только 127.0.0.1 и работает с той же базой, что и командная строка.
"""

import json
import sqlite3
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import auto, cards, discovery, enrich, llm, players, video_search
from .storage import open_catalog

UI = Path(__file__).resolve().parent / "ui" / "index.html"
GOAL = 100
EDITABLE = ("title", "venue", "city", "country", "creator", "mechanic", "insight", "application_conditions")
ERRORS = (ValueError, llm.LlmError, sqlite3.Error, OSError)


def video_info(url):
    """Как показать ролик: платформа и идентификатор для встроенного плеера."""
    found = players.extract_videos(url)
    if found and found[0]["kind"] in ("youtube", "vimeo"):
        return {"kind": found[0]["kind"], "id": found[0]["id"], "code": found[0].get("code")}
    if urlsplit(url).path.lower().endswith((".mp4", ".webm")):
        return {"kind": "direct", "id": url}
    return {"kind": "link", "id": url}


def strip_mark(value):
    value = value or ""
    return value[len(cards.DRAFT_MARK):] if value.startswith(cards.DRAFT_MARK) else value


def photo_list(db, case_id):
    return [
        {"url": row["url"], "src": f"/photos/{row['id']}" if row["local"] else row["url"]}
        for row in cards.case_photos(db, case_id)
    ]


def status_of(case, sources, videos, decision, photos):
    if decision and decision["decision"] == "accepted":
        return "accepted"
    if not cards.acceptance_gaps(case, sources, videos, photos):
        return "ready"
    if any((case[f] or "").startswith(cards.DRAFT_MARK) for f in cards.FIELDS):
        return "draft"
    return "work"


def summary_row(db, case):
    _, sources, videos = cards.read_card(db, case["id"])
    photos = photo_list(db, case["id"])
    first = next((video_info(v["url"]) for v in videos), None)
    thumb = f"https://i.ytimg.com/vi/{first['id']}/mqdefault.jpg" if first and first["kind"] == "youtube" else None
    return {"id": case["id"], "title": case["title"], "venue": strip_mark(case["venue"]),
            "city": strip_mark(case["city"]), "country": strip_mark(case["country"]),
            "videos": len(videos), "photos": len(photos), "thumb": photos[0]["src"] if photos else thumb,
            "mechanic": strip_mark(case["mechanic"]), "creator": strip_mark(case["creator"]),
            "status": status_of(case, sources, videos, cards.latest_decision(db, case["id"]), photos)}


def state(db):
    rows = db.execute("SELECT * FROM cases ORDER BY id DESC").fetchall()
    return {"accepted": cards.accepted_count(db), "goal": GOAL, "cases": [summary_row(db, c) for c in rows]}


def card_json(db, case_id):
    case, sources, videos = cards.read_card(db, case_id)
    photos = photo_list(db, case_id)
    decision = cards.latest_decision(db, case_id)
    fields = {f: {"value": strip_mark(case[f]), "draft": (case[f] or "").startswith(cards.DRAFT_MARK)}
              for f in EDITABLE}
    return {
        "id": case_id, "initial_lead": case["initial_lead"], "fields": fields,
        "labels": {f: cards.FIELDS[f] for f in EDITABLE},
        "status": status_of(case, sources, videos, decision, photos),
        "photos": photos,
        "gaps": cards.acceptance_gaps(case, sources, videos, photos),
        "decision": dict(decision) if decision else None,
        "sources": [dict(s) for s in sources],
        "videos": [dict(v, **video_info(v["url"])) for v in videos],
        "attempts": [dict(a) for a in cards.search_history(db, case_id)],
        "origins": [dict(o) for o in discovery.origins(db, case_id)],
    }


def seconds(value):
    if value in (None, ""):
        return None
    number = int(value)
    if number < 0:
        raise ValueError("Таймкод не может быть отрицательным.")
    return number


def text_value(body, key, required=True):
    value = str(body.get(key) or "").strip()
    if required and not value:
        raise ValueError("Заполните поле: " + key)
    return value


def web_url(body, key="url"):
    value = text_value(body, key)
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or any(c.isspace() for c in value):
        raise ValueError("Укажите ссылку http:// или https://.")
    return value


def act(db, method, parts, body):
    """Выполнить запрос API и вернуть данные для ответа."""
    if method == "GET" and parts == ["state"]:
        return state(db)
    if parts[:1] == ["cases"] and len(parts) >= 2 and parts[1].isdigit():
        case_id = int(parts[1])
        action = parts[2:] and "/".join(parts[2:])
        if method == "GET" and not action:
            return card_json(db, case_id)
        if method == "POST":
            if action == "update":
                changes = {k: v for k, v in (body.get("fields") or {}).items() if k in EDITABLE}
                cards.update_case(db, case_id, {k: str(v).strip() for k, v in changes.items()})
            elif action == "photo":
                db.execute("INSERT INTO photos(case_id,url) VALUES (?,?) ON CONFLICT DO NOTHING",
                           (case_id, web_url(body)))
            elif action == "photo/remove":
                db.execute("DELETE FROM photos WHERE case_id=? AND url=?", (case_id, web_url(body)))
            elif action == "video":
                cards.save_video(db, case_id, web_url(body), seconds(body.get("start")), seconds(body.get("end")),
                                 text_value(body, "evidence", False) or None)
            elif action == "video/remove":
                cards.remove_video(db, case_id, web_url(body))
            elif action == "source":
                cards.save_source(db, case_id, web_url(body), text_value(body, "evidence", False) or None)
            elif action == "delete":
                cards.delete_case(db, case_id)
                return {"deleted": case_id}
            elif action == "accept":
                cards.accept_case(db, case_id, text_value(body, "reason"))
            elif action == "find-video":
                db.commit()
                return {"report": video_search.summary(video_search.run(db, case_id), case_id)}
            elif action == "enrich":
                db.commit()
                result = enrich.enrich(db, case_id, overwrite=bool(body.get("overwrite")))
                return {"report": enrich.summary(result, case_id)}
            else:
                raise LookupError
            return card_json(db, case_id)
    if method == "POST" and parts == ["auto"]:
        top = int(body.get("top") or 1)
        if not 1 <= top <= 5:
            raise ValueError("Количество кейсов — от 1 до 5.")
        db.commit()
        outcome = auto.run_auto(db, text_value(body, "topic"), text_value(body, "english", False) or None, 5, top)
        return {"report": auto.summary(outcome), "cases": [c[0] for c in outcome["cases"]]}
    raise LookupError


def make_handler(database, port):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def send(self, status, payload, content_type="application/json; charset=utf-8"):
            data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def safe(self):
            """Защита локального сервера: только свой хост и JSON в POST."""
            if self.headers.get("Host") not in allowed_hosts:
                self.send(403, {"error": "Недопустимый адрес."})
                return False
            origin = self.headers.get("Origin")
            if origin and urlsplit(origin).netloc not in allowed_hosts:
                self.send(403, {"error": "Запрос с чужого сайта."})
                return False
            return True

        def handle_api(self, method, raw=b''):
            body = {}
            if method == "POST":
                if "application/json" not in (self.headers.get("Content-Type") or ""):
                    return self.send(415, {"error": "Нужен JSON."})
                try:
                    body = json.loads(raw or b"{}")
                except (UnicodeDecodeError, json.JSONDecodeError):
                    return self.send(400, {"error": "Некорректный JSON."})
                if not isinstance(body, dict):
                    return self.send(400, {"error": "Ожидался объект JSON."})
            parts = [p for p in urlsplit(self.path).path.split("/") if p][1:]
            try:
                with open_catalog(database) as db:
                    self.send(200, act(db, method, parts, body))
            except LookupError:
                self.send(404, {"error": "Такого действия нет."})
            except ERRORS as error:
                self.send(400, {"error": str(error)})

        def do_GET(self):
            if not self.safe():
                return
            path = urlsplit(self.path).path
            if path in ("/", "/index.html"):
                return self.send(200, UI.read_bytes(), "text/html; charset=utf-8")
            if path.startswith("/photos/") and path[8:].isdigit():
                with open_catalog(database) as db:
                    row = db.execute("SELECT preview FROM photos WHERE id=?", (path[8:],)).fetchone()
                if row and row[0]:
                    return self.send(200, row[0], "image/jpeg")
                return self.send(404, {"error": "Фото не найдено."})
            if path.startswith("/api/"):
                return self.handle_api("GET")
            self.send(404, {"error": "Не найдено."})

        def do_POST(self):
            # На Windows закрытие сокета с непрочитанным телом может потерять ответ 403/415.
            length = self.headers.get("Content-Length", "0")
            if (self.headers.get("Transfer-Encoding") or not length.isascii()
                    or not length.isdigit() or len(length) > 16):
                self.close_connection = True
                return self.send(400, {"error": "Некорректная длина запроса."})
            if int(length) > 1_000_000:
                self.close_connection = True
                return self.send(413, {"error": "Слишком большой запрос."})
            raw = self.rfile.read(int(length))
            if self.safe():
                if urlsplit(self.path).path.startswith("/api/"):
                    self.handle_api("POST", raw)
                else:
                    self.send(404, {"error": "Не найдено."})

    return Handler


def serve(database, port=8765, open_browser=True):
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(database, port))
    url = f"http://127.0.0.1:{port}/"
    print(f"Каталог открыт: {url}\nОстановить: Ctrl+C")
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено.")
    finally:
        server.server_close()
