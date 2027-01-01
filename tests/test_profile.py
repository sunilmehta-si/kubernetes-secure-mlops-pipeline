import tempfile
import unittest
from pathlib import Path

import pandas as pd

from secure_mlops.profile import read_profile, reference_profile


class ProfileTests(unittest.TestCase):
    def test_team_shares_and_reading_from_mlmodel(self):
        frame = pd.DataFrame({"label": ["billing"] * 3 + ["security"]})
        profile = reference_profile(frame)
        self.assertEqual(profile, {"tickets": 4, "teams": {"billing": 0.75, "security": 0.25}})
        self.assertNotIn("new_word_rate", profile)                       # needs the model and held-out tickets
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(read_profile(d))
            Path(d, "MLmodel").write_text("flavors: {}\nmetadata:\n  smlops_reference:\n    tickets: 4\n")
            self.assertEqual(read_profile(d), {"tickets": 4})

    def test_a_malformed_profile_is_refused_by_name_not_a_crash(self):
        # the server builds its live drift and accuracy checks from these values: a wrong shape must stop it at load,
        # with the file named, not crash it there with an AttributeError or fail every later /metrics scrape
        bad = ["metadata: [1, 2]\n", "metadata:\n  smlops_reference: [1]\n",
               "metadata:\n  smlops_reference:\n    teams: [billing]\n",
               "metadata:\n  smlops_reference:\n    teams: {billing: high}\n",
               "metadata:\n  smlops_reference:\n    teams: {billing: .nan}\n",
               "metadata:\n  smlops_reference:\n    new_word_rate: '0.06'\n",
               "metadata:\n  smlops_reference:\n    accuracy: 1.5\n",
               "metadata:\n  smlops_reference:\n    accuracy: true\n",
               "metadata: {smlops_reference: [\n"]
        for text in bad:
            with self.subTest(text=text), tempfile.TemporaryDirectory() as d:
                Path(d, "MLmodel").write_text(text)
                with self.assertRaisesRegex(ValueError, "MLmodel"):
                    read_profile(d)

    def test_an_mlmodel_file_nested_too_deeply_is_refused_by_name_not_a_crash(self):
        with tempfile.TemporaryDirectory() as d:        # PyYAML raises RecursionError for it, which is no YAMLError
            Path(d, "MLmodel").write_text("metadata: " + "[" * 5000 + "]" * 5000)
            with self.assertRaisesRegex(ValueError, "MLmodel is nested too deeply"):
                read_profile(d)

    def test_a_full_profile_reads_back(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "MLmodel").write_text("metadata:\n  smlops_reference:\n    tickets: 4\n    teams: {billing: 1}\n"
                                          "    new_word_rate: 0.06\n    accuracy: 0.95\n")
            self.assertEqual(read_profile(d), {"tickets": 4, "teams": {"billing": 1}, "new_word_rate": 0.06,
                                               "accuracy": 0.95})
