import tempfile
import unittest
from pathlib import Path

from secure_mlops.config import ConfigError, TrainConfig, load, parse

ROOT = Path(__file__).resolve().parents[1]


class ConfigTests(unittest.TestCase):
    def test_committed_config_loads_and_matches_defaults(self):
        self.assertEqual(load(ROOT / "configs/train.yaml"), TrainConfig())

    def test_hash_identifies_parameters(self):
        self.assertEqual(TrainConfig().params_hash(), TrainConfig().params_hash())
        self.assertNotEqual(TrainConfig().params_hash(), TrainConfig(c=1.0).params_hash())

    def test_unknown_keys_and_bad_values_are_errors(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.yaml"
            p.write_text("max_featurs: 10\n")
            with self.assertRaisesRegex(ConfigError, "unknown key\\(s\\) max_featurs"):
                load(p)
            p.write_text("- 1\n")
            with self.assertRaisesRegex(ConfigError, "expected a mapping"):
                load(p)
        for bad in ({"c": 0}, {"ngram_max": 0}, {"class_weight": "heavy"}):
            with self.assertRaises(ConfigError):
                TrainConfig(**bad)

    def test_values_of_the_wrong_type_are_errors(self):
        # min_df: 1.0 is a share of tickets to sklearn (every ticket), not a count; true is not an n-gram size
        for text in ("min_df: 1.0", "ngram_max: true", "max_features: 20000.0", "seed: 7.5", "seed: -1",
                     "sublinear_tf: 'no'", "sublinear_tf: 1", "c: .nan", "c: .inf", "c: true", "c: '4'"):
            with self.subTest(text=text), self.assertRaises(ConfigError):
                parse(text)

    def test_c_written_without_a_decimal_point_is_the_same_parameter(self):
        self.assertEqual(parse("c: 4").params_hash(), TrainConfig().params_hash())
        self.assertEqual(parse("c: 4"), TrainConfig())

    def test_a_key_that_is_not_text_is_named_not_a_crash(self):
        for text, named in (("1: 2\n", "1"), ("1: 2\nnull: 3\nc: 1.0\n", "1, None"), ("true: 1\n", "True")):
            with self.subTest(text=text), self.assertRaisesRegex(ConfigError, f"unknown key\\(s\\) {named};"):
                parse(text)

    def test_a_parameter_set_twice_is_an_error_not_the_last_one_wins(self):
        # a reviewer reading the first c would approve a different model than the second c trains
        with self.assertRaisesRegex(ConfigError, "t.yaml: c is set twice"):
            parse("c: 4.0\nmin_df: 2\nc: 0.1\n", "t.yaml")

    def test_text_that_is_not_yaml_is_a_config_error(self):
        for text in ("c: [4.0\n", "c: 4.0\n  seed: 7\n", "? [a]\n: 1\n"):
            with self.subTest(text=text), self.assertRaisesRegex(ConfigError, "^t.yaml: "):
                parse(text, "t.yaml")


class SeedRangeTests(unittest.TestCase):
    def test_a_seed_the_trainer_cannot_take_is_a_config_error(self):
        # sklearn hands random_state to numpy, which takes 0 to 2**32 - 1: a larger seed passed the config and then
        # crashed training with an InvalidParameterError traceback
        with self.assertRaisesRegex(ConfigError, "seed must be from 0 to 4294967295, not 4294967296"):
            parse("seed: 4294967296")
        self.assertEqual(parse("seed: 4294967295").seed, 2**32 - 1)

    def test_the_largest_seed_trains(self):
        import pandas as pd
        from secure_mlops.train import build, features
        frame = pd.DataFrame({"text": ["refund my card", "the app crashes", "charge on my card", "crash at login"],
                              "label": ["billing", "tech", "billing", "tech"]})
        build(TrainConfig(seed=2**32 - 1)).fit(features(frame), frame["label"])


class NotAMappingTests(unittest.TestCase):
    def test_a_config_written_as_0_false_or_an_empty_list_is_refused_not_trained_with_defaults(self):
        # `- 1` was refused as not a mapping, but 0, false, '' and [] count as empty and trained the default model
        # under a config file the reviewer never saw a parameter in
        for text in ("0\n", "false\n", "''\n", "[]\n"):
            with self.subTest(text=text), self.assertRaisesRegex(ConfigError, "t.yaml: expected a mapping"):
                parse(text, "t.yaml")
        for text in ("", "# defaults\n", "{}\n"):              # nothing set: the defaults, as before
            self.assertEqual(parse(text, "t.yaml"), TrainConfig())


class NotUtf8Tests(unittest.TestCase):
    def test_a_config_that_is_not_utf8_is_a_config_error_naming_the_file(self):
        # read_text raised UnicodeDecodeError: smlops train printed the codec's reason and no file, though it reads a
        # config, a gate policy and a risk entry
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "train.yaml")
            path.write_bytes("# r\xe9gularisation\nc: 4.0\n".encode("latin-1"))
            with self.assertRaisesRegex(ConfigError, r"train\.yaml: not UTF-8 text \(byte 3\)"):
                load(path)
            path.write_text("# régularisation\nc: 2.0\n", encoding="utf-8")
            self.assertEqual(load(path).c, 2.0)
