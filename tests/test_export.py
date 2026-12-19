import unittest
from tempfile import TemporaryDirectory
from pathlib import Path

from catalog import cards, export
from catalog.storage import open_catalog


class ExportTests(unittest.TestCase):
    def test_only_complete_cards_and_no_private_notes(self):
        with TemporaryDirectory() as folder, open_catalog(Path(folder) / "temp.db") as db:
            cid = cards.create_case(db, "Тест </script>", "PRIVATE_LEAD")
            cards.update_case(db, cid, {"venue": "Парк", "city": "Москва", "country": "Россия",
                                        "mechanic": "Шаг", "insight": "След на полу"})
            cards.save_source(db, cid, "https://example.org/project", None)
            self.assertEqual(export.collect(db), [])
            db.execute("INSERT INTO photos(case_id,url,preview) VALUES (?,?,?)",
                       (cid, "https://example.org/photo", b"phototest"))
            rows = export.collect(db)
            self.assertEqual(len(rows), 1)
            page = export.render(rows)
            self.assertIn("1 проект · 1 страна", page)
            self.assertIn("data:image/jpeg;base64,", page)
            self.assertNotIn("PRIVATE_LEAD", page)
            self.assertEqual(page.count("</script>"), 1)
            self.assertEqual(export.collect(db, accepted_only=True), [])
            cards.accept_case(db, cid, "Просмотрено")
            self.assertEqual(export.collect(db, accepted_only=True), rows)
