import unittest

from scripts.research.tennis_live_journal_baseline import _expected_calibration_error


class TennisLiveJournalBaselineTests(unittest.TestCase):
    def test_calibrated_bins_have_zero_expected_calibration_error(self):
        self.assertEqual(
            _expected_calibration_error([0.5, 0.5], [1, 0]),
            0.0,
        )

    def test_expected_calibration_error_weights_each_populated_bin(self):
        # The 0.7-0.8 bin misses by 0.75 and the 0.8-0.9 bin by 0.15;
        # each bin has half the sample weight.
        self.assertAlmostEqual(
            _expected_calibration_error([0.75, 0.85], [0, 1]),
            0.45,
        )


if __name__ == "__main__":
    unittest.main()
