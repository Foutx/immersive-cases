import tempfile
import unittest
from pathlib import Path

from catalog import cards, video_search
from catalog.storage import open_catalog
from catalog.web_search import Hit

OK = lambda v: {"status": "available", "note": "доступен"}


def setup(db):
    case_id = cards.create_case(db, "Shadow Monsters", "тени")
    cards.update_case(db, case_id, {"creator": "Philip Worthington", "city": "Нью-Йорк", "venue": "MoMA"})
    cards.save_source(db, case_id, "https://m.org/work", None)
    return case_id


class SearchTests(unittest.TestCase):
    def test_search_when_no_embedded_players(self):
        hits = [Hit("https://www.youtube.com/watch?v=aaaaaaaaaaa", "Shadow Monsters at MoMA", "kids play"),
                Hit("https://www.youtube.com/watch?v=bbbbbbbbbbb", "Other cat video", "cats"),
                Hit("https://blog.org/visit", "My visit", "blog"),
                Hit("https://www.youtube.com/watch?v=ddddddddddd", "Dead one", "x")]
        blog = '<iframe src="https://player.vimeo.com/video/55555555"></iframe>'

        def checker(v):
            return {"status": "unavailable", "note": "HTTP 404"} if v["id"] == "ddddddddddd" else OK(v)

        def ask(messages, model):
            text = messages[0]["content"]
            if "Оцени" in text:
                lines = [l for l in text.splitlines() if " | " in l and l[0].isdigit()]
                out = []
                for line in lines:
                    i = int(line.split(" | ")[0])
                    out.append({"i": i, "match": 2 if "cat" in line.lower() else 9, "reason": "r"})
                return {"ratings": out}
            return {"queries": ["Shadow Monsters Worthington MoMA"]}

        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "v.db") as db:
                case_id = setup(db)
                found = video_search.run(db, case_id, search=lambda q, p: hits,
                                         fetch=lambda u: blog if "blog" in u else "<p>none</p>",
                                         checker=checker, ask=ask)
                urls = [c["url"] for c in found["search"]["saved"]]
                self.assertEqual(sorted(urls), ["https://vimeo.com/55555555",
                                                "https://www.youtube.com/watch?v=aaaaaaaaaaa"])
                reasons = " ".join(c["reason"] for c in found["search"]["rejected"])
                self.assertIn("низкое совпадение", reasons)
                self.assertIn("HTTP 404", reasons)
                videos = cards.read_card(db, case_id)[2]
                self.assertEqual(len(videos), 2)
                self.assertTrue(all(v["checked_at"] is None for v in videos))
                history = " ".join(a["method"] for a in cards.search_history(db, case_id))
                self.assertIn("https://blog.org/visit", history)
                self.assertIn("Shadow Monsters Worthington MoMA", video_search.summary(found, case_id))
                self.assertEqual(cards.accepted_count(db), 0)

    def test_fallback_without_llm_and_nothing_found(self):
        def broken(messages, model):
            raise ValueError("нет ключа")

        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "v.db") as db:
                case_id = setup(db)
                found = video_search.run(db, case_id, search=lambda q, p: [], fetch=lambda u: "", checker=OK, ask=broken)
                self.assertGreaterEqual(len(found["search"]["queries"]), 2)
                self.assertEqual(found["search"]["saved"], [])
                self.assertEqual(cards.search_history(db, case_id)[-1]["outcome"], "no_result")
                hits = [Hit("https://vimeo.com/12345678", "Shadow Monsters", "x")]
                found = video_search.run(db, case_id, search=lambda q, p: hits, fetch=lambda u: "", checker=OK, ask=broken)
                self.assertEqual(found["search"]["saved"][0]["score"], None)  # не оценено — сохранено как непроверенное

    def test_search_skipped_when_embedded_found(self):
        page = '<iframe src="https://player.vimeo.com/video/99999999"></iframe>'
        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "v.db") as db:
                case_id = setup(db)
                called = []
                found = video_search.run(db, case_id, search=lambda q, p: called.append(q) or [],
                                         fetch=lambda u: page, checker=OK, ask=lambda m, mo: {})
                self.assertIsNone(found["search"])
                self.assertEqual(called, [])

    def test_stops_on_rate_limit_and_explains(self):
        from catalog import web_search
        calls = []

        def limited(query, purpose):
            calls.append(query)
            raise web_search.SearchError(web_search.LIMIT_HINT)

        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "v.db") as db:
                case_id = setup(db)
                found = video_search.run(db, case_id, search=limited, fetch=lambda u: "", checker=OK,
                                         ask=lambda m, mo: {"queries": ["a", "b", "c"]})
                self.assertEqual(len(calls), 1)
                self.assertIn(".env", found["search"]["errors"][0])
        self.assertTrue(web_search.is_rate_limit(web_search.SearchError("You've hit Exa's free MCP rate limit.")))


if __name__ == "__main__":
    unittest.main()
