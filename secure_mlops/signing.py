"""Sign model files, and verify them before anything loads them (gate G5, threat T7).

Uses OpenSSF model signing (the `model-signing` library): every file of a model directory is hashed into a
manifest, and the manifest is signed. Changing, adding or removing any file breaks verification. Locally the signer
is an elliptic-curve key pair made by `smlops keys generate`; the private key never leaves the machine and is
git-ignored. CI will sign keylessly with its own identity instead (planned).
"""
from __future__ import annotations

import os
from pathlib import Path

import model_signing
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

PRIVATE, PUBLIC = "signing-key.pem", "signing-key.pub.pem"
# Files a model registry adds to a model directory that were never part of the logged model. MLflow writes
# `registered_model_meta` (the registered name and version) into every copy downloaded from a models:/ URI
# (mlflow/store/artifact/models_artifact_repo.py); it is bookkeeping, not model content. Exactly these names are
# excluded, the same way when signing and verifying; every other file, including any new one, is covered. Proposed
# upstream as an opt-out: https://github.com/mlflow/mlflow/pull/27052
# The signing library also skips .git/, .github/, .gitignore and .gitattributes by default; that is turned off, so a
# file added under one of those names after signing breaks verification like any other.
REGISTRY_BOOKKEEPING = ("registered_model_meta",)


class SignatureError(RuntimeError):
    pass


def generate_keys(directory: str | Path) -> tuple[Path, Path]:
    """A P-256 key pair; the private key is written readable by its owner only. Neither key is ever overwritten:
    the public key is what verifiers trust."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    private, public = directory / PRIVATE, directory / PUBLIC
    for path in (private, public):
        if path.exists() or path.is_symlink():
            raise SignatureError(f"{path} already exists; refusing to overwrite a signing key")
    key = ec.generate_private_key(ec.SECP256R1())
    fd = os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    public.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,
                                                     serialization.PublicFormat.SubjectPublicKeyInfo))
    return private, public


def _hashing() -> model_signing.hashing.Config:
    # Ignored paths are relative to the model directory: the library joins them to it, so a path that already
    # starts with a relative model directory would point inside a second copy of it and exclude nothing.
    return model_signing.hashing.Config().set_ignored_paths(paths=list(REGISTRY_BOOKKEEPING), ignore_git_paths=False)


def _only_bookkeeping_files(model_dir: str | Path) -> None:
    """The exclusion is for MLflow's one file. The signing library leaves out everything under an ignored path, so a
    directory (or a link) under that name would carry unsigned files of any kind inside a signed model."""
    for name in REGISTRY_BOOKKEEPING:
        path = Path(model_dir) / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise SignatureError(f"{path} is not a regular file; only MLflow's {name} file is left out of a model's "
                                 "signature, refusing to trust it")


def sign(model_dir: str | Path, signature: str | Path, private_key: str | Path) -> Path:
    _only_bookkeeping_files(model_dir)
    if Path(signature).resolve().is_relative_to(Path(model_dir).resolve()):
        raise SignatureError("the signature must be stored outside the model directory it signs")
    try:
        config = model_signing.signing.Config().use_elliptic_key_signer(private_key=str(private_key))
    except (ValueError, TypeError, AttributeError, UnsupportedAlgorithm) as exc:    # no key, an encrypted one, RSA
        raise SignatureError(f"{private_key} is not an unencrypted NIST P-256, P-384 or P-521 private key in PEM "
                             "format, which `smlops keys generate` writes; nothing was signed") from exc
    config.set_hashing_config(_hashing()).sign(model_dir, signature)
    return Path(signature)


def verify(model_dir: str | Path, signature: str | Path, public_key: str | Path) -> None:
    if not Path(signature).is_file():
        raise SignatureError(f"{model_dir} has no signature; refusing to trust it")
    if not Path(public_key).is_file():
        raise SignatureError(f"public key {public_key} not found; cannot verify {model_dir}")
    _only_bookkeeping_files(model_dir)
    try:                                    # apart from the signature: a wrong key must not be read as a forged one
        config = model_signing.verifying.Config().use_elliptic_key_verifier(public_key=str(public_key))
    except (ValueError, TypeError, AttributeError, UnsupportedAlgorithm) as exc:    # no public key, RSA, Ed25519
        raise SignatureError(f"{public_key} is not a NIST P-256, P-384 or P-521 public key in PEM format, which "
                             f"`smlops keys generate` writes; cannot verify {model_dir}") from exc
    try:
        config.set_hashing_config(_hashing()).verify(model_dir, signature)
    except (KeyError, IndexError, TypeError, AttributeError, RecursionError, InvalidSignature) as exc:   # JSON, but no valid bundle
        raise SignatureError(f"{signature} is not a valid model signature; refusing to trust {model_dir}") from exc
    except ValueError as exc:
        detail = str(exc)
        if detail.startswith("Signature mismatch"):       # the files differ from the signed manifest
            raise SignatureError(f"{model_dir} does not match its signature: the model was changed after signing "
                                 f"({detail[:160]})") from exc
        if detail.startswith("Key mismatch"):
            raise SignatureError(f"{model_dir} was signed with a different key than {public_key}; refusing to "
                                 "trust it") from exc
        raise SignatureError(f"{model_dir} could not be verified against {signature} ({detail[:160]})") from exc
