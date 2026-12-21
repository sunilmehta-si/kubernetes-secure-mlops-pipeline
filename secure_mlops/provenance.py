"""Where a run's code and environment came from, recorded on every run so a model can be rebuilt exactly.

The git commit alone is not enough: a run from a working tree with uncommitted changes cannot be reproduced from the
commit, so it is flagged as dirty. Inside a pipeline container there is no git checkout; the commit then comes from
the environment (GITHUB_SHA in CI, SMLOPS_GIT_COMMIT when an image is built).
"""
from __future__ import annotations

import hashlib
import os
import platform
import re
import subprocess
from importlib import metadata
from pathlib import Path

UNKNOWN = "unknown"


def _git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=10, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip()


def git_info(root: str | Path | None = None) -> dict[str, str]:
    root = Path(root) if root else Path(__file__).resolve().parents[1]
    commit = _git(root, "rev-parse", "HEAD")
    if commit:
        status = _git(root, "status", "--porcelain", "--untracked-files=no")
        dirty = UNKNOWN if status is None else str(bool(status)).lower()     # a failed check proves nothing
        return {"code.git_commit": commit, "code.git_dirty": dirty, "code.source": "git"}
    env = os.environ.get("SMLOPS_GIT_COMMIT") or os.environ.get("GITHUB_SHA")
    return {"code.git_commit": env or UNKNOWN, "code.git_dirty": UNKNOWN, "code.source": "environment" if env else UNKNOWN}


def frozen_requirements() -> str:
    """Every installed distribution as name==version, sorted: what pip would need to rebuild this environment.
    When a package is installed twice on the path, the first copy is the one Python imports, so it is the one kept;
    names are compared as packaging does (case, "-", "_" and "." alike)."""
    names = {}
    for dist in metadata.distributions():                # in sys.path order
        name = (dist.metadata.get("Name") or "").strip()
        if name:
            names.setdefault(re.sub(r"[-_.]+", "-", name).lower(), (name.lower(), f"{name}=={dist.version}"))
    return "\n".join(line for _, line in sorted(names.values())) + "\n"


def environment_info() -> dict[str, str]:
    """The runtime a model was trained in. The image is known inside the pipeline (SMLOPS_IMAGE); locally it is
    "local", and the dependency hash then identifies the environment instead."""
    deps = frozen_requirements()
    return {"env.python": platform.python_version(), "env.platform": f"{platform.system()}-{platform.machine()}",
            "env.image": os.environ.get("SMLOPS_IMAGE", "").strip() or "local",     # empty is unset, as in pipeline.py
            "env.deps_hash": "sha256:" + hashlib.sha256(deps.encode()).hexdigest()}
