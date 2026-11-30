import tempfile
import unittest
from pathlib import Path

from catalog import cards, players
from catalog.storage import open_catalog

PAGE = """<p>Blog</p>
<iframe src="https://www.youtube.com/embed/dQw4w9WgXcQ?rel=0"></iframe>
<iframe src="https://player.vimeo.com/video/33929373?h=ab"></iframe>
<a href="https://youtu.be/dQw4w9WgXcQ">again</a>
<a href="https://youtube.com/watch?feature=x&amp;v=Ch-gYF1v3ls">w</a>
<video src="https://site.org/clip.mp4"></video>
<a href="https://vimeopro.com/bitforms/lozano-hemmer/video/33929373">pro</a>"""


class PlayerTests(unittest.TestCase):
    def test_extract(self):
        videos = players.extract_videos(PAGE)
        urls = [v["url"] for v in videos]
        self.assertEqual(urls, ["https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://vimeo.com/33929373",
                                "https://www.youtube.com/watch?v=Ch-gYF1v3ls", "https://site.org/clip.mp4"])
        self.assertEqual(players.extract_videos("<p>нет роликов</p>"), [])

    def test_find_saves_available_rejects_dead_and_keeps_path(self):
        def checker(video):
            if video["id"] == "Ch-gYF1v3ls":
                return {"status": "unavailable", "note": "недоступен или удалён (HTTP 404)"}
            return {"status": "available", "note": "доступен"} if video["kind"] != "direct" \
                else {"status": "unknown", "note": "доступность не проверялась"}

        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "p.db") as db:
                case_id = cards.create_case(db, "Work", "lead")
                cards.save_source(db, case_id, "https://blog.org/post", None)
                cards.save_source(db, case_id, "https://dead.org/", None)

                def fetch(url):
                    if "dead" in url:
                        raise ValueError("таймаут")
                    return PAGE
                result = players.find_players(db, case_id, fetch=fetch, checker=checker)
                self.assertEqual(len(result["saved"]), 3)
                self.assertEqual(len(result["rejected"]), 1)
                self.assertEqual(len(result["errors"]), 1)
                case, sources, videos = cards.read_card(db, case_id)
                self.assertEqual(len(videos), 3)
                self.assertTrue(all(v["checked_at"] is None for v in videos))
                history = " ".join(a["method"] for a in cards.search_history(db, case_id))
                self.assertIn("https://blog.org/post", history)
                self.assertIn("HTTP 404", history)
                again = players.find_players(db, case_id, fetch=fetch, checker=checker)
                self.assertEqual(len(again["saved"]), 0)
                self.assertEqual(len(again["known"]), 3)
                self.assertEqual(cards.accepted_count(db), 0)

    def test_no_players_logged(self):
        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "p.db") as db:
                case_id = cards.create_case(db, "Work", "lead")
                cards.save_source(db, case_id, "https://blog.org/post", None)
                result = players.find_players(db, case_id, fetch=lambda u: "<p>text</p>", checker=players.check)
                self.assertIn("нужен отдельный поиск", players.summary(result, case_id))
                self.assertEqual(cards.search_history(db, case_id)[0]["outcome"], "no_result")

    def test_platforms_first_and_direct_limit(self):
        page = "".join(f'<video src="https://s.org/c{i}.mp4"></video>' for i in range(4)) + \
            '<iframe src="https://player.vimeo.com/video/12345678"></iframe>'
        ok = lambda v: {"status": "available", "note": "доступен"}
        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "p.db") as db:
                case_id = cards.create_case(db, "W", "l")
                cards.save_source(db, case_id, "https://s.org/p", None)
                result = players.find_players(db, case_id, fetch=lambda u: page, checker=ok)
                kinds = [v["kind"] for v in result["saved"]]
                self.assertEqual(kinds, ["vimeo", "direct", "direct"])
                self.assertEqual(result["skipped"], 2)
                video_url = result["saved"][0]["url"]
                cards.remove_video(db, case_id, video_url)
                self.assertEqual(len(cards.read_card(db, case_id)[2]), 2)
                with self.assertRaises(ValueError):
                    cards.remove_video(db, case_id, video_url)

    def test_service_files_and_direct_flag(self):
        page = ('<link href="https://d.com/app/mu-plugins/x/assets/favicons/site.webm">'
                '<video src="https://d.com/uploads/clip.mp4"></video>'
                '<iframe src="https://player.vimeo.com/video/12345678"></iframe>')
        urls = [v["url"] for v in players.extract_videos(page)]
        self.assertEqual(urls, ["https://d.com/uploads/clip.mp4", "https://vimeo.com/12345678"])
        self.assertEqual([v["url"] for v in players.extract_videos(page, direct=False)], ["https://vimeo.com/12345678"])

    def test_vimeo_private_code_and_soft_404(self):
        page = ('<iframe src="https://player.vimeo.com/video/1212595946?h=ab12cd34ef&amp;title=0"></iframe>'
                '<a href="https://vimeo.com/55555555/0123456789">x</a>')
        videos = players.extract_videos(page)
        self.assertEqual([v["url"] for v in videos],
                         ["https://vimeo.com/1212595946/ab12cd34ef", "https://vimeo.com/55555555/0123456789"])
        self.assertEqual(videos[0]["code"], "ab12cd34ef")
        from unittest.mock import patch
        from urllib.error import HTTPError

        def not_found(*args, **kwargs):
            raise HTTPError("u", 404, "nf", {}, None)
        with patch("catalog.players.urlopen", not_found):
            self.assertEqual(players.check(videos[0])["status"], "unknown")
            self.assertEqual(players.check({"kind": "youtube", "id": "x", "url": "https://youtu.be/x"})["status"],
                             "unavailable")


if __name__ == "__main__":
    unittest.main()
