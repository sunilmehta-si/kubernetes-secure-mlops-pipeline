import tempfile
import unittest
from pathlib import Path

from secure_mlops.serve.auth import KeyFileError, add_client, authenticate, digest, load


class AuthTests(unittest.TestCase):
    def test_keys_are_stored_only_as_hashes_and_map_to_clients(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "keys.txt")
            support = add_client(path, "support-tool")
            ops = add_client(path, "ops")
            text = path.read_text()
            self.assertNotIn(support, text)
            self.assertIn(f"support-tool:{digest(support)}", text)
            entries = load(path)
            self.assertEqual((authenticate(entries, support), authenticate(entries, ops)), ("support-tool", "ops"))
            for bad in (None, "", "smk_wrong", support + "x"):
                self.assertIsNone(authenticate(entries, bad))
            with self.assertRaisesRegex(KeyFileError, "already has a key"):
                add_client(path, "ops")

    def test_malformed_empty_and_duplicate_files_are_errors(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "keys.txt")
            for text, message in (("# only a comment\n", "no keys"), ("Support:" + "a" * 64 + "\n", "expected client-id"),
                                  ("a:" + "b" * 63 + "\n", "expected client-id"),
                                  ("a:" + "c" * 64 + "\nb:" + "c" * 64 + "\n", "duplicate key")):
                path.write_text(text)
                with self.subTest(text=text[:20]), self.assertRaisesRegex(KeyFileError, message):
                    load(path)
            with self.assertRaisesRegex(KeyFileError, "lowercase"):
                add_client(path, "Bad Client")

    def test_a_client_id_with_a_trailing_newline_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "keys.txt")
            with self.assertRaisesRegex(KeyFileError, "lowercase"):
                add_client(path, "ops\n")
            self.assertFalse(path.exists())
            path.write_text("ops\n:" + "a" * 64 + "\n")   # nor does load() take one split across lines
            with self.assertRaises(KeyFileError):
                load(path)

    def test_a_client_is_added_to_a_hand_edited_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "keys.txt")
            path.write_text("# API keys for ticket-router\n")              # comments only: the first client
            first = add_client(path, "support-tool")
            path.write_text(path.read_text().rstrip("\n"))                  # last line without its newline
            second = add_client(path, "ops")
            entries = load(path)
            self.assertEqual((authenticate(entries, first), authenticate(entries, second)), ("support-tool", "ops"))

    def test_a_key_file_that_is_not_utf8_is_a_key_file_error(self):
        # a UnicodeDecodeError is neither a KeyFileError nor an OSError: serve and api-keys add showed a traceback
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "keys.txt")
            path.write_bytes(b"# cl\xe9s\nops:" + b"a" * 64 + b"\n")
            with self.assertRaisesRegex(KeyFileError, "not UTF-8"):
                load(path)
            with self.assertRaisesRegex(KeyFileError, "not UTF-8"):
                add_client(path, "support-tool")
