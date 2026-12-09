import json
import unittest
from collections import Counter

from evaluation.perception_benchmark import MANIFEST, edits, score


class SpeechBenchmarkTests(unittest.TestCase):
    def test_manifest_and_script_preserving_scoring(self):
        cases = json.loads(MANIFEST.read_text())
        self.assertEqual(Counter(case["language"] for case in cases),
                         {"en": 16, "hi": 16, "hinglish": 16})
        self.assertEqual(len({case["id"] for case in cases}), 48)
        self.assertEqual(edits(["hello"], ["hello", "there"]), 1)
        case = {"reference": "ADI से १२ टिकट", "entities": ["rail:ADI"]}
        correct = score(case, "ADI से 12 टिकट।")
        wrong = score(case, "SBC से 21 टिकट।")
        self.assertEqual((correct["word_errors"], correct["entity_errors"], correct["numeric_correct"]), (0, 0, 1))
        self.assertEqual((wrong["word_errors"], wrong["entity_errors"], wrong["numeric_correct"]), (2, 1, 0))
        self.assertEqual(wrong["unexpected_critical_entities"], ["rail:SBC"])
