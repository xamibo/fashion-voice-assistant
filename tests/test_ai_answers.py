"""Answer-quality checks against the REAL Gemini agent (English, Hindi, Hinglish).

Skipped unless RUN_AI_EVALS=1 and GEMINI_API_KEY are set: these calls cost money and
answers vary run to run, so they are not part of the normal test run or CI.

    $env:RUN_AI_EVALS = "1"; python -m unittest tests.test_ai_answers -v

The cases live in tests/ai_cases.json. Each runs on a fresh copy of the sample catalogue.
A report with every reply is written to data/ai_eval_report.json for reading.
"""
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.ai import llm
from backend.ai.assistant import answer_message
from backend.core import database

CASES = json.loads((Path(__file__).with_name("ai_cases.json")).read_text(encoding="utf-8"))["cases"]
ENABLED = os.getenv("RUN_AI_EVALS") == "1" and llm.is_configured()
DEVANAGARI = re.compile(r"[\u0900-\u097F]")


def check(case, result):
    """List of problems with one reply (empty = pass)."""
    reply = result["reply"]
    low = reply.lower()
    problems = []
    if result.get("mode") != "agent":
        problems.append(f"answered by the fallback, not Gemini ({result.get('error', '')})")
    for options in case.get("must_include", []):
        if not any(o.lower() in low for o in options):
            problems.append(f"missing one of {options}")
    for bad in case.get("must_not_include", []):
        if bad.lower() in low:
            problems.append(f"contains {bad!r}")
    if case.get("tool") and case["tool"] not in result.get("tools", []):
        problems.append(f"did not use {case['tool']} (used {result.get('tools', [])})")
    share = len(DEVANAGARI.findall(reply)) / max(1, len(re.findall(r"\w", reply)))
    if case.get("script") == "devanagari" and share < 0.3:
        problems.append("expected a reply in Hindi (Devanagari)")
    if case.get("script") == "latin" and share > 0.3:
        problems.append("expected a reply in Latin script")
    return problems


@unittest.skipUnless(ENABLED, "Set RUN_AI_EVALS=1 and GEMINI_API_KEY to run the Gemini answer checks")
class GeminiAnswerTests(unittest.TestCase):
    report = []

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_db, self.old_data = database.DB_PATH, database.DATA_DIR
        database.DB_PATH = Path(self.temp_dir.name) / "ai-eval.db"
        self._url = patch("backend.core.database.database_url", return_value=f"sqlite:///{database.DB_PATH.as_posix()}")
        self._url.start()
        database.initialize_database()

    def tearDown(self):
        self._url.stop()
        database.DB_PATH, database.DATA_DIR = self.old_db, self.old_data
        self.temp_dir.cleanup()

    @classmethod
    def tearDownClass(cls):
        out = Path(database.DATA_DIR) / "ai_eval_report.json"
        out.write_text(json.dumps(cls.report, ensure_ascii=False, indent=2), encoding="utf-8")

    def test_cases(self):
        for case in CASES:
            with self.subTest(case["id"]):
                result = answer_message(case["message"], f"eval-{case['id']}")
                problems = check(case, result)
                self.report.append({"id": case["id"], "message": case["message"], "reply": result["reply"],
                                    "tools": result.get("tools", []), "problems": problems})
                self.assertEqual(problems, [], f"{case['id']}: {result['reply']}")


class CheckerTests(unittest.TestCase):
    """The checker itself (no Gemini needed)."""

    def test_checker(self):
        case = {"must_include": [["1899", "1,899"]], "must_not_include": ["50%"], "tool": "search_products",
                "script": "devanagari"}
        good = {"mode": "agent", "reply": "डेनिम जैकेट की कीमत ₹1,899 है।", "tools": ["search_products"]}
        self.assertEqual(check(case, good), [])
        bad = {"mode": "fallback", "reply": "The jacket is 50% off", "tools": []}
        self.assertEqual(len(check(case, bad)), 5)

    def test_cases_file_is_valid(self):
        ids = [c["id"] for c in CASES]
        self.assertEqual(len(ids), len(set(ids)))
        for c in CASES:
            self.assertTrue(c["message"].strip())
            self.assertIn(c.get("script", "latin"), {"latin", "devanagari"})
