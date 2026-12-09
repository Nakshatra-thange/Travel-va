import json
import unittest

from perception.sarvam import SarvamProvider
from perception.travel import BY_ID, keyterms


class VocabularyTests(unittest.TestCase):
    def test_sourced_ids_and_native_keyterm_limits(self):
        self.assertTrue({"rail:CSMT", "rail:NZM", "rail:SBC", "rail:LTT", "rail:ADI", "iata:DEL"} <= BY_ID.keys())
        for entry in BY_ID.values():
            self.assertTrue(entry.source.startswith("https://"))
        terms = keyterms()
        self.assertEqual(len(terms), len(set(terms)))
        self.assertLessEqual(len(terms), 50)
        self.assertTrue(all(0 < len(term) <= 64 for term in terms))
        self.assertNotIn("keyterms", SarvamProvider("test").query)
        self.assertEqual(json.loads(SarvamProvider("test", keyterms=terms).query["keyterms"]), list(terms))
        self.assertNotIn("Nizamabad", terms)
        self.assertNotIn("Shivaji Nagar", terms)


class NormalizationTests(unittest.TestCase):
    def test_mixed_script_and_numeric_values_are_preserved(self):
        from perception.normalize import normalize

        text = "  ＣＳＭＴ से DEL, ₹१,२३,४५६.५० पर ०३/१२ और -५ सीटें।  "
        self.assertEqual(normalize(text), "CSMT से DEL ₹123456.50 पर 03/12 और -5 सीटें")
        self.assertEqual(normalize("₹1,00 vs ₹100"), "₹1,00 vs ₹100")
        self.assertNotEqual(normalize("12"), normalize("21"))
        self.assertEqual(normalize("आठ और 8"), "आठ और 8")

    def test_normalization_options_and_raw_transcript(self):
        from perception.asr import Transcript
        from perception.normalize import Normalization, normalize
        from perception.service import TranscriptFeed

        self.assertEqual(normalize("Book, CSMT!", Normalization(False, False)), "Book, CSMT!")
        feed = TranscriptFeed()
        feed.publish(Transcript("final", "  Book, ＣＳＭＴ! "))
        event, = feed.snapshot()["finals"]
        self.assertEqual(event["raw"], "  Book, ＣＳＭＴ! ")
        self.assertEqual(event["normalized"], "book CSMT")
