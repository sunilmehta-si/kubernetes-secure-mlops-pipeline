import unittest

import yaml

from secure_mlops import yamlfile


class ParseTests(unittest.TestCase):
    def test_a_key_repeated_at_any_depth_is_refused(self):
        for text, key in (("a: 1\na: 2\n", "a"), ("outer:\n  x: 1\n  x: 2\n", "x"), ("- {k: 1, k: 1}\n", "k"),
                          ("1: one\n1: uno\n", "1")):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, f"f.yaml: {key} is set twice"):
                yamlfile.parse(text, "f.yaml")

    def test_the_same_key_in_different_mappings_is_fine(self):
        self.assertEqual(yamlfile.parse("a: {x: 1}\nb: {x: 2}\n", "f.yaml"), {"a": {"x": 1}, "b": {"x": 2}})

    def test_it_reads_what_safe_load_reads(self):
        import yaml
        text = "a: 1\nb: [1, 2.5, null, true]\nc: {d: '2027-01-01', e: 2027-01-01}\n"
        self.assertEqual(yamlfile.parse(text, "f.yaml"), yaml.safe_load(text))
        self.assertIsNone(yamlfile.parse("", "f.yaml"))

    def test_text_that_is_not_yaml_raises_the_callers_error(self):
        class Mine(ValueError):
            pass
        with self.assertRaisesRegex(Mine, "f.yaml: not valid YAML"):
            yamlfile.parse("a: [1\n", "f.yaml", Mine)

    def test_a_value_yaml_cannot_turn_into_its_type_raises_the_callers_error_naming_the_file(self):
        # only YAMLError was caught: a risk entry due on 2027-02-30 stopped smlops train with "day is out of range for
        # month" and no file, and the callers that catch their own error alone ended in a traceback
        class Mine(ValueError):
            pass
        for text in ("review_by: 2027-02-30\n", "a: 2027-13-01\n", "a: !!int x\n", "a: !!bool maybe\n",
                     "a: !!timestamp soon\n", "a: " + "[" * 5000 + "]" * 5000):
            with self.subTest(text=text[:30]), self.assertRaisesRegex(Mine, "f.yaml: holds a value that cannot be read"):
                yamlfile.parse(text, "f.yaml", Mine)

    def test_it_will_not_build_python_objects(self):
        for text in ("!!python/object/apply:os.system ['true']\n", "a: !!python/name:os.system\n"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "not valid YAML"):
                yamlfile.parse(text, "f.yaml")
        self.assertTrue(issubclass(yamlfile._Loader, yaml.SafeLoader))

    def test_more_than_one_document_is_refused(self):
        with self.assertRaisesRegex(ValueError, "not valid YAML"):
            yamlfile.parse("a: 1\n---\na: 2\n", "f.yaml")

    def test_merge_keys_read_as_safe_load_reads_them(self):
        # the key check built every key with the safe constructors, which have none for "<<", so a settings file
        # using an anchor and a merge key was refused as "not valid YAML" although safe_load reads it
        text = "base: &b {a: 1, c: 3}\nx:\n  <<: *b\n  a: 2\ny:\n  <<: [*b, {d: 4}]\n"
        self.assertEqual(yamlfile.parse(text, "f.yaml"), yaml.safe_load(text))
        with self.assertRaisesRegex(ValueError, "f.yaml: a is set twice"):
            yamlfile.parse("base: &b {a: 1}\nx:\n  <<: *b\n  a: 2\n  a: 3\n", "f.yaml")


if __name__ == "__main__":
    unittest.main()
