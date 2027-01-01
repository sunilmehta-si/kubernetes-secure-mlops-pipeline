"""Build provenance for the images the pipeline publishes (gate G5, threat T7): a SLSA v1 provenance predicate that
cosign attests to with the pipeline's key, and that admission control requires.

A signature says who published an image; provenance says what it was built from. For the model image: the source
commit, the model's name, registry version and training run, its signature file, and the datasets it was trained
and tested on by content fingerprint (from its ML-BOM). For the server image: the source commit and the dependency
lock (uv.lock). The build type names this repository's publish step, so the admission policy can require images that came
from it and not merely images signed by a key.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/sunilmehta-si/kubernetes-secure-mlops-pipeline"
BUILD_TYPE = f"{REPOSITORY}/publish-model@v1"
PREDICATE_TYPE = "https://slsa.dev/provenance/v1"
COMMIT = re.compile(r"^[0-9a-f]{40}$")
SHA256 = re.compile(r"[0-9a-fA-F]{64}")


class ProvenanceError(ValueError):
    pass


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _bom_sha256(component: dict) -> str:
    """The SHA-256 a CycloneDX component lists, whatever order its hashes come in, as lowercase hex: in-toto digests
    are compared as strings, and anything that is not 64 hex digits is no fingerprint at all."""
    for h in component.get("hashes") or []:
        if isinstance(h, dict) and h.get("alg") == "SHA-256" and isinstance(h.get("content"), str) and SHA256.fullmatch(h["content"]):
            return h["content"].lower()
    raise ProvenanceError(f"ML-BOM dataset {component.get('name')} has no SHA-256 fingerprint")


def _json(path: Path) -> object:
    try:
        return json.loads(path.read_text())
    except ValueError as exc:
        raise ProvenanceError(f"{path} is not valid JSON ({exc})") from None
    except RecursionError:
        raise ProvenanceError(f"{path} is nested too deeply to be what smlops package writes") from None


def _release_ok(release: object) -> bool:
    """release.json as the server reads it (serve/bundle.py): name and run_id are non-empty text, the version is text
    or an integer, never a boolean or a float, so the provenance names the version the image will serve."""
    if not isinstance(release, dict):
        return False
    name, version, run_id = release.get("name"), release.get("version"), release.get("run_id")
    return (isinstance(name, str) and name != "" and isinstance(run_id, str) and run_id != ""
            and not isinstance(version, bool) and isinstance(version, (str, int)) and str(version) != "")


def _described_model(bom: dict) -> tuple[str, str]:
    """(name, version) of the model an ML-BOM is about, as mlbom.build writes them; None for what it does not say."""
    metadata = bom.get("metadata")
    component = metadata.get("component") if isinstance(metadata, dict) else None
    component = component if isinstance(component, dict) else {}
    return str(component.get("name")), str(component.get("version"))


def _builder(env: dict) -> tuple[str, str | None]:
    """(builder id, invocation id): the GitHub workflow run when in Actions, else a local build."""
    if env.get("GITHUB_ACTIONS") == "true" and env.get("GITHUB_REPOSITORY") and env.get("GITHUB_RUN_ID"):
        server = env.get("GITHUB_SERVER_URL", "https://github.com")
        workflow = env.get("GITHUB_WORKFLOW_REF", "").split("@")[0] or env["GITHUB_REPOSITORY"]
        return (f"{server}/{workflow}",
                f"{server}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}/attempts/"
                f"{env.get('GITHUB_RUN_ATTEMPT', '1')}")
    return "local", None


def predicate(kind: str, commit: str, bundle: str | Path | None = None, env: dict | None = None,
              now: dt.datetime | None = None) -> dict:
    """The SLSA v1 provenance predicate for the `model` image (needs the bundle) or the `server` image."""
    env = dict(os.environ) if env is None else env
    if not COMMIT.fullmatch(commit):
        raise ProvenanceError(f"the source commit must be a full git SHA, got {commit!r}")
    source = {"uri": f"git+{REPOSITORY}@{commit}", "digest": {"gitCommit": commit}}
    if kind == "model":
        if bundle is None:
            raise ProvenanceError("the model image's provenance needs its bundle")
        bundle = Path(bundle)
        release, bom = _json(bundle / "release.json"), _json(bundle / "mlbom.cdx.json")
        if not _release_ok(release):
            raise ProvenanceError(f"{bundle}/release.json is not what smlops package writes: it needs a name, "
                                  "version and run_id")
        components = bom.get("components", []) if isinstance(bom, dict) else None
        if not isinstance(components, list) or not all(isinstance(c, dict) for c in components):
            raise ProvenanceError(f"{bundle}/mlbom.cdx.json is not a CycloneDX BOM: components must be a list of "
                                  "objects")
        datasets = [{"uri": f"smlops:dataset/{c.get('name')}", "digest": {"sha256": _bom_sha256(c)}}
                    for c in components if c.get("type") == "data"]
        if not datasets:
            raise ProvenanceError(f"{bundle}/mlbom.cdx.json names no datasets; a model's provenance must")
        # the datasets are taken from the ML-BOM, so it must be this release's: another version's names other data
        described = _described_model(bom)
        if described != (release["name"], str(release["version"])):
            raise ProvenanceError(f"{bundle}/mlbom.cdx.json describes {described[0]} v{described[1]}, but release.json "
                                  f"is {release['name']} v{release['version']}; the provenance would name another "
                                  "model's data")
        external = {"kind": "model", "model": release["name"], "version": str(release["version"])}
        internal = {"trainingRun": str(release["run_id"]),
                    "modelSignatureSha256": _sha256(bundle / "model.sig.json")}
        resolved = [source, *datasets]
    elif kind == "server":
        external = {"kind": "server"}
        internal = {}
        resolved = [source, {"uri": "smlops:uv.lock", "digest": {"sha256": _sha256(ROOT / "uv.lock")}}]
    else:
        raise ProvenanceError(f"kind must be model or server, got {kind!r}")
    builder, invocation = _builder(env)
    metadata = {"startedOn": (now or dt.datetime.now(dt.timezone.utc)).isoformat(timespec="seconds")}
    if invocation:
        metadata["invocationId"] = invocation
    return {"buildDefinition": {"buildType": BUILD_TYPE, "externalParameters": external,
                                "internalParameters": internal, "resolvedDependencies": resolved},
            "runDetails": {"builder": {"id": builder}, "metadata": metadata}}
