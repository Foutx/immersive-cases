import tempfile
import unittest
import unittest.mock
from pathlib import Path

from catalog import cards, enrich, llm
from catalog.storage import open_catalog


class EnrichTests(unittest.TestCase):
    def test_json_reply_parsing(self):
        self.assertEqual(llm.parse_json_reply('```json\n{"a": 1}\n```'), {"a": 1})
        with self.assertRaises(llm.LlmError):
            llm.parse_json_reply("не json")
        with self.assertRaises(llm.LlmError):
            llm.parse_json_reply("[1]")

    def test_missing_key(self):
        with tempfile.TemporaryDirectory() as temp:
            with unittest.mock.patch.dict("os.environ", {}, clear=True), \
                    unittest.mock.patch("catalog.llm.ENV_FILE", Path(temp) / ".env"):
                with self.assertRaisesRegex(llm.LlmError, "AITUNNEL_API_KEY"):
                    llm.ask_json([])

    def test_page_text_skips_scripts(self):
        text = enrich.page_text("<head><title>x</title></head><script>var a=1</script><p>Rain  Room</p>")
        self.assertEqual(text, "Rain Room")

    def test_enrich_draft_and_acceptance_guard(self):
        reply = {"original_title": "Rain Room", "russian_title": "Комната дождя", "venue": "Barbican",
                 "city": "Лондон", "country": "Великобритания", "mechanic": "Дождь останавливается над человеком.",
                 "insight": "Пространство объясняет правило первым шагом.", "notes": ["Проверить год показа"]}
        seen = {}

        def ask(messages, model):
            seen["prompt"] = messages[1]["content"]
            return reply

        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "e.db") as db:
                case_id = cards.create_case(db, "Rain Room", "дождь")
                cards.update_case(db, case_id, {"city": "Париж"})
                cards.save_source(db, case_id, "https://example.org/rain", None)
                cards.save_video(db, case_id, "https://example.org/v", 1, 5, "проверено")
                result = enrich.enrich(db, case_id, fetch=lambda url: "Rain Room text", ask=ask)
                case = cards.read_card(db, case_id)[0]
                self.assertEqual(case["city"], "Париж")  # заполненное не перезаписано
                self.assertTrue(case["venue"].startswith(cards.DRAFT_MARK))
                self.assertIn("Rain Room text", seen["prompt"])
                self.assertIn("https://example.org/v", seen["prompt"])
                self.assertIn("Оригинальное название", cards.read_card(db, case_id)[1][0]["evidence"])
                self.assertEqual(result["notes"], ["Проверить год показа"])
                with self.assertRaisesRegex(ValueError, "ИИ-черновика"):
                    cards.accept_case(db, case_id, "ok")
                self.assertEqual(cards.accepted_count(db), 0)
                cards.update_case(db, case_id, {f: "проверено" for f in enrich.FILLABLE})
                self.assertTrue(cards.accept_case(db, case_id, "ok"))  # таймкод не нужен
                self.assertEqual(cards.accepted_count(db), 1)
                enrich.enrich(db, case_id, fetch=lambda url: "x", ask=ask, overwrite=True)
                self.assertEqual(cards.read_card(db, case_id)[0]["city"], cards.DRAFT_MARK + "Лондон")

    def test_no_sources_and_unreachable(self):
        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "e.db") as db:
                case_id = cards.create_case(db, "A", "b")
                with self.assertRaisesRegex(ValueError, "нет источников"):
                    enrich.enrich(db, case_id)
                cards.save_source(db, case_id, "https://example.org/x", None)

                def broken(url):
                    raise ValueError("нет сети")
                with self.assertRaisesRegex(ValueError, "Ни один источник"):
                    enrich.enrich(db, case_id, fetch=broken, ask=lambda m, mo: {})

    def test_manual_text_when_site_is_down(self):
        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "e.db") as db:
                case_id = cards.create_case(db, "A", "b")
                cards.save_source(db, case_id, "https://example.org/x", None)

                def broken(url):
                    raise ValueError("таймаут")
                seen = {}

                def ask(messages, model):
                    seen["prompt"] = messages[1]["content"]
                    return {"original_title": "Orig", "venue": "Музей"}
                result = enrich.enrich(db, case_id, fetch=broken, ask=ask, manual_text="Вставленный текст")
                self.assertIn("Вставленный текст", seen["prompt"])
                self.assertEqual(len(result["failures"]), 1)
                self.assertIn("Orig", cards.read_card(db, case_id)[1][0]["evidence"])

    def test_snippet_fallback_when_page_unreachable(self):
        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "e.db") as db:
                db.execute("INSERT INTO discovery_runs(topic,provider) VALUES ('t','x')")
                db.execute("INSERT INTO findings(run_id,url,title,snippet) VALUES (1,'https://s.org/p','T','Фрагмент из выдачи')")
                case_id = cards.create_case(db, "A", "b")
                cards.save_source(db, case_id, "https://s.org/p", None)
                seen = {}

                def ask(messages, model):
                    seen["prompt"] = messages[1]["content"]
                    return {"venue": "V"}

                def broken(url):
                    raise ValueError("403")
                result = enrich.enrich(db, case_id, fetch=broken, ask=ask)
                self.assertIn("Фрагмент из выдачи", seen["prompt"])
                self.assertIn("только фрагмент", seen["prompt"])
                self.assertIn("использован фрагмент", result["failures"][0])

    def test_accept_without_timecode_needs_video(self):
        with tempfile.TemporaryDirectory() as temp:
            with open_catalog(Path(temp) / "e.db") as db:
                case_id = cards.create_case(db, "A", "b")
                cards.update_case(db, case_id, {f: "x" for f in ("venue", "city", "country", "mechanic", "insight")})
                cards.save_source(db, case_id, "https://example.org/s", None)
                with self.assertRaisesRegex(ValueError, "Видео"):
                    cards.accept_case(db, case_id, "ok")
                cards.save_video(db, case_id, "https://vimeo.com/12345678", None, None)
                self.assertTrue(cards.accept_case(db, case_id, "ok"))


if __name__ == "__main__":
    unittest.main()
