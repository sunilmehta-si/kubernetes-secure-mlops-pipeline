"""Load models only in a format that cannot run code: skops, never pickle.

The format is read from the model's MLmodel metadata before anything is deserialised, so a pickled model, whether
an old one or one planted in the registry, is refused without being opened. So is a skops model whose metadata
widens skops' allow-list of types it may create, since that list is what keeps skops from running code, one
that ships a code directory, which loading would put on the import path, and one whose model file lies outside its
own directory, or is the registry's bookkeeping file: where the model's signature does not reach.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import mlflow
import mlflow.sklearn
import yaml

from .signing import REGISTRY_BOOKKEEPING

SAFE_FORMAT = "skops"


class UnsafeModelError(RuntimeError):
    pass


def _local_flavors(path: Path) -> dict:
    """Read a model directory's MLmodel file directly. mlflow.models.get_model_info would also look the model up in
    a tracking store, which a serving pod does not have."""
    meta = path / "MLmodel"
    if not meta.is_file():
        raise UnsafeModelError(f"{path} has no MLmodel file; refusing to load it")
    try:
        text = meta.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:       # a ValueError, which no caller expects from a model check
        raise UnsafeModelError(f"{meta} is not UTF-8 text (byte {exc.start}); refusing to load it") from None
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise UnsafeModelError(f"{meta} is not valid YAML; refusing to load it") from exc
    except RecursionError:
        raise UnsafeModelError(f"{meta} is nested too deeply; refusing to load it") from None
    if not isinstance(data, dict):
        raise UnsafeModelError(f"{meta} is not a mapping; refusing to load it")
    return data.get("flavors") or {}


def _sklearn_flavor(uri: str, name: str | None = None) -> dict:
    local = Path(uri)
    flavors = _local_flavors(local) if local.is_dir() else mlflow.models.get_model_info(uri).flavors
    flavor = flavors.get("sklearn") if isinstance(flavors, dict) else None
    if not isinstance(flavor, dict):
        raise UnsafeModelError(f"{name or uri} is not a scikit-learn model; refusing to load it")
    return flavor


def model_format(uri: str) -> str:
    return _sklearn_flavor(uri).get("serialization_format", "cloudpickle")


def load(uri: str):
    """Load a model checked as described above. A remote model is downloaded once and that copy is both checked and
    loaded: reading the metadata and the model separately would let a store answer the check with skops and the
    load with a pickle."""
    if Path(uri).is_dir():
        return _load_checked(uri, uri)
    with tempfile.TemporaryDirectory() as d:
        return _load_checked(mlflow.artifacts.download_artifacts(artifact_uri=uri, dst_path=d), uri)


def _load_checked(path: str, uri: str):
    flavor = _sklearn_flavor(path, uri)
    fmt = flavor.get("serialization_format", "cloudpickle")
    if fmt != SAFE_FORMAT:
        raise UnsafeModelError(f"{uri} is stored as {fmt}, which can run code when loaded; only {SAFE_FORMAT} is allowed")
    # skops refuses every type outside its own allow-list, but MLflow widens that list with the model's own
    # skops_trusted_types: a model listing os.system there would have it called while it loads.
    if flavor.get("skops_trusted_types"):
        raise UnsafeModelError(f"{uri} adds its own trusted types {flavor['skops_trusted_types']!r} to skops' "
                               f"allow-list; refusing to load it")
    # MLflow puts a model's code directory first on sys.path while loading it, so a later import of any module
    # named there would run the model's own files
    if flavor.get("code"):
        raise UnsafeModelError(f"{uri} ships code ({flavor['code']!r}) that loading would put on the import path; "
                               f"refusing to load it")
    # MLflow opens this file joined to the model directory: a path leading out of it would load a file that the
    # model's signature, which covers the directory, never checked
    file = flavor.get("pickled_model")
    root = Path(path).resolve()
    if not isinstance(file, str) or not file or not (root / file).resolve().is_relative_to(root):
        raise UnsafeModelError(f"{uri} must name its model file inside the model directory, not {file!r}; "
                               "refusing to load it")
    # and the registry's bookkeeping file is inside it, but left out of the signature: a model file under that name
    # could be swapped after signing and the model would still verify. The name is compared without case: where the
    # file system ignores it (macOS, Windows), Registered_Model_Meta opens that same unsigned file.
    first = (root / file).resolve().relative_to(root).parts[:1]
    if first and first[0].casefold() in REGISTRY_BOOKKEEPING:
        raise UnsafeModelError(f"{uri} names {file!r} as its model file, which the model's signature leaves out; "
                               "refusing to load it")
    return mlflow.sklearn.load_model(path)
