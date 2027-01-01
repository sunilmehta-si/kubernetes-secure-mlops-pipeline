"""Verify a published image the way admission will, before anything is rendered or committed (gate G5, threat T7).

Kyverno checks signatures and attestations when a pod is created; this checks the same things earlier, with
cosign, so a release that would be rejected on the cluster never reaches a pull request:

- the image is signed with the pipeline's cosign key;
- it carries a SLSA v1 provenance attestation from this repository's publish step, naming at least two resolved
  dependencies (the source commit and what the image was built from) and, for a model image, the expected model and
  version;
- a model image also carries its CycloneDX ML-BOM attestation, describing a machine-learning model: the model and
  version its provenance names.

The key was made for the pipeline and never uploaded to a transparency log, so the log is ignored on purpose.
"""
from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
from pathlib import Path

from .attest import BUILD_TYPE, COMMIT, PREDICATE_TYPE

BOM_TYPE = "https://cyclonedx.org/bom"
# The image name grammar of the distribution spec: dot-separated host labels, then path components that start and end
# with a letter or digit, so no "." or ".." segment and nothing cosign could take for a flag.
_HOST = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*"
_COMPONENT = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
DIGEST_REF = re.compile(rf"^{_HOST}(:[0-9]+)?(/{_COMPONENT})+@sha256:[0-9a-f]{{64}}$")


class ImageError(ValueError):
    pass


def _cosign(args: list[str], cosign: str) -> str:
    binary = shutil.which(cosign) or cosign
    if not Path(binary).exists() and shutil.which(cosign) is None:
        raise ImageError(f"cosign is needed to verify images; {cosign} was not found")
    try:
        run = subprocess.run([binary, *args], capture_output=True, text=True, check=False)
    except OSError as exc:                  # a directory, no execute bit, or a name PATH does not resolve
        raise ImageError(f"{binary} could not be run ({exc.strerror or exc}); cosign is needed to verify images") \
            from None
    if run.returncode != 0:
        detail = (run.stderr or run.stdout).strip().splitlines()
        raise ImageError(detail[-1] if detail else f"cosign {args[0]} failed")
    return run.stdout


def _flags(public_key: str | Path, plain_http: bool) -> list[str]:
    flags = ["--key", str(public_key), "--insecure-ignore-tlog=true"]
    if plain_http:
        flags.append("--allow-http-registry")
    return flags


def _dict(value) -> dict:
    """A field of an attested predicate that should be an object; anything else reads as empty, so it fails the
    check that needs it instead of crashing on it."""
    return value if isinstance(value, dict) else {}


def _predicates(output: str, predicate_type: str) -> list[dict]:
    """The predicates of the given type in cosign's verify-attestation output (one DSSE envelope per line)."""
    found = []
    for line in output.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            envelope = json.loads(line)
            statement = json.loads(base64.b64decode(envelope["payload"]))
        except (ValueError, KeyError, TypeError, RecursionError) as exc:      # binascii.Error and JSONDecodeError are ValueErrors
            raise ImageError(f"cosign printed an attestation that is not a DSSE envelope of an in-toto statement "
                             f"({type(exc).__name__}: {str(exc)[:80]})") from None
        if not isinstance(statement, dict):
            raise ImageError("cosign printed an attestation whose payload is not an in-toto statement")
        if statement.get("predicateType") == predicate_type:
            found.append(_dict(statement.get("predicate")))
    return found


def _provenance(ref: str, predicate: dict, kind: str, model: str | None, version: str | None) -> tuple[dict, str]:
    """(external parameters, source commit) of one attested provenance, held to what admission requires of each."""
    build = _dict(predicate.get("buildDefinition"))
    if build.get("buildType") != BUILD_TYPE:
        raise ImageError(f"{ref}: provenance was not produced by this repository's publish step")
    dependencies = build.get("resolvedDependencies")
    dependencies = [d for d in dependencies if isinstance(d, dict)] if isinstance(dependencies, list) else []
    if len(dependencies) < 2:                                                       # as the admission policy requires
        raise ImageError(f"{ref}: provenance names fewer than two resolved dependencies (the source and what the "
                         "image was built from)")
    commits = [_dict(d.get("digest")).get("gitCommit") for d in dependencies]
    source = next((c for c in commits if isinstance(c, str) and COMMIT.fullmatch(c)), None)
    if source is None:                          # two dependencies that are both datasets say nothing of the code
        raise ImageError(f"{ref}: provenance names no source commit among its resolved dependencies")
    params = _dict(build.get("externalParameters"))
    if params.get("kind") != kind:
        raise ImageError(f"{ref}: provenance says this is a {params.get('kind')!r} image, expected {kind}")
    if kind == "model" and ((model and params.get("model") != model)
                            or (version and str(params.get("version")) != str(version))):
        raise ImageError(f"{ref}: provenance is for {params.get('model')} v{params.get('version')}, "
                         f"expected {model} v{version}")
    return params, source


def verify_image(ref: str, public_key: str | Path, kind: str, model: str | None = None,
                 version: str | None = None, plain_http: bool = False, cosign: str = "cosign") -> dict:
    """Verify one image; returns what was checked. kind is "model" or "server"; a model image must name the
    expected model and version in its provenance."""
    if kind not in ("model", "server"):
        raise ImageError(f"kind must be model or server, got {kind!r}")
    if not DIGEST_REF.fullmatch(ref):
        raise ImageError(f"verify images by digest (registry/repository@sha256:...), got {ref!r}")
    for what, expected in (("model", model), ("version", version)):
        if expected is not None and not str(expected).strip():      # given but empty: a failed read upstream
            raise ImageError(f"the expected model {what} is empty; leave it out to skip that check, an empty one "
                             "checks nothing")
    flags = _flags(public_key, plain_http)
    _cosign(["verify", *flags, ref], cosign)
    provenance = _predicates(_cosign(["verify-attestation", "--type", "slsaprovenance1", *flags, ref], cosign),
                             PREDICATE_TYPE)
    if not provenance:
        raise ImageError(f"{ref} has no SLSA provenance attestation signed with this key")
    # `cosign attest` adds an attestation, it never replaces one, and Kyverno holds every one of a type to the policy's
    # conditions: one that fails refuses the pod, whatever the others say, so each is checked here too.
    params, source = [_provenance(ref, p, kind, model, version) for p in provenance][0]
    checked = {"ref": ref, "kind": kind, "signature": True, "provenance": True, "source": source}
    if kind == "model":
        boms = _predicates(_cosign(["verify-attestation", "--type", "cyclonedx", *flags, ref], cosign), BOM_TYPE)
        models = [c for c in (_dict(_dict(b.get("metadata")).get("component")) for b in boms)
                  if c.get("type") == "machine-learning-model"]
        if not models:
            raise ImageError(f"{ref} has no ML-BOM attestation describing a machine-learning model")
        if len(models) < len(boms):                                                    # each, as admission requires
            raise ImageError(f"{ref}: {len(boms) - len(models)} of its {len(boms)} CycloneDX attestations describe no "
                             "machine-learning model, and admission refuses an image with such a one")
        # the image's own ML-BOM: of the model and version its provenance names, not another release's
        if not any(c.get("name") == params.get("model") and str(c.get("version")) == str(params.get("version"))
                   for c in models):
            raise ImageError(f"{ref}: no ML-BOM attestation is for {params.get('model')} v{params.get('version')}, "
                             "the model its provenance names")
        checked.update({"ml_bom": True, "model": params.get("model"), "version": str(params.get("version"))})
    return checked
