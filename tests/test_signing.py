import base64
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from secure_mlops.signing import SignatureError, generate_keys, sign, verify


class SigningTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.private, self.public = generate_keys(self.root / "keys")
        self.model = self.root / "model"
        self.model.mkdir()
        (self.model / "model.skops").write_bytes(b"weights" * 100)
        (self.model / "MLmodel").write_text("flavors: {}\n")

    def tearDown(self):
        self.dir.cleanup()

    def test_private_key_is_owner_only_and_never_overwritten(self):
        self.assertEqual(stat.S_IMODE(self.private.stat().st_mode), 0o600)
        with self.assertRaisesRegex(SignatureError, "refusing to overwrite"):
            generate_keys(self.root / "keys")

    def test_signed_model_verifies_and_any_change_breaks_it(self):
        sig = sign(self.model, self.root / "model.sig.json", self.private)
        verify(self.model, sig, self.public)
        (self.model / "model.skops").write_bytes(b"weights" * 99 + b"evil!!!")
        with self.assertRaisesRegex(SignatureError, "changed after signing"):
            verify(self.model, sig, self.public)

    def test_registry_bookkeeping_written_after_signing_is_not_tampering(self):
        sig = sign(self.model, self.root / "model.sig.json", self.private)
        (self.model / "registered_model_meta").write_text("model_name: router\nmodel_version: '1'\n")
        verify(self.model, sig, self.public)                       # what MLflow writes on registration
        (self.model / "registered_model_meta.py").write_text("print('not bookkeeping')")
        with self.assertRaises(SignatureError):                    # only that exact name is excluded
            verify(self.model, sig, self.public)

    def test_added_file_wrong_key_and_missing_signature_fail(self):
        sig = sign(self.model, self.root / "model.sig.json", self.private)
        (self.model / "extra.py").write_text("print('hi')")
        with self.assertRaises(SignatureError):
            verify(self.model, sig, self.public)
        (self.model / "extra.py").unlink()
        _, other = generate_keys(self.root / "other")
        with self.assertRaises(SignatureError):
            verify(self.model, sig, other)
        with self.assertRaisesRegex(SignatureError, "has no signature"):
            verify(self.model, self.root / "missing.json", self.public)
        with self.assertRaisesRegex(SignatureError, "outside the model directory"):
            sign(self.model, self.model / "sig.json", self.private)

    def test_files_named_like_git_metadata_are_covered_too(self):
        sig = sign(self.model, self.root / "model.sig.json", self.private)
        for name in (".gitignore", ".gitattributes", ".github/workflows/x.py", ".git/hooks/post-checkout"):
            path = self.model / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("added after signing")
            with self.subTest(added=name), self.assertRaises(SignatureError):
                verify(self.model, sig, self.public)
            path.unlink()
        (self.model / ".gitignore").write_text("*.tmp\n")
        sig = sign(self.model, self.root / "model2.sig.json", self.private)
        (self.model / ".gitignore").write_text("changed")
        with self.assertRaises(SignatureError):
            verify(self.model, sig, self.public)

    def test_a_missing_key_or_an_unreadable_signature_is_refused_not_a_crash(self):
        sig = sign(self.model, self.root / "model.sig.json", self.private)
        with self.assertRaisesRegex(SignatureError, "public key .* not found"):
            verify(self.model, sig, self.root / "no-such-key.pub.pem")
        bundle = json.loads(sig.read_text())
        forged = {**bundle, "dsseEnvelope": {**bundle["dsseEnvelope"], "payload": base64.b64encode(b"{}").decode()}}
        unsigned = {**bundle, "dsseEnvelope": {**bundle["dsseEnvelope"], "signatures": []}}
        for name, content in (("empty.json", "{}"), ("list.json", "[]"), ("text.json", "not json"),
                              ("forged.json", json.dumps(forged)), ("unsigned.json", json.dumps(unsigned))):
            bad = self.root / name
            bad.write_text(content)
            with self.subTest(signature=name), self.assertRaises(SignatureError):
                verify(self.model, bad, self.public)
        with self.assertRaisesRegex(SignatureError, "has no signature"):
            verify(self.model, self.root / "keys", self.public)         # a directory is not a signature file

    def test_a_signature_file_nested_too_deeply_is_refused_not_a_crash(self):
        bad = self.root / "deep.sig.json"               # its RecursionError passed every caller's SignatureError
        bad.write_text("[" * 200_000 + "]" * 200_000)
        with self.assertRaisesRegex(SignatureError, "not a valid model signature"):
            verify(self.model, bad, self.public)

    def test_a_private_key_that_cannot_sign_is_named_not_a_crash(self):
        # an encrypted key raised cryptography's TypeError and an RSA or Ed25519 one an AttributeError about "curve";
        # neither, nor the ValueError for a file that is no private key, said which file was wrong
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

        def pem(key, encryption=serialization.NoEncryption()):
            return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, encryption)
        locked = serialization.BestAvailableEncryption(b"x" * 8)
        for name, content in (("encrypted", pem(ec.generate_private_key(ec.SECP256R1()), locked)),
                              ("rsa", pem(rsa.generate_private_key(65537, 2048))),
                              ("ed25519", pem(ed25519.Ed25519PrivateKey.generate())),
                              ("public", self.public.read_bytes()), ("text", b"not a key")):
            key = self.root / f"{name}.pem"
            key.write_bytes(content)
            with self.subTest(key=name), self.assertRaisesRegex(
                    SignatureError, f"{name}.pem is not an unencrypted NIST P-256, P-384 or P-521 private key"):
                sign(self.model, self.root / f"{name}.sig.json", key)

    def test_a_public_key_that_cannot_verify_is_named_not_the_signature(self):
        # an RSA or Ed25519 public key has no curve, and its AttributeError was reported as "model.sig.json is not a
        # valid model signature": whoever read it went looking for a forged signature, not for the wrong key file
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

        def pem(key):
            return key.public_key().public_bytes(serialization.Encoding.PEM,
                                                 serialization.PublicFormat.SubjectPublicKeyInfo)
        sig = sign(self.model, self.root / "model.sig.json", self.private)
        for name, content in (("rsa", pem(rsa.generate_private_key(65537, 2048))),
                              ("ed25519", pem(ed25519.Ed25519PrivateKey.generate())),
                              ("secp256k1", pem(ec.generate_private_key(ec.SECP256K1()))),
                              ("private", self.private.read_bytes()), ("text", b"not a key")):
            key = self.root / f"{name}.pub.pem"
            key.write_bytes(content)
            with self.subTest(key=name), self.assertRaisesRegex(
                    SignatureError, f"{name}.pub.pem is not a NIST P-256, P-384 or P-521 public key") as caught:
                verify(self.model, sig, key)
            self.assertNotIn("model.sig.json", str(caught.exception))

    def test_a_wrong_key_or_a_corrupt_signature_is_not_reported_as_a_changed_model(self):
        sig = sign(self.model, self.root / "model.sig.json", self.private)
        _, other = generate_keys(self.root / "other")
        with self.assertRaisesRegex(SignatureError, "signed with a different key") as caught:
            verify(self.model, sig, other)
        self.assertNotIn("changed after signing", str(caught.exception))
        (self.root / "corrupt.json").write_text(sig.read_text()[:40])
        with self.assertRaises(SignatureError) as caught:
            verify(self.model, self.root / "corrupt.json", self.public)
        self.assertNotIn("changed after signing", str(caught.exception))

    def test_registry_bookkeeping_is_excluded_when_the_model_path_is_relative(self):
        cwd = os.getcwd()
        os.chdir(self.root)                          # signing and verifying "model" from its parent directory
        try:
            sig = sign("model", "model.sig.json", self.private)
            (self.model / "registered_model_meta").write_text("model_name: router\nmodel_version: '1'\n")
            verify("model", sig, self.public)
        finally:
            os.chdir(cwd)

    def test_a_directory_under_the_bookkeeping_name_is_not_excluded_with_its_files(self):
        # the exclusion is for MLflow's one file; a directory of that name had every file in it left out of the
        # signature, so anything could be added to a signed model there
        sig = sign(self.model, self.root / "model.sig.json", self.private)
        (self.model / "registered_model_meta").mkdir()
        (self.model / "registered_model_meta" / "extra.py").write_text("print('not bookkeeping')")
        with self.assertRaisesRegex(SignatureError, "registered_model_meta"):
            verify(self.model, sig, self.public)
        with self.assertRaisesRegex(SignatureError, "registered_model_meta"):
            sign(self.model, self.root / "again.sig.json", self.private)

    def test_an_existing_public_key_is_never_overwritten_either(self):
        # only the private key was checked: in a directory holding just the pipeline's public key, the one a
        # verifier trusts, keys generate replaced it with a fresh key's, and verification then trusted that one
        keys = self.root / "verifier"
        keys.mkdir()
        (keys / "signing-key.pub.pem").write_bytes(self.public.read_bytes())
        with self.assertRaisesRegex(SignatureError, "refusing to overwrite"):
            generate_keys(keys)
        self.assertEqual((keys / "signing-key.pub.pem").read_bytes(), self.public.read_bytes())
        self.assertFalse((keys / "signing-key.pem").exists())
