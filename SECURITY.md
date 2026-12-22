# Security policy

## Reporting a vulnerability

Please report security problems privately, not in a public issue or pull request.
Use **Security → Report a vulnerability** on this repository (GitHub private vulnerability reporting).
Include what you found, how to reproduce it, and what an attacker could do with it.

You can expect an acknowledgement within 3 working days and an assessment within 10. Fixes are released as soon as
they are ready, with credit to the reporter unless you ask otherwise.

## Supported versions

This project is pre-1.0: only the latest commit on `main` and the latest release receive security fixes.

## Scope

In scope: the code in this repository, its pipeline image, its CI workflows, and the controls described in the
threat model, including ways to:

- get a model promoted that should have been blocked by the evaluation gate or data contract;
- make a pipeline step load or run a model that is not stored in the safe format;
- break the provenance chain (a model whose data, parameters or code cannot be traced);
- obtain secrets or write access through the CI workflows, including through event data such as a drift-alert payload;
- get an image or model past admission control on the cluster (unsigned, by tag, or from another registry);
- call the model endpoint without a valid API key, recover a key from what the cluster stores, or exceed a client's
  ticket budget;
- hide drift or abuse from monitoring, or start or skip retraining against the rules in `alerts.yaml`;
- call the alert relay without its token, make it forward more than the alert summary, or start retraining from
  an alert that does not carry `action=retrain`;
- get Argo CD to apply something outside its project (another namespace, a cluster-scoped object, a kind no
  release contains), or keep a hand edit on the cluster against the release;
- install a dependency version other than the one in `uv.lock`;
- make the chart render a weaker workload in any environment (root, privilege escalation, a writable root
  filesystem, egress, an image by tag), or commit a release that differs from what the chart renders;
- move a release into prod without it having run in staging, or with different digests from staging;
- confirm a prediction your client did not ask for, count a ticket twice, or otherwise skew live accuracy through
  the feedback endpoint (the input to the next training run);
- get an image admitted without provenance from this repository's publish step, or a model image without its
  ML-BOM, even with the signing key.

## Keys and credentials in this project

- Model signing and image signing keys are generated per run (CI) or locally (`smlops keys generate`) and never
  committed; `keys/` is git-ignored and private keys are written with mode 0600.
- API keys are printed once when created; the server and the cluster hold only their SHA-256 hashes. The alert
  relay works the same way: Alertmanager holds its token, the relay only the hash.
- The relay's GitHub token, on a real cluster, is a fine-grained token for this repository with Contents: write
  only, mounted from a Secret and read at each dispatch; the CI cluster has none and runs the relay as a dry run.
- Argo CD runs as the core install (no UI or API server), so there is no Argo CD login or admin password at all.
- Cosign signs with `--tlog-upload=false`: a key made for one CI run is not published to a public transparency log.
- The cluster scripts act only on the local kind context (`kind-smlops`) and refuse any other.

Out of scope: vulnerabilities in third-party dependencies with no demonstrated impact on this project (report those
upstream; Dependabot and the image scan track them here), and the synthetic training data.

## Verifying a published image yourself

`smlops verify-image --model-image <ref@sha256:...> --server-image <ref@sha256:...> --cosign-key cosign.pub` makes the
checks the cluster's admission makes, with the pipeline's public key: the signature, the SLSA provenance from this
repository's publish step (for the right kind of image, model and version), and the model image's ML-BOM. It exits 1
with `NOT VERIFIED` and the reason. `deploy-model.sh` runs it before any release is rendered.

## Staying patched

Two checks run on every CI run so that a fix published upstream does not sit unused. `osv-scanner` scans `uv.lock`,
the exact set of packages CI, the image and the cluster install, against the OSV database and fails the run on a
known vulnerability. `smlops versions` compares every platform pin in `deploy/versions.env` (KServe, Kyverno, Argo
CD, Prometheus, cert-manager, cosign, Helm, uv and the rest) with the latest release upstream and prints the table
into the job summary; it reports rather than fails, because a bump changes the cluster and the cluster workflow is
what proves one. The week this was added, the feed showed uv's bundled CA store trusting a compromised root
(GHSA-hq85-5cpj-mr62) and certifi carrying the same root; both were fixed here the same day.

An advisory with no fixed release can be let through in `osv-scanner.toml`, one advisory at a time, with a reason and
an end date at most 30 days away; after that date the scan fails again. One entry is there now: GHSA-rr9w-vmjp-9cg9
in pillow, until 2027-01-21.

Every release manifest the platform installer applies
(cert-manager, KServe's CRDs and controller, Kyverno) and Argo CD's install are downloaded first and applied only if
their SHA-256 matches the one pinned beside the version, and so is every tool the workflows download themselves (kind
and cosign come from their setup actions, pinned by commit); a bump changes both lines. The container images those
manifests name, and the zot registry image `scripts/cluster-up.sh` runs, are still pulled by tag, so an image
retagged upstream would not be noticed; pinning them by digest is the next step. The images this repository runs
itself are pinned by digest: the base image, Prometheus, Alertmanager, curl for the drills, and the model and server
images it publishes.

## How this project is secured

The threat model, the controls for each threat and their status are in
[docs/governance-and-security.md](docs/governance-and-security.md#4-threat-model).
