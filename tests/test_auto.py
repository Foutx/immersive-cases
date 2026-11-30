import tempfile
import unittest
from pathlib import Path

from catalog import auto, cards
from catalog.storage import open_catalog
from catalog.web_search import Hit


def lookup(query, purpose):
    return [Hit("https://a.org/musical", "Musical Bodies | Studio", "floor music"),
            Hit("https://a.org/tour", "Tour video", "video"),
            Hit("https://b.org/other", "Other Work", "x"),
            Hit("https://c.org/concept", "Concept", "idea")]


def first_id(messages):
    rows = messages[-1]["content"].split("(id | заголовок | ссылка | фрагмент):\n")[1]
    return int(rows.split(" | ")[0])


class AutoTests(unittest.TestCase):
    def test_full_path_validates_ids_and_never_accepts(self):
        def ask(messages, model):
            if "Сгруппируй" in messages[-1]["content"]:
                b = first_id(messages)
                return {"projects": [
                    {"title": "Musical Bodies", "relevance": 9, "realized": True, "source_ids": [b, 999], "video_ids": [b + 1, b]},
                    {"title": "Other Work", "relevance": 4, "realized": True, "source_ids": [b + 2], "video_ids": []},
                    {"title": "Concept", "relevance": 9, "realized": False, "source_ids": [b + 3], "video_ids": []},
                    {"title": "No sources", "relevance": 9, "realized": True, "source_ids": [], "video_ids": [b + 1]}]}
            return {"original_title": "Musical Bodies", "venue": "The Met", "city": "Нью-Йорк", "country": "США"}

        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "a.db") as db:
                out = auto.run_auto(db, "тема", "topic", 4, 2, 6, lookup=lookup, ask=ask,
                                    fetch=lambda url: "page text", raw_fetch=lambda url: "")
                self.assertEqual(len(out["cases"]), 1)
                case, sources, videos = cards.read_card(db, out["cases"][0][0])
                self.assertEqual((len(sources), len(videos)), (1, 1))
                self.assertTrue(case["venue"].startswith(cards.DRAFT_MARK))
                self.assertIsNone(videos[0]["checked_at"])
                self.assertEqual(cards.accepted_count(db), 0)
                self.assertTrue(any("слабое" in s for s in out["skipped"]))
                text = auto.summary(out)
                self.assertIn("Карточка №", text)
                again = auto.run_auto(db, "тема", "topic", 4, 2, 6, lookup=lookup, ask=ask,
                                      fetch=lambda url: "page text", raw_fetch=lambda url: "")
                self.assertEqual(again["cases"], [])
                self.assertTrue(any("уже есть" in s for s in again["skipped"]))

    def test_enrich_failure_is_reported_and_next_project_continues(self):
        def ask(messages, model):
            if "Сгруппируй" in messages[-1]["content"]:
                b = first_id(messages)
                return {"projects": [
                    {"title": "A", "relevance": 9, "realized": True, "source_ids": [b], "video_ids": []},
                    {"title": "B", "relevance": 8, "realized": True, "source_ids": [b + 2], "video_ids": []}]}
            if "floor music" in messages[-1]["content"]:
                raise ValueError("модель недоступна")
            return {"venue": "V"}

        def fetch(url):
            if "musical" in url:
                raise ValueError("таймаут")
            return "ok"

        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "a.db") as db:
                out = auto.run_auto(db, "тема", "topic", 4, 2, 6, lookup=lookup, ask=ask, fetch=fetch, raw_fetch=lambda url: "")
                self.assertEqual(len(out["cases"]), 1)
                self.assertEqual(len(out["errors"]), 1)
                self.assertIn("создана без описания", out["errors"][0])

    def test_recreate_after_delete(self):
        def ask(messages, model):
            if "Сгруппируй" in messages[-1]["content"]:
                b = first_id(messages)
                return {"projects": [{"title": "A", "relevance": 9, "realized": True, "source_ids": [b], "video_ids": []}]}
            return {"venue": "V"}

        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "a.db") as db:
                kwargs = dict(lookup=lookup, ask=ask, fetch=lambda u: "x", raw_fetch=lambda u: "")
                first = auto.run_auto(db, "тема", "topic", 4, 1, 6, **kwargs)
                cards.delete_case(db, first["cases"][0][0])
                self.assertEqual(db.execute("SELECT count(*) FROM discovery_imports").fetchone()[0], 0)
                again = auto.run_auto(db, "тема", "topic", 4, 1, 6, **kwargs)
                self.assertEqual(len(again["cases"]), 1)


if __name__ == "__main__":
    unittest.main()
