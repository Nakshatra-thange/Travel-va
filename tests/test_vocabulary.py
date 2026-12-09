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
