import json
import socket
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from catalog import cards, web
from catalog.storage import open_catalog


class WebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "w.db"
        with open_catalog(self.db) as db:
            case_id = cards.create_case(db, "Shadow Monsters", "тени")
            cards.update_case(db, case_id, {"venue": cards.DRAFT_MARK + "MoMA", "city": "Нью-Йорк", "country": "США",
                                            "mechanic": "m", "insight": "i"})
            cards.save_source(db, case_id, "https://example.org/s", None)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), web.make_handler(self.db, self.port))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.temp.cleanup()

    def call(self, path, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        head = {"Content-Type": "application/json"} if body is not None else {}
        head.update(headers or {})
        try:
            with urlopen(Request(self.base + path, data=data, headers=head), timeout=10) as r:
                return r.status, r.read()
        except HTTPError as error:
            return error.code, error.read()

    def test_page_and_state(self):
        status, page = self.call("/")
        self.assertEqual(status, 200)
        self.assertIn("<title>Кейсы</title>".encode(), page)
        status, data = self.call("/api/state")
        state = json.loads(data)
        self.assertEqual((state["accepted"], state["goal"], len(state["cases"])), (0, 100, 1))
        self.assertEqual(state["cases"][0]["status"], "draft")
        self.assertEqual(state["cases"][0]["venue"], "MoMA")

    def test_photo_replaces_video_for_review(self):
        self.call("/api/cases/1/update", {"fields": {"venue": "MoMA"}})
        photo = {"url": "https://example.org/photo.jpg"}
        for _ in range(2):
            card = json.loads(self.call("/api/cases/1/photo", photo)[1])
        self.assertEqual(len(card["photos"]), 1)
        self.assertEqual(card["status"], "ready")
        self.assertEqual(self.call("/api/cases/1/photo", {"url": "javascript:alert(1)"})[0], 400)
        removed = json.loads(self.call("/api/cases/1/photo/remove", photo)[1])
        self.assertEqual(removed["status"], "work")
        self.call("/api/cases/1/photo", photo)
        self.assertEqual(self.call("/api/cases/1/accept", {"reason": "Проверено по фото"})[0], 200)

    def test_edit_video_and_accept_flow(self):
        card = json.loads(self.call("/api/cases/1")[1])
        self.assertTrue(card["fields"]["venue"]["draft"])
        self.assertEqual(card["fields"]["venue"]["value"], "MoMA")
        self.assertIn("Видео", " ".join(card["gaps"]))
        status, data = self.call("/api/cases/1/accept", {"reason": "ok"})
        self.assertEqual(status, 400)
        self.assertIn("Для принятия заполните", json.loads(data)["error"])
        card = json.loads(self.call("/api/cases/1/update", {"fields": {"venue": "MoMA", "hack": "x"}})[1])
        self.assertFalse(card["fields"]["venue"]["draft"])
        status, data = self.call("/api/cases/1/video", {"url": "https://vimeo.com/12345678", "start": 15, "end": 40,
                                                       "evidence": "видно механику"})
        card = json.loads(data)
        video = card["videos"][0]
        self.assertEqual((video["kind"], video["id"], video["start_seconds"], video["end_seconds"]),
                         ("vimeo", "12345678", 15, 40))
        self.assertEqual(card["status"], "ready")
        self.assertEqual(self.call("/api/cases/1/video", {"url": "javascript:alert(1)"})[0], 400)
        self.assertEqual(self.call("/api/cases/1/video", {"url": "https://vimeo.com/12345678", "start": 50, "end": 40})[0], 400)
        card = json.loads(self.call("/api/cases/1/accept", {"reason": "сильный кейс"})[1])
        self.assertEqual(card["status"], "accepted")
        self.assertEqual(json.loads(self.call("/api/state")[1])["accepted"], 1)
        card = json.loads(self.call("/api/cases/1/video/remove", {"url": "https://vimeo.com/12345678"})[1])
        self.assertEqual(card["videos"], [])

    def test_delete_case(self):
        self.call("/api/cases/1/video", {"url": "https://vimeo.com/12345678"})
        self.call("/api/cases/1/update", {"fields": {"venue": "MoMA"}})
        self.call("/api/cases/1/accept", {"reason": "ok"})
        self.assertEqual(json.loads(self.call("/api/state")[1])["accepted"], 1)
        self.assertEqual(json.loads(self.call("/api/cases/1/delete", {})[1]), {"deleted": 1})
        state = json.loads(self.call("/api/state")[1])
        self.assertEqual((state["cases"], state["accepted"]), ([], 0))
        self.assertEqual(self.call("/api/cases/1")[0], 400)
        self.assertEqual(self.call("/api/cases/1/delete", {})[0], 400)
        with open_catalog(self.db) as db:
            for table in ("sources", "videos", "search_attempts", "curator_decisions"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_embed_kinds(self):
        self.assertEqual(web.video_info("https://youtu.be/dQw4w9WgXcQ"), {"kind": "youtube", "id": "dQw4w9WgXcQ", "code": None})
        self.assertEqual(web.video_info("https://vimeo.com/1212595946/ab12cd34ef")["code"], "ab12cd34ef")
        self.assertEqual(web.video_info("https://x.org/a.mp4")["kind"], "direct")
        self.assertEqual(web.video_info("https://facebook.com/v/1")["kind"], "link")

    def test_protection(self):
        self.assertEqual(self.call("/api/state", headers={"Host": "evil.com"})[0], 403)
        self.assertEqual(self.call("/api/cases/1/accept", {"reason": "x"}, {"Origin": "https://evil.com"})[0], 403)
        request = Request(self.base + "/api/cases/1/update", data=b"{}", headers={"Content-Type": "text/plain"})
        with self.assertRaises(HTTPError) as caught:
            urlopen(request, timeout=10)
        self.assertEqual(caught.exception.code, 415)
        self.assertEqual(self.call("/api/cases/99")[0], 400)
        self.assertEqual(self.call("/api/nothing")[0], 404)


if __name__ == "__main__":
    unittest.main()
