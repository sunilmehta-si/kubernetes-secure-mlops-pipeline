"""`smlops` command line."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="smlops", description="Train, evaluate, sign and deliver models on Kubernetes.")
    p.add_argument("--version", action="version", version=f"kubernetes-secure-mlops-pipeline {__version__}")
    sub = p.add_subparsers(dest="command")
    data = sub.add_parser("data", help="Generate or validate ticket datasets.")
    dsub = data.add_subparsers(dest="data_command", required=True)
    g = dsub.add_parser("generate", help="Write train/validation/test CSVs and a manifest with their fingerprints.")
    g.add_argument("--n", type=int, default=3000, help="Number of tickets (default: 3000).")
    g.add_argument("--seed", type=int, default=7, help="Random seed (default: 7).")
    g.add_argument("--drift", type=float, default=0.0, help="0 = training distribution, 1 = fully shifted (default: 0).")
    g.add_argument("--output", "-o", required=True, help="Directory to write.")
    v = dsub.add_parser("validate", help="Check a CSV of tickets against the data contract; exit 1 on problems.")
    v.add_argument("csv", help="Tickets CSV.")
    cb = dsub.add_parser("combine", help="Data for a retrain: existing plus recent tickets, tested on recent ones.")
    cb.add_argument("--base", required=True, help="Directory the current champion was trained on.")
    cb.add_argument("--recent", required=True, help="Directory of recent labelled tickets (same split layout).")
    cb.add_argument("--output", "-o", required=True, help="Directory to write.")
    t = sub.add_parser("train", help="Validate, train, judge against the champion, track, register; promote on a pass.")
    t.add_argument("--data", required=True, help="Directory from smlops data generate (train/validation/test CSVs).")
    t.add_argument("--config", default="configs/train.yaml", help="Training config (default: configs/train.yaml).")
    t.add_argument("--gate", default="configs/gate.yaml", help="Gate policy (default: configs/gate.yaml).")
    t.add_argument("--model-name", default="ticket-router", help="Registered model name (default: ticket-router).")
    t.add_argument("--tracking-uri", default="sqlite:///mlflow.db",
                   help="MLflow tracking and registry URI (default: sqlite:///mlflow.db).")
    t.add_argument("--output", "-o", default="runs/latest", help="Where to write evaluation and gate files.")
    t.add_argument("--signing-key", help="Private key to sign the model with (default: $SMLOPS_SIGNING_KEY; "
                                         "unsigned if neither is set).")
    t.add_argument("--public-key", help="Verify the champion against this key before comparing "
                                        "(default: $SMLOPS_VERIFY_KEY; no verification if neither is set).")
    k = sub.add_parser("keys", help="Manage the local model signing key pair.")
    ksub = k.add_subparsers(dest="keys_command", required=True)
    kg = ksub.add_parser("generate", help="Make a P-256 key pair for signing models (private key stays local).")
    kg.add_argument("--output", "-o", default="keys", help="Directory for the key pair (default: keys, git-ignored).")
    vf = sub.add_parser("verify", help="Check a registered model against its signature; exit 1 if unsigned or changed.")
    vf.add_argument("--model-name", default="ticket-router", help="Registered model name (default: ticket-router).")
    vf.add_argument("--alias", default="champion", help="Alias to check (default: champion).")
    vf.add_argument("--version", help="A version number instead of an alias.")
    vf.add_argument("--public-key", required=True, help="Public key the model must be signed with.")
    vf.add_argument("--tracking-uri", default="sqlite:///mlflow.db", help="MLflow URI (default: sqlite:///mlflow.db).")
    rb = sub.add_parser("rollback", help="Point the champion alias back at the previous champion (one step).")
    rb.add_argument("--model-name", default="ticket-router", help="Registered model name (default: ticket-router).")
    rb.add_argument("--tracking-uri", default="sqlite:///mlflow.db", help="MLflow URI (default: sqlite:///mlflow.db).")
    rt = sub.add_parser("retire", help="Retire a model (gate G7): remove its release aliases and record why.")
    rt.add_argument("--model-name", default="ticket-router", help="Registered model name (default: ticket-router).")
    rt.add_argument("--reason", required=True, help="Why the model is retired; recorded on the registered model.")
    rt.add_argument("--by", required=True, help="Who decided it, e.g. the model owner's handle.")
    rt.add_argument("--tracking-uri", default="sqlite:///mlflow.db", help="MLflow URI (default: sqlite:///mlflow.db).")
    dr = sub.add_parser("drift", help="Check a batch of production tickets for drift against the champion; exit 1 on alert.")
    dr.add_argument("--reference", required=True, help="Training tickets CSV (the reference distribution).")
    dr.add_argument("--current", required=True, help="Production tickets CSV; a label column adds an accuracy check.")
    dr.add_argument("--model-name", default="ticket-router", help="Registered model name (default: ticket-router).")
    dr.add_argument("--policy", default="configs/drift.yaml", help="Drift thresholds (default: configs/drift.yaml).")
    dr.add_argument("--public-key", help="Verify the champion's signature first (default: $SMLOPS_VERIFY_KEY).")
    dr.add_argument("--tracking-uri", default="sqlite:///mlflow.db", help="MLflow URI (default: sqlite:///mlflow.db).")
    sv = sub.add_parser("serve", help="Serve a signed model bundle over KServe's v1 protocol; refuses unverified models.")
    sv.add_argument("--bundle", default="/mnt/models", help="Model bundle directory (default: /mnt/models, KServe's mount).")
    sv.add_argument("--public-key", help="Key the model must be signed with (default: $SMLOPS_VERIFY_KEY). Required.")
    sv.add_argument("--api-keys", help="File of client-id:sha256 lines (default: $SMLOPS_API_KEYS). Required.")
    sv.add_argument("--tickets-per-minute", type=float, default=600.0,
                    help="Tickets each client may send per minute (default: 600).")
    sv.add_argument("--burst", type=float, default=120.0, help="Tickets a client may send at once (default: 120).")
    sv.add_argument("--host", default="0.0.0.0", help="Address to listen on (default: 0.0.0.0).")
    sv.add_argument("--port", type=int, default=8080, help="Port (default: 8080, KServe's default).")
    ar = sub.add_parser("alert-relay", help="Receive Alertmanager webhooks and start retraining on firing retrain "
                                            "alerts (a GitHub repository dispatch).")
    ar.add_argument("--api-keys", required=True, help="File of client-id:sha256 lines (smlops api-keys add); "
                                                      "Alertmanager presents one of the keys.")
    ar.add_argument("--repo", help="GitHub repository to dispatch to, owner/name.")
    ar.add_argument("--github-token-file", help="File holding a token allowed to dispatch to --repo.")
    ar.add_argument("--dry-run", action="store_true", help="Log the dispatch instead of sending it (no token needed).")
    ar.add_argument("--cooldown", type=float, default=3600.0,
                    help="Seconds between two dispatches (default: 3600).")
    ar.add_argument("--host", default="0.0.0.0", help="Address to listen on (default: 0.0.0.0).")
    ar.add_argument("--port", type=int, default=9095, help="Port (default: 9095).")
    pk = sub.add_parser("package", help="Export the verified champion as a model bundle and modelcar Dockerfile.")
    pk.add_argument("--model-name", default="ticket-router", help="Registered model name (default: ticket-router).")
    pk.add_argument("--alias", default="champion", help="Alias to package (default: champion).")
    pk.add_argument("--public-key", required=True, help="Key the model must be signed with.")
    pk.add_argument("--tracking-uri", default="sqlite:///mlflow.db", help="MLflow URI (default: sqlite:///mlflow.db).")
    pk.add_argument("--output", "-o", default="bundle", help="Empty directory to write (default: bundle).")
    ak = sub.add_parser("api-keys", help="Manage the API keys clients use to call the model endpoint.")
    aksub = ak.add_subparsers(dest="api_keys_command", required=True)
    aka = aksub.add_parser("add", help="Create a key for a client; only its hash is written, the key is printed once.")
    aka.add_argument("--client", required=True, help="Client id, e.g. support-tool (lowercase, digits, dashes).")
    aka.add_argument("--file", default="keys/api-keys.txt", help="Key file to append to (default: keys/api-keys.txt).")
    rr = sub.add_parser("render-release", help="Write an environment's manifests for GitOps with both images by digest; "
                                               "new images start in dev, later environments take what ran before.")
    rr.add_argument("--model-image", required=True, help="Model image, registry/repository@sha256:...")
    rr.add_argument("--server-image", required=True, help="Server image, registry/repository@sha256:...")
    rr.add_argument("--env", default="dev", help="Environment in deploy/gitops/envs/ (default: dev, where every new "
                                                 "release starts).")
    rr.add_argument("--output", "-o", help="Directory to write (default: deploy/gitops/rendered/<env>, which the "
                                           "ApplicationSet syncs).")
    pm = sub.add_parser("promote", help="Render the next environment's release with exactly the images the previous "
                                         "one runs (dev -> staging -> prod); commit it in a pull request.")
    pm.add_argument("--from", dest="source", required=True, help="Environment whose release to promote.")
    pm.add_argument("--to", dest="target", required=True, help="The next environment.")
    au = sub.add_parser("audit-summary", help="Summarise the server's audit log per client and model, for the "
                                               "questions after an accuracy alert.")
    au.add_argument("log", help="Audit log file (kubectl logs of the predictor), or '-' for stdin.")
    ld = sub.add_parser("load", help="Send prediction requests to an endpoint and hold the latencies and errors to "
                                       "the serving objectives (configs/serving.yaml); exit 1 if they are missed.")
    ld.add_argument("--url", required=True, help="The :predict URL.")
    ld.add_argument("--api-key-file", help="File holding the client's API key (default: read the key from stdin).")
    ld.add_argument("--requests", type=int, default=300, help="Requests to send (default: 300).")
    ld.add_argument("--concurrency", type=int, default=8, help="Requests in flight at once (default: 8).")
    ld.add_argument("--tickets", type=int, default=2, help="Tickets per request, 1-64 (default: 2).")
    ld.add_argument("--rate", type=float, help="Requests a second across all workers, to stay inside the client's "
                                             "ticket budget (default: as fast as the workers go).")
    ld.add_argument("--objectives", default="configs/serving.yaml", help="Serving objectives (default: configs/serving.yaml).")
    ld.add_argument("--output", "-o", help="Write the JSON report here as well.")
    vi = sub.add_parser("verify-image", help="Verify published images as admission will: signature, SLSA provenance "
                                              "from this repository's publish step, and the model image's ML-BOM.")
    vi.add_argument("--model-image", help="Model image by digest.")
    vi.add_argument("--server-image", help="Server image by digest.")
    vi.add_argument("--cosign-key", required=True, help="The pipeline's cosign public key.")
    vi.add_argument("--model-name", default="ticket-router", help="Model the provenance must name (default: ticket-router).")
    vi.add_argument("--model-version", help="Registry version the provenance must name (default: not checked).")
    vi.add_argument("--plain-http", action="store_true", help="The registry speaks plain HTTP (a local kind registry).")
    vs = sub.add_parser("versions", help="Compare deploy/versions.env with the latest releases upstream; --strict "
                                          "exits 1 when a pin is behind a release old enough to adopt.")
    vs.add_argument("--strict", action="store_true", help="Exit 1 if any pin is behind a release at least 14 days old, "
                                                          "or is itself younger than that.")
    vs.add_argument("--output", "-o", help="Write the Markdown report here as well (a CI job summary, say).")
    vs.add_argument("--json", dest="json_out", metavar="PATH", help="Also write the report as JSON, one object per pin.")
    pv = sub.add_parser("provenance", help="Write the SLSA v1 provenance predicate for a published image, for "
                                            "cosign attest.")
    pv.add_argument("--kind", required=True, choices=["model", "server"], help="Which image.")
    pv.add_argument("--commit", required=True, help="Full git SHA the image was built from.")
    pv.add_argument("--bundle", help="The model bundle (smlops package output); required for --kind model.")
    pv.add_argument("--output", "-o", required=True, help="JSON file to write.")
    ac = sub.add_parser("argocd-ci", help="Write the Argo CD project and application for the CI cluster: the committed "
                                          "ones, syncing a release pushed as an OCI artifact.")
    ac.add_argument("--source", required=True, help="oci://<cluster registry>/<repository> holding the release.")
    ac.add_argument("--revision", required=True, help="The release's tag.")
    ac.add_argument("--output", "-o", required=True, help="YAML file to write.")
    rc = sub.add_parser("retrain-check", help="Decide from an Alertmanager webhook payload whether to retrain; prints "
                                              "retrain=true|false for a CI step output.")
    rc.add_argument("payload", help="JSON file with the webhook payload ('-' for stdin).")
    pr = sub.add_parser("promotion-request", help="Write the pull request body for promoting a run's model (gate G4).")
    pr.add_argument("--run-dir", default="runs/latest", help="Output directory of smlops train (default: runs/latest).")
    pr.add_argument("--output", "-o", help="Write Markdown here instead of stdout.")
    pl = sub.add_parser("pipeline", help="Compile or run the Kubeflow pipeline.")
    psub = pl.add_subparsers(dest="pipeline_command", required=True)
    c = psub.add_parser("compile", help="Write the pipeline as KFP v2 YAML, ready to upload to Kubeflow.")
    c.add_argument("--output", "-o", default="pipelines/ticket-router-training.yaml", help="YAML file to write.")
    r = psub.add_parser("run-local", help="Run the whole pipeline on this machine with KFP's local runner.")
    r.add_argument("--n", type=int, default=3000, help="Tickets to generate (default: 3000).")
    r.add_argument("--seed", type=int, default=7, help="Data seed (default: 7).")
    r.add_argument("--drift", type=float, default=0.0, help="Data drift, 0-1 (default: 0).")
    r.add_argument("--config", default="configs/train.yaml", help="Training config (default: configs/train.yaml).")
    r.add_argument("--gate", default="configs/gate.yaml", help="Gate policy (default: configs/gate.yaml).")
    r.add_argument("--model-name", default="ticket-router", help="Registered model name (default: ticket-router).")
    r.add_argument("--tracking-uri", default="sqlite:///mlflow.db", help="MLflow URI (default: sqlite:///mlflow.db).")
    r.add_argument("--output", "-o", default="local_outputs", help="Pipeline root for artifacts (default: local_outputs).")
    return p


def _cannot_write(exc: OSError, path: str) -> int:
    print(f"smlops: cannot write {exc.filename or path}: {exc.strerror or exc}", file=sys.stderr)
    return 2


def _read_tickets(path: str):
    """A tickets CSV as text, blanks included. pandas' own errors (ParserError and EmptyDataError) and text that is
    not UTF-8 are ValueErrors that name no file."""
    import pandas as pd
    try:
        return pd.read_csv(path, dtype=str, keep_default_na=False)
    except ValueError as exc:
        raise ValueError(f"cannot read {path} as a tickets CSV: {exc}") from None


def _cmd_data(args: argparse.Namespace) -> int:
    from .data import DataSpec
    from .steps import StepError, prepare
    from .validate import validate
    if args.data_command == "combine":
        from .retrain import combine
        try:
            manifest = combine(args.base, args.recent, args.output)
        except (OSError, KeyError, ValueError) as exc:     # ValueError: an empty or non-UTF-8 split file
            print(f"smlops: {exc}", file=sys.stderr)
            return 2
        except StepError as exc:
            print(f"smlops: {exc}", file=sys.stderr)
            return 1
        rows = manifest["rows"]
        print(f"smlops: wrote {rows['train']} training and {rows['validation']} validation tickets (existing plus "
              f"recent) and {rows['test']} recent test tickets to {args.output}", file=sys.stderr)
        return 0
    if args.data_command == "generate":
        try:
            spec = DataSpec(n=args.n, seed=args.seed, drift=args.drift)
        except ValueError as exc:
            print(f"smlops: {exc}", file=sys.stderr)
            return 2
        try:
            manifest = prepare(spec, args.output)
        except StepError as exc:
            print(f"smlops: {exc}", file=sys.stderr)
            return 1
        except OSError as exc:          # the output is under a file, or not writable
            return _cannot_write(exc, args.output)
        print(f"smlops: wrote {spec.n} tickets to {args.output} (test fingerprint {manifest['fingerprints']['test'][:19]}...)",
              file=sys.stderr)
        return 0
    try:
        frame = _read_tickets(args.csv)
    except (OSError, ValueError) as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    report = validate(frame)
    if report.ok:
        print(f"smlops: {report.rows} tickets pass the data contract", file=sys.stderr)
        return 0
    print(f"smlops: {len(report.problems)} problem(s) in {report.rows} tickets:\n  " + "\n  ".join(report.problems),
          file=sys.stderr)
    return 1


def _cmd_train(args: argparse.Namespace) -> int:
    import mlflow
    from mlflow.exceptions import MlflowException

    from .config import ConfigError, load
    from .gate import load_policy
    from .steps import StepError, train_and_gate
    for flag, value in (("--signing-key", args.signing_key), ("--public-key", args.public_key)):
        if value is not None and not value.strip():    # read as not set: an unsigned model, an unchecked champion
            print(f"smlops: {flag} is empty; leave it out to use its environment variable, or name the key",
                  file=sys.stderr)
            return 2
    try:
        config, policy = load(args.config), load_policy(args.gate)
        mlflow.set_tracking_uri(args.tracking_uri)
        outcome = train_and_gate(args.data, config, policy, args.model_name, args.output, args.signing_key,
                                 args.public_key)
    except (ConfigError, StepError, OSError, ValueError, MlflowException) as exc:   # Mlflow: an unusable registry
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    print((Path(args.output) / "gate.md").read_text(), end="")
    state = "promoted to champion" if outcome.promoted else "registered, not promoted"
    print(f"smlops: {args.model_name} v{outcome.version} {state} (run {outcome.run_id})", file=sys.stderr)
    return 0 if outcome.passed else 1


def _absolute_sqlite(uri: str) -> str:
    """Pipeline steps run as subprocesses; a relative sqlite path must mean the same file for all of them."""
    prefix = "sqlite:///"
    if uri.startswith(prefix) and not uri[len(prefix):].startswith("/"):
        return prefix + str(Path(uri[len(prefix):]).resolve())
    return uri


def _run_local(args: argparse.Namespace) -> int:
    import mlflow
    import yaml
    from kfp import local
    from mlflow.exceptions import MlflowException

    from . import registry
    from .config import ConfigError, load
    from .data import DataSpec
    from .gate import load_policy
    from .pipeline import as_parameter, training_pipeline
    try:
        DataSpec(n=args.n, seed=args.seed, drift=args.drift)            # what data generate refuses, the data step would
        load(args.config), load_policy(args.gate)                      # fail fast, before any step runs
        train_config = as_parameter(yaml.safe_load(Path(args.config).read_text()))
        gate_policy = as_parameter(yaml.safe_load(Path(args.gate).read_text()))
    except (ConfigError, OSError, ValueError) as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    uri = _absolute_sqlite(args.tracking_uri)
    mlflow.set_tracking_uri(uri)
    try:
        before = registry.by_alias(args.model_name, registry.CHALLENGER)     # the last run's model, if any
    except MlflowException as exc:                    # before any step: the registry could not say
        print(f"smlops: cannot read {args.model_name} from the registry: {exc.message}", file=sys.stderr)
        return 2
    local.init(runner=local.SubprocessRunner(use_venv=False), pipeline_root=str(Path(args.output).resolve()),
               raise_on_error=False)
    task = training_pipeline(n=args.n, seed=args.seed, drift=args.drift, train_config=train_config,
                             gate_policy=gate_policy, model_name=args.model_name, tracking_uri=uri)
    champion = registry.by_alias(args.model_name, registry.CHAMPION)
    newest = registry.by_alias(args.model_name, registry.CHALLENGER)
    if newest is None or newest == before:       # a failed step registers nothing; the aliases are the last run's
        print("smlops: the pipeline failed before publishing a model; see the step logs above", file=sys.stderr)
        return 2
    promoted = champion is not None and champion.version == newest.version
    print(f"smlops: pipeline finished; {args.model_name} v{newest.version} "
          f"{'is the new champion' if promoted else 'was registered but not promoted'}"
          f" (champion: v{champion.version if champion else '-'})", file=sys.stderr)
    del task
    return 0 if promoted else 1


def _cmd_pipeline(args: argparse.Namespace) -> int:
    from kfp import compiler

    from .pipeline import training_pipeline
    if args.pipeline_command == "run-local":
        return _run_local(args)
    try:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        compiler.Compiler().compile(training_pipeline, args.output)
    except OSError as exc:
        return _cannot_write(exc, args.output)
    except ValueError as exc:             # KFP writes .yaml, .yml or .json and refuses any other file name
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    print(f"smlops: wrote {args.output}", file=sys.stderr)
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    import mlflow
    from mlflow.exceptions import MlflowException

    from . import registry
    from .safeload import UnsafeModelError
    from .signing import SignatureError
    if not args.public_key.strip():          # registry.load would take an empty key as "no key" and check nothing
        print("smlops: --public-key is empty; a model is only verified against a key", file=sys.stderr)
        return 2
    if args.version is not None and not args.version.strip():     # the champion would be verified in its place
        print("smlops: --version is empty; leave it out to verify the alias, or name the version", file=sys.stderr)
        return 2
    mlflow.set_tracking_uri(args.tracking_uri)
    try:
        version = registry.Version(args.model_name, args.version) if args.version else \
            registry.by_alias(args.model_name, args.alias)
    except MlflowException as exc:                    # not "no such alias": the registry could not say
        print(f"smlops: cannot read {args.model_name} from the registry: {exc.message}", file=sys.stderr)
        return 2
    if version is None:
        print(f"smlops: {args.model_name} has no alias {args.alias}", file=sys.stderr)
        return 2
    try:
        mlflow.MlflowClient().get_model_version(version.name, version.version)
    except MlflowException as exc:                    # no such version: nothing was checked, so not a failed check
        print(f"smlops: {exc.message}", file=sys.stderr)
        return 2
    try:
        registry.load(version, args.public_key)
    except (SignatureError, UnsafeModelError) as exc:
        print(f"smlops: NOT VERIFIED: {exc}", file=sys.stderr)
        return 1
    except MlflowException as exc:                    # the files could not be fetched: nothing was checked
        print(f"smlops: cannot read {version.name} v{version.version} from the registry: {exc.message}",
              file=sys.stderr)
        return 2
    print(f"smlops: {version.name} v{version.version} verified: every file matches its signature", file=sys.stderr)
    return 0


def _cmd_rollback(args: argparse.Namespace) -> int:
    import mlflow
    from mlflow.exceptions import MlflowException

    from . import registry
    mlflow.set_tracking_uri(args.tracking_uri)
    try:
        version = registry.rollback(args.model_name)
    except ValueError as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 1
    except MlflowException as exc:                    # the registry could not answer: nothing was rolled back
        print(f"smlops: cannot read {args.model_name} from the registry: {exc.message}", file=sys.stderr)
        return 2
    print(f"smlops: {args.model_name} champion is v{version.version} again. The registry follows at once; "
          f"production follows its release: revert the commit that last changed deploy/gitops/rendered/prod/",
          file=sys.stderr)
    return 0


def _cmd_retire(args: argparse.Namespace) -> int:
    import mlflow
    from mlflow.exceptions import MlflowException

    from . import registry
    mlflow.set_tracking_uri(args.tracking_uri)
    try:
        removed = registry.retire(args.model_name, args.reason, args.by)
    except (ValueError, MlflowException) as exc:
        print(f"smlops: cannot retire {args.model_name}: {exc}", file=sys.stderr)
        return 2
    print(f"smlops: {args.model_name} retired in the registry"
          f" (removed {', '.join(removed) if removed else 'no aliases, none were set'}). To finish, in one pull request:\n"
          f"  1. set retired and retired_reason in configs/models/{args.model_name}.yaml, so nothing trains it again\n"
          f"  2. delete the release in deploy/gitops/rendered/prod/; Argo CD then removes the endpoint\n"
          f"  Its versions, signatures and records stay in the registry for audit.", file=sys.stderr)
    return 0


def _cmd_drift(args: argparse.Namespace) -> int:
    import mlflow
    from mlflow.exceptions import MlflowException

    from . import registry
    from .drift import check, load_policy, markdown
    from .safeload import UnsafeModelError
    from .signing import SignatureError
    if args.public_key is not None and not args.public_key.strip():   # registry.load would check no signature
        print("smlops: --public-key is empty; leave it out to use $SMLOPS_VERIFY_KEY, or name the key",
              file=sys.stderr)
        return 2
    mlflow.set_tracking_uri(args.tracking_uri)
    try:
        champion = registry.by_alias(args.model_name, registry.CHAMPION)
    except MlflowException as exc:                    # not "no champion": the registry could not say
        print(f"smlops: cannot read {args.model_name} from the registry: {exc.message}", file=sys.stderr)
        return 2
    if champion is None:
        print(f"smlops: {args.model_name} has no champion to check", file=sys.stderr)
        return 2
    try:
        model = registry.load(champion, args.public_key)
        reference, current = _read_tickets(args.reference), _read_tickets(args.current)
        run_id = mlflow.MlflowClient().get_model_version(args.model_name, champion.version).tags.get("run_id")
        if not run_id:                                # registered by hand, not by smlops train
            raise ValueError(f"{args.model_name} v{champion.version} has no run_id tag, which smlops train gives every "
                             "version; its test accuracy cannot be looked up")
        baseline = mlflow.get_run(run_id).data.metrics.get("accuracy")      # the champion's own test accuracy
        report = check(model, reference, current, load_policy(args.policy), baseline)
    except (SignatureError, UnsafeModelError, OSError, ValueError, KeyError) as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    except MlflowException as exc:                    # the champion's files or run could not be fetched
        print(f"smlops: cannot read {args.model_name} v{champion.version} from the registry: {exc.message}",
              file=sys.stderr)
        return 2
    print(markdown(report, f"{args.model_name} v{champion.version}"), end="")
    return 1 if report["level"] == "alert" else 0


def _port_refused(port: int) -> bool:
    """True, with the reason printed, when port cannot be listened on (argparse takes any int; bind() then raises)."""
    if 1 <= port <= 65535:
        return False
    print(f"smlops: --port must be between 1 and 65535, got {port}", file=sys.stderr)
    return True


def _cmd_serve(args: argparse.Namespace) -> int:
    import logging
    import os

    from .serve.bundle import BundleError, load_verified
    if _port_refused(args.port):
        return 2
    key = args.public_key or os.environ.get("SMLOPS_VERIFY_KEY")
    if not key:
        print("smlops: a public key is required to serve (--public-key or SMLOPS_VERIFY_KEY); "
              "unverified models are never served", file=sys.stderr)
        return 2
    keys_file = args.api_keys or os.environ.get("SMLOPS_API_KEYS")
    if not keys_file:
        print("smlops: an API key file is required to serve (--api-keys or SMLOPS_API_KEYS); "
              "an endpoint anyone can call is never started", file=sys.stderr)
        return 2
    from .serve.auth import KeyFileError, load as load_keys
    try:
        served = load_verified(args.bundle, key)
    except (BundleError, OSError) as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:     # signed, yet skops, zipfile or MLflow cannot load it: whatever they raise, never serve
        print(f"smlops: refusing to serve: the signed model in {args.bundle} cannot be loaded "
              f"({type(exc).__name__}: {exc})", file=sys.stderr)
        return 2
    try:
        api_keys = load_keys(keys_file)
    except (KeyFileError, OSError) as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    import uvicorn

    from .serve.app import create_app
    import math

    from .serve.ratelimit import TicketLimiter
    if not all(math.isfinite(v) and v > 0 for v in (args.tickets_per_minute, args.burst)):
        print("smlops: --tickets-per-minute and --burst must be finite numbers above 0", file=sys.stderr)
        return 2                        # float() takes nan and inf, and either one switches the budget off
    if args.burst < 1:
        print("smlops: --burst must be at least 1: a request carries at least one ticket, and a request larger than "
              "the burst is refused every time", file=sys.stderr)
        return 2
    limiter = TicketLimiter(per_minute=args.tickets_per_minute, burst=args.burst)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    print(f"smlops: serving {served.name} v{served.version} ({served.digest}) on {args.host}:{args.port}", file=sys.stderr)
    uvicorn.run(create_app(served, api_keys, limiter), host=args.host, port=args.port, log_level="warning", server_header=False)
    return 0


def _cmd_alert_relay(args: argparse.Namespace) -> int:
    import logging
    import math

    from .relay import create_relay, github_dispatcher, log_dispatcher
    from .serve.auth import KeyFileError, load as load_keys
    if args.dry_run == bool(args.repo or args.github_token_file):
        print("smlops: give either --dry-run, or both --repo and --github-token-file", file=sys.stderr)
        return 2
    if not args.dry_run and not (args.repo and args.github_token_file):
        print("smlops: --repo and --github-token-file go together", file=sys.stderr)
        return 2
    if _port_refused(args.port):
        return 2
    if not (math.isfinite(args.cooldown) and args.cooldown >= 0):     # float() takes nan and inf
        print("smlops: --cooldown must be a finite number of seconds, 0 or more", file=sys.stderr)
        return 2
    try:
        api_keys = load_keys(args.api_keys)            # refuses a file without keys
        dispatch = log_dispatcher if args.dry_run else github_dispatcher(args.repo, args.github_token_file)
        if not args.dry_run and not Path(args.github_token_file).read_text().strip():
            raise KeyFileError(f"{args.github_token_file} is empty")
    except (KeyFileError, OSError, ValueError) as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    target = "log only (dry run)" if args.dry_run else f"repository dispatch to {args.repo}"
    print(f"smlops: alert relay on {args.host}:{args.port}, {target}", file=sys.stderr)
    uvicorn.run(create_relay(dispatch, api_keys, args.cooldown), host=args.host, port=args.port,
                log_level="warning", server_header=False)
    return 0


def _cmd_package(args: argparse.Namespace) -> int:
    import mlflow
    from mlflow.exceptions import MlflowException

    from .safeload import UnsafeModelError
    from .serve.package import PackageError, package
    from .signing import SignatureError
    mlflow.set_tracking_uri(args.tracking_uri)
    try:
        out = package(args.model_name, args.public_key, args.output, args.alias)
    except (PackageError, SignatureError, UnsafeModelError, OSError) as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 1
    except MlflowException as exc:                    # the champion's files could not be fetched
        print(f"smlops: cannot read {args.model_name} from the registry: {exc.message}", file=sys.stderr)
        return 1
    print(f"smlops: wrote bundle and Dockerfile to {out}; build it with: docker build -t <registry>/<model>:<version> {out}",
          file=sys.stderr)
    return 0


def _cmd_api_keys(args: argparse.Namespace) -> int:
    from .serve.auth import KeyFileError, add_client
    try:
        Path(args.file).parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return _cannot_write(exc, args.file)
    try:
        key = add_client(args.file, args.client)
    except (KeyFileError, OSError) as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 1
    print(key)                          # stdout only: the one time the key exists outside the client
    print(f"smlops: added {args.client} to {args.file}; give the key above to the client, it is not stored",
          file=sys.stderr)
    return 0


def _cmd_keys(args: argparse.Namespace) -> int:
    from .signing import SignatureError, generate_keys
    try:
        private, public = generate_keys(args.output)
    except SignatureError as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        return _cannot_write(exc, args.output)
    print(f"smlops: wrote {private} (keep it private) and {public} (share it with verifiers)", file=sys.stderr)
    return 0


def _cmd_promotion_request(args: argparse.Namespace) -> int:
    from .promotion import PromotionError, promotion_request
    try:
        text = promotion_request(args.run_dir)
    except PromotionError as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 1
    except UnicodeDecodeError as exc:         # the model card, the one file not read as JSON
        print(f"smlops: cannot read the run in {args.run_dir}: model_card.md is not UTF-8 text (byte {exc.start})",
              file=sys.stderr)
        return 2
    except OSError as exc:                    # not a directory, or not readable: nothing was checked
        print(f"smlops: cannot read the run in {args.run_dir}: {exc.strerror or exc} ({exc.filename})",
              file=sys.stderr)
        return 2
    if args.output:
        try:
            Path(args.output).write_text(text)
        except OSError as exc:
            print(f"smlops: {exc}", file=sys.stderr)
            return 2
    else:
        print(text, end="")
    return 0


def _cmd_render_release(args: argparse.Namespace) -> int:
    from .gitops import ReleaseError, new_release, release_dir
    output = args.output or str(release_dir(args.env))
    try:
        files = new_release(args.model_image, args.server_image, output, args.env)
    except (ReleaseError, OSError) as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    print(f"smlops: wrote the {args.env} release ({len(files)} files) to {output}; commit them in a pull "
          f"request to promote",
          file=sys.stderr)
    return 0


def _cmd_promote(args: argparse.Namespace) -> int:
    from .gitops import ReleaseError, promote, release_dir, released_images
    try:
        promote(args.source, args.target)
        model, server = released_images(args.target)
    except (ReleaseError, OSError) as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    print(f"smlops: rendered {args.target} with the images {args.source} runs (model {model.split('@')[1][:19]}..., "
          f"server {server.split('@')[1][:19]}...) to {release_dir(args.target)}; commit it in a pull request",
          file=sys.stderr)
    return 0


def _cmd_audit_summary(args: argparse.Namespace) -> int:
    from .audit import markdown, summarize
    try:
        # A byte that is not UTF-8 spoils its own line, which summarize skips, not the whole log.
        if args.log == "-":
            if hasattr(sys.stdin, "reconfigure"):
                sys.stdin.reconfigure(errors="replace")
            lines = sys.stdin.read().splitlines()
        else:
            lines = Path(args.log).read_bytes().decode("utf-8", "replace").splitlines()
    except OSError as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    print(markdown(summarize(lines)), end="")
    return 0


def _cmd_load(args: argparse.Namespace) -> int:
    from .load import LoadError, judge, load_objectives, markdown, run
    try:
        objectives = load_objectives(args.objectives)
        if args.requests < objectives.min_requests:     # judge() would refuse it after every request was sent
            raise LoadError(f"{args.requests} requests are too few to judge; the objectives need "
                            f"{objectives.min_requests}")
        try:
            key = (Path(args.api_key_file).read_text() if args.api_key_file else sys.stdin.read()).strip()
        except UnicodeDecodeError:
            raise LoadError(f"{args.api_key_file or 'stdin'} is not a text file; give the client's API key") from None
        if not key:
            raise LoadError("no API key: give --api-key-file or pass the key on stdin")
        if any(c.isspace() or not c.isprintable() for c in key):   # requests refuses such a header: all "no answer"
            raise LoadError(f"{args.api_key_file or 'stdin'} is not one API key: it holds whitespace or a line break "
                            "inside; give the client's key alone")
        report = run(args.url, key, args.requests, args.concurrency, args.tickets, rate=args.rate)
        verdict = judge(report, objectives)
    except (LoadError, OSError) as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    print(markdown(report, verdict), end="")          # first: a run's measurements are never lost to -o
    if args.output:
        try:
            Path(args.output).write_text(json.dumps({**report, "verdict": verdict}, indent=2) + "\n")
        except OSError as exc:
            print(f"smlops: {exc}", file=sys.stderr)
            return 2
    return 0 if verdict["passed"] else 1


def _cmd_verify_image(args: argparse.Namespace) -> int:
    from .images import ImageError, verify_image
    for flag, value in (("--model-image", args.model_image), ("--server-image", args.server_image)):
        if value is not None and not value.strip():        # given but empty: a failed read upstream, not "skip it"
            print(f"smlops: {flag} is empty; leave it out to skip that image, an empty one is never verified",
                  file=sys.stderr)
            return 2
    if not args.model_image and not args.server_image:
        print("smlops: give --model-image, --server-image or both", file=sys.stderr)
        return 2
    try:
        if args.server_image:
            r = verify_image(args.server_image, args.cosign_key, "server", plain_http=args.plain_http)
            print(f"smlops: server image verified: signed, provenance from this repository (commit {r['source']})",
                  file=sys.stderr)
        if args.model_image:
            r = verify_image(args.model_image, args.cosign_key, "model", model=args.model_name,
                             version=args.model_version, plain_http=args.plain_http)
            print(f"smlops: model image verified: signed, provenance for {r['model']} v{r['version']}, ML-BOM attested",
                  file=sys.stderr)
    except ImageError as exc:
        print(f"smlops: NOT VERIFIED: {exc}", file=sys.stderr)
        return 1
    return 0


def _cmd_versions(args: argparse.Namespace) -> int:
    from . import versions
    from .versions import (MIN_RELEASE_AGE_DAYS, VersionsError, as_json, load_pins, markdown, node_image_listed,
                           report)
    try:
        pins = load_pins()
    except OSError as exc:              # an installed package, as in the pipeline image, has no deploy/ beside it
        print(f"smlops: cannot read the pins in {versions.VERSIONS}: {exc.strerror or exc}; run it in a checkout of "
              f"the repository", file=sys.stderr)
        return 2
    try:
        rows = report(pins)
        node_ok = node_image_listed(pins)
    except VersionsError as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    text = markdown(rows, node_ok)
    print(text, end="")                               # first: the report is not lost to an unwritable -o
    try:
        if args.output:
            Path(args.output).write_text(text)
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(as_json(rows, node_ok), indent=2) + "\n")
    except OSError as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    ready = [r for r in rows if r.adopt_now]
    waiting = [r for r in rows if r.too_new]
    if ready:
        print(f"smlops: {len(ready)} pin(s) behind upstream: " + ", ".join(f"{r.component} {r.pinned} -> {r.ready.tag if r.too_new else r.latest}" for r in ready),
              file=sys.stderr)
    if waiting:
        print(f"smlops: {len(waiting)} newer release(s) too new to adopt: "
              + ", ".join(f"{r.component} {r.latest} from {r.adoptable_on}" + (f" ({r.ready.tag} is adoptable now)" if r.ready else "")
                          for r in waiting), file=sys.stderr)
    early = [r for r in rows if r.pinned_early]
    if early:
        print(f"smlops: {len(early)} pin(s) younger than {MIN_RELEASE_AGE_DAYS} days: "
              + ", ".join(f"{r.component} {r.pinned} (published {r.pinned_on}, adoptable from {r.pinned_adoptable_on})"
                          for r in early), file=sys.stderr)
    if not node_ok:
        print("smlops: KIND_NODE_IMAGE is not an image the pinned kind release lists", file=sys.stderr)
    return 1 if (args.strict and (ready or early)) or not node_ok else 0


def _cmd_provenance(args: argparse.Namespace) -> int:
    from .attest import ProvenanceError, predicate
    try:
        Path(args.output).write_text(json.dumps(predicate(args.kind, args.commit, args.bundle), indent=2) + "\n")
    except (ProvenanceError, OSError, KeyError, ValueError) as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    print(f"smlops: wrote {args.kind} image provenance to {args.output}", file=sys.stderr)
    return 0


def _cmd_argocd_ci(args: argparse.Namespace) -> int:
    import yaml

    from .gitops import ReleaseError, ci_argocd
    try:
        docs = ci_argocd(args.source, args.revision)
        Path(args.output).write_text(yaml.safe_dump_all(docs, sort_keys=False))
    except (ReleaseError, OSError) as exc:
        print(f"smlops: {exc}", file=sys.stderr)
        return 2
    print(f"smlops: wrote the Argo CD project and application for {args.source}:{args.revision} to {args.output}",
          file=sys.stderr)
    return 0


def _cmd_retrain_check(args: argparse.Namespace) -> int:
    from .retrain import retrain_reasons
    try:
        text = sys.stdin.read() if args.payload == "-" else Path(args.payload).read_text()
        payload = json.loads(text)
        if not isinstance(payload, dict):
            raise ValueError("the payload must be a JSON object")
        reasons = retrain_reasons(payload)
    except RecursionError:                      # from json.loads, and not a ValueError
        print("smlops: not an Alertmanager payload: nested too deeply", file=sys.stderr)
        return 2
    except (OSError, ValueError, AttributeError) as exc:
        print(f"smlops: not an Alertmanager payload: {exc}", file=sys.stderr)
        return 2
    for reason in reasons:
        print(f"smlops: retrain: {reason}", file=sys.stderr)
    if not reasons:
        print("smlops: no firing alert asks for retraining", file=sys.stderr)
    print(f"retrain={'true' if reasons else 'false'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "data":
        return _cmd_data(args)
    if args.command == "train":
        return _cmd_train(args)
    if args.command == "pipeline":
        return _cmd_pipeline(args)
    if args.command == "promotion-request":
        return _cmd_promotion_request(args)
    if args.command == "render-release":
        return _cmd_render_release(args)
    if args.command == "promote":
        return _cmd_promote(args)
    if args.command == "audit-summary":
        return _cmd_audit_summary(args)
    if args.command == "load":
        return _cmd_load(args)
    if args.command == "verify-image":
        return _cmd_verify_image(args)
    if args.command == "versions":
        return _cmd_versions(args)
    if args.command == "provenance":
        return _cmd_provenance(args)
    if args.command == "argocd-ci":
        return _cmd_argocd_ci(args)
    if args.command == "retrain-check":
        return _cmd_retrain_check(args)
    if args.command == "keys":
        return _cmd_keys(args)
    if args.command == "api-keys":
        return _cmd_api_keys(args)
    if args.command == "verify":
        return _cmd_verify(args)
    if args.command == "drift":
        return _cmd_drift(args)
    if args.command == "serve":
        return _cmd_serve(args)
    if args.command == "package":
        return _cmd_package(args)
    if args.command == "alert-relay":
        return _cmd_alert_relay(args)
    if args.command == "rollback":
        return _cmd_rollback(args)
    if args.command == "retire":
        return _cmd_retire(args)
    _parser().print_help()
    return 0
