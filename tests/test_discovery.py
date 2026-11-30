import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from catalog import cards, discovery
from catalog.storage import SCHEMA, open_catalog
from catalog.web_search import Hit, SearchError, fetch, parse_results


class DiscoveryTests(unittest.TestCase):
    def test_migration(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "catalog.sqlite3"
            with closing(sqlite3.connect(path)) as db:
                for sql in SCHEMA:
                    db.execute(sql)
                db.execute("PRAGMA user_version=1")
                db.execute("INSERT INTO cases(title, initial_lead) VALUES ('A','B')")
                db.execute("INSERT INTO videos(case_id,url) VALUES (1,'https://example.org/1')")
                db.execute("INSERT INTO curator_decisions(case_id,decision,rationale) VALUES (1,'accepted','ok')")
                db.commit()
                before = [db.execute(f"SELECT * FROM {table}").fetchall()
                          for table in ("cases", "videos", "curator_decisions")]
            with open_catalog(path) as db:
                after = [[tuple(row) for row in db.execute(f"SELECT * FROM {table}")]
                         for table in ("cases", "videos", "curator_decisions")]
                self.assertEqual(before, after)
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)

    def test_partial_search_and_repeat_import(self):
        hits = [Hit("https://example.org/watch?v=1", "Work | Musée des arts", "source"),
                Hit("https://example.org/watch?v=2", "Second", "clip")]
        replies = iter([hits, [], SearchError("HTTP 429"), hits])
        queries = []

        def lookup(query, purpose):
            queries.append(query)
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "run.db"
            with open_catalog(path) as db:
                run = discovery.discover(db, "Пол звучит от шагов", "Steps make music", 4, lookup)
            with open_catalog(path) as db:
                self.assertEqual(len(queries), 4)
                self.assertIn("Musée des arts", queries[-1])
                report = discovery.report(db, run)
                for token in ("empty", "error", "HTTP 429", "по находке #1", "1,4"):
                    self.assertIn(token, report)
                self.assertEqual(db.execute("SELECT count(*) FROM findings").fetchone()[0], 2)
                case_id = discovery.attach(db, [1], [2], title="Work")
            with open_catalog(path) as db:
                self.assertEqual(discovery.attach(db, [1], [2], title="Work"), case_id)
            with open_catalog(path) as db:
                discovery.attach(db, [1], [2], case_id=case_id)
                self.assertEqual(len(discovery.origins(db, case_id)), 4)
                case, sources, videos = cards.read_card(db, case_id)
                self.assertEqual((len(sources), len(videos)), (1, 1))
                self.assertIsNone(videos[0]["checked_at"])
                self.assertEqual(cards.accepted_count(db), 0)

    def test_provider_responses(self):
        def payload(body):
            return json.dumps({"id": 1, "result": {"content": [{"type": "text", "text": body}]}})
        self.assertEqual(parse_results(payload("No results found")), [])
        body = "Title: Work\nURL: https://example.org/work\nHighlights:\nAn interactive installation."
        self.assertEqual(parse_results("data: " + payload(body))[0].title, "Work")
        with self.assertRaises(SearchError):
            parse_results("<html>Error page</html>")
        for code in (401, 403, 429):
            with patch("catalog.web_search.urlopen", side_effect=HTTPError("url", code, "error", {}, None)):
                with self.assertRaisesRegex(SearchError, str(code)):
                    fetch("url")

