import unittest

from evaluation.asr_accuracy import alignment, average, diagnostics, semantic_numbers


class AccuracyTests(unittest.TestCase):
    def test_explicit_edit_operations_and_empty_inputs(self):
        for ref, hyp, counts in [
            ("one two three", "one four", (1, 1, 0)), ("", "one two", (0, 0, 2)),
            ("one two", "", (0, 2, 0)), ("one", "one two", (0, 0, 1)),
        ]:
            result = alignment(ref.split(), hyp.split())
            self.assertEqual(tuple(result[k] for k in ("S", "D", "I")), counts)
            self.assertEqual(result["reference"], len(ref.split()))

    def test_micro_average_and_same_normalization_for_both_sides(self):
        rows = [diagnostics({"reference": "ADI!", "entities": ["rail:ADI"]}, "adi"),
                diagnostics({"reference": "A b c", "entities": []}, "A")]
        summary = average(rows)
        words = summary["scores"]["normalized"]["words"]
        self.assertEqual((words["D"], words["reference"], words["error_rate"]), (2, 4, .5))
        self.assertEqual(summary["entity_recall"], 1)

    def test_numbers_keep_value_and_order_and_do_not_count_english_do(self):
        self.assertEqual(semantic_numbers("३ सीटें और two passengers for 12/03"), ["3", "2", "12/03"])
        self.assertEqual(semantic_numbers("do not book"), [])
        self.assertEqual(semantic_numbers("do ticket"), ["2"])
        self.assertEqual(semantic_numbers("four thousand five hundred rupees"), ["4500"])
        self.assertNotEqual(semantic_numbers("12 seats and 21 tickets"), semantic_numbers("21 seats and 12 tickets"))
