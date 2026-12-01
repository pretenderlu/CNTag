import _isolate  # noqa: F401
import unittest

from corpus_runner import load_cases, run_case


class CorpusTests(unittest.TestCase):
    """The corpus is the yardstick for scoring changes: nothing wrong may be
    auto-checked, and each case must keep the recall it declares."""

    def test_corpus_is_present(self):
        self.assertGreaterEqual(len(load_cases()), 10)

    def test_nothing_wrong_is_auto_checked(self):
        for case in load_cases():
            with self.subTest(case=case["name"]):
                result = run_case(case)
                self.assertEqual(result.wrong, [])

    def test_recall_does_not_regress(self):
        for case in load_cases():
            with self.subTest(case=case["name"]):
                result = run_case(case)
                self.assertGreaterEqual(result.recall, case.get("min_recall", 1.0),
                                        "\n".join(result.unchecked))


if __name__ == "__main__":
    unittest.main()
