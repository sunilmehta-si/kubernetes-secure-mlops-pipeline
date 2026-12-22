import tempfile
import unittest

import pandas as pd

from secure_mlops.data import DataSpec, generate
from secure_mlops.dataset import fingerprint, read, split, text_overlap, write

FRAME = pd.DataFrame(generate(DataSpec(n=1000)))


class SplitTests(unittest.TestCase):
    def test_disjoint_stratified_and_deterministic(self):
        s = split(FRAME)
        ids = [set(d["ticket_id"]) for _, d in s.items()]
        self.assertEqual(sum(len(i) for i in ids), 1000)
        self.assertFalse(ids[0] & ids[1] or ids[0] & ids[2] or ids[1] & ids[2])
        self.assertEqual((len(s.train), len(s.validation), len(s.test)), (700, 150, 150))
        share = lambda d: d["label"].value_counts(normalize=True)   # noqa: E731
        self.assertLess((share(s.test) - share(FRAME)).abs().max(), 0.02)
        self.assertTrue(split(FRAME).test.equals(s.test))
        self.assertFalse(split(FRAME, seed=8).test.equals(s.test))
        with self.assertRaises(ValueError):
            split(FRAME, validation=0.6, test=0.5)

    def test_same_tickets_in_another_order_split_the_same_way(self):
        # an export or a combine step may hand over the same tickets in another order; a ticket must not move from
        # training into test because of it, or the test set stops being held out between runs
        shuffled = FRAME.sample(frac=1, random_state=3).reset_index(drop=True)
        for (name, a), (_, b) in zip(split(FRAME).items(), split(shuffled).items()):
            self.assertEqual(list(a["ticket_id"]), list(b["ticket_id"]), name)
            self.assertEqual(fingerprint(a), fingerprint(b), name)

    def test_fingerprint_identifies_content_not_order(self):
        shuffled = FRAME.sample(frac=1, random_state=1)[list(reversed(FRAME.columns))]
        self.assertEqual(fingerprint(shuffled), fingerprint(FRAME))
        changed = FRAME.copy()
        changed.loc[0, "text"] += "!"
        self.assertNotEqual(fingerprint(changed), fingerprint(FRAME))
        self.assertTrue(fingerprint(FRAME).startswith("sha256:"))

    def test_round_trip_keeps_fingerprints(self):
        s = split(FRAME)
        with tempfile.TemporaryDirectory() as d:
            prints = write(s, d)
            self.assertEqual(fingerprint(read(d, "test")), prints["test"])

    def test_overlap_is_measured(self):
        self.assertTrue(0.0 <= text_overlap(split(FRAME)) < 1.0)

    def test_overlap_counts_text_the_model_cannot_tell_apart(self):
        # the vectorizer lowercases and ignores spacing, so these are the same ticket to the model
        from secure_mlops.dataset import Splits
        row = {"ticket_id": "T1", "channel": "chat", "tier": "pro", "label": "technical"}
        train = pd.DataFrame([{**row, "text": "My router keeps dropping wifi"}])
        test = pd.DataFrame([{**row, "ticket_id": "T2", "text": " my router  KEEPS dropping wifi\n"},
                             {**row, "ticket_id": "T3", "text": "my camera keeps dropping wifi"}])
        self.assertEqual(text_overlap(Splits(train, train.iloc[:0], test)), 0.5)

    def test_overlap_ignores_punctuation_and_accents_as_the_vectorizer_does(self):
        # the vectorizer strips accents and keeps only words of two or more letters, so a comma, an exclamation mark,
        # an "é" or a stray "a" do not make a test ticket new to the model
        from secure_mlops.dataset import Splits
        row = {"ticket_id": "T1", "channel": "chat", "tier": "pro", "label": "technical"}
        train = pd.DataFrame([{**row, "text": "My café router keeps dropping wifi"}])
        test = pd.DataFrame([{**row, "ticket_id": "T2", "text": "my cafe router, keeps dropping wifi!"},
                             {**row, "ticket_id": "T3", "text": "my café router keeps dropping a wifi"},
                             {**row, "ticket_id": "T4", "text": "my café router keeps dropping the wifi"}])
        self.assertEqual(text_overlap(Splits(train, train.iloc[:0], test)), 2 / 3)

    def test_a_split_that_cannot_be_read_is_named(self):
        # an empty or non-UTF-8 split ended as "No columns to parse from file", with no word of which of the splits
        # (combine reads five) was at fault
        with tempfile.TemporaryDirectory() as d:
            from pathlib import Path
            Path(d, "train.csv").write_text("")
            Path(d, "test.csv").write_bytes("ticket_id,text\nT1,caf\xe9\n".encode("latin-1"))
            for name, reason in (("train", "No columns to parse"), ("test", "utf-8")):
                with self.subTest(split=name):
                    with self.assertRaisesRegex(ValueError, rf"{name}\.csv.*{reason}"):
                        read(d, name)
