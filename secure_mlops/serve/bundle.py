"""A model bundle: the directory a server loads, as KServe mounts it from an OCI "modelcar" image at /mnt/models.

    <root>/model/            the MLflow model directory, exactly as stored and signed
    <root>/model.sig.json    its OpenSSF model signature
    <root>/mlbom.cdx.json    its ML-BOM (optional)
    <root>/release.json      name, version and run id

`load_verified` checks the signature against the trusted public key, refuses any format but skops, and only then
loads the model. There is no flag to skip verification: a server that cannot verify its model does not start.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from ..profile import read_profile
from ..safeload import UnsafeModelError, load as safe_load
from ..signing import SignatureError, verify

MODEL, SIGNATURE, MLBOM, RELEASE = "model", "model.sig.json", "mlbom.cdx.json", "release.json"


class BundleError(RuntimeError):
    pass


@dataclass(frozen=True)
class ServedModel:
    name: str
    version: str
    run_id: str
    digest: str                 # sha256 of the signature: names exactly the signed set of files being served
    model: object
    reference: dict | None = None   # the training profile, from the signed MLmodel file

    def predict(self, frame):
        return self.model.predict(frame)

    def predict_proba(self, frame):
        return self.model.predict_proba(frame)


def _release(path: Path) -> tuple[str, str, str]:
    """(name, version, run id) from release.json; BundleError, never a traceback, when it is not that."""
    try:
        data = path.read_bytes()
    except OSError as exc:                      # a directory, or unreadable: exists() does not tell
        raise BundleError(f"{path} cannot be read: {exc.strerror or exc}") from None
    try:
        release = json.loads(data.decode("utf-8"))
    except ValueError as exc:                   # not UTF-8, or not JSON
        raise BundleError(f"{path} is not valid JSON: {exc}") from None
    except RecursionError:
        raise BundleError(f"{path} is nested too deeply to be what smlops package writes") from None
    if not isinstance(release, dict):
        raise BundleError(f"{path} must be a JSON object with name and version")
    name, version, run_id = release.get("name"), release.get("version"), release.get("run_id", "")
    if not isinstance(name, str) or not name:
        raise BundleError(f"{path} has no model name (a non-empty string)")
    if isinstance(version, bool) or not isinstance(version, (str, int)) or str(version) == "":
        raise BundleError(f"{path} has no model version (a string or an integer)")
    if not isinstance(run_id, str):
        raise BundleError(f"{path}: run_id must be a string")
    return name, str(version), run_id


def load_verified(root: str | Path, public_key: str | Path) -> ServedModel:
    root = Path(root)
    for part in (MODEL, SIGNATURE, RELEASE):
        if not (root / part).exists():
            raise BundleError(f"{root} is not a model bundle: missing {part}")
    try:
        verify(root / MODEL, root / SIGNATURE, public_key)
    except SignatureError as exc:
        raise BundleError(f"refusing to serve: {exc}") from exc
    name, version, run_id = _release(root / RELEASE)
    digest = "sha256:" + hashlib.sha256((root / SIGNATURE).read_bytes()).hexdigest()
    try:
        model = safe_load(str(root / MODEL))
    except UnsafeModelError as exc:        # signed, but in a format that can run code: refused like a bad signature
        raise BundleError(f"refusing to serve: {exc}") from exc
    except Exception as exc:               # signed, yet skops, zipfile or MLflow cannot load it: whatever they raise
        raise BundleError(f"refusing to serve: the signed model in {root} cannot be loaded "
                          f"({type(exc).__name__}: {exc})") from exc
    try:
        profile = read_profile(root / MODEL)
    except (ValueError, AttributeError, TypeError) as exc:   # signed, but not what training writes
        raise BundleError(f"refusing to serve: the model's training profile is malformed ({exc})") from None
    if profile is not None and not isinstance(profile, dict):
        raise BundleError(f"refusing to serve: the model's training profile is not a mapping: {profile!r:.80}")
    teams = (profile or {}).get("teams")
    if teams and not sum(teams.values()) > 0:     # live PSI against a mix of no tickets fails every /metrics scrape
        raise BundleError("refusing to serve: the model's training profile gives every team a share of 0; its "
                          "team shares must describe the training tickets")
    return ServedModel(name, version, run_id, digest, model, profile)
