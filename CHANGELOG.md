# Changelog

## [Unreleased]

### Security
- pyarrow 26.0.1, the fixed release for GHSA-9v8h-qqgm-4m35 (a critical out-of-bounds write in the Brotli decoder it
  ships). It is in the image through mlflow.
- sqlparse 0.6.1 for GHSA-xmww-55xg-h3vc, which the dependency scan began to report on 25 December. It is in the
  lock through mlflow; the fixed release is from 1 November.
- A signed model that names `Registered_Model_Meta`, in any case, as its model file is refused. On a file system
  that ignores case (macOS, Windows) the name opened the unsigned bookkeeping file, which could be swapped after
  signing.
- Personal-data scan: a card, IBAN or phone number set with no-break spaces or en dashes is found, and so is a phone
  number with its area code in brackets. A two-letter name is hidden whole in a finding. A Turkish İ or a Kelvin
  sign in an IBAN-shaped run no longer stops the scan of the whole split, and a long run of pasted numbers is
  searched in seconds, not minutes.
- The admission drill fails when the cluster admits an unsigned image or an image by tag. It printed FAIL and exited
  0, so the cluster workflow stayed green.
- A model is promoted only over the champion the gate compared it with. When another run or a rollback moved the
  alias in between, `smlops train` now stops with exit 2 and leaves the model as challenger.
- `smlops verify-image` refuses provenance that names no source commit, and an image flag that is given but empty.
  `smlops verify` refuses an empty `--version`, which had checked the champion instead. `smlops provenance` refuses
  an ML-BOM of another model or version.
- A promotion request is refused for a `gate.json` that says passed beside a failed check or no check, and for
  scores that are NaN or infinite.
- The relay keeps the GitHub token out of its log when the token file holds a second line.
- The audit log has a line for a request with a valid key that is refused or fails, with the client and the status.
  `smlops audit-summary` counts them per client in a last column.
- Personal-data scan: an international number with its area code in brackets, a card with dots, an IBAN with dashes
  or after a reference shaped like one, accents written as combining marks, and characters that show nothing inside
  a word or number.
- An image mounted as a volume is refused in the serving namespace. Kubernetes 1.37 can mount one, and neither
  admission policy looked: an unsigned image could put its files into a serving pod.
- Admission wants a source commit in an image's provenance, as `smlops verify-image` does. Two datasets and no code
  were enough. The cluster workflow drills this and the image volume, twenty-seven checks in all.
- `smlops verify-image` holds every provenance and ML-BOM attestation of an image to admission's rules, not the first
  it finds. `cosign attest` adds attestations and never replaces one, so a bad one could sit beside a good one.
- Personal-data scan: an email address in Markdown italics (`_jane.doe@example.com_`), a phone number with its country
  code in brackets (`(+44) 20 ...`), and a name of two words or more in capitals on a form's `NAME:` line.
- Personal-data scan: a name signed on the line under a sign-off with no comma ("Best regards", then "Priya Shah"),
  "Yours faithfully" and "Best wishes", and a French phone number written in five pairs (`06 12 34 56 78`).

### Fixed
- `smlops drift` counts words as the model and the live check read them: accents stripped, any script. A batch of
  accented tickets recommended retraining, and a half-Cyrillic one passed.
- A drift policy or gate policy written as `0`, `false` or `[]` is refused; it was read as the defaults.
- `smlops versions` counts a release's 14 days from today's date in UTC. East of UTC a release read as adoptable
  hours before CI agreed. Without `deploy/versions.env` (an installed package) it says so, where it ended in a
  traceback.
- A setting below 0.0001, `c: 0.00001` say, reaches the pipeline steps as a number. It passed `smlops train` and
  then failed in the step as the text `1e-05`.
- A tickets file with a header and no rows, a config, gate policy or risk entry that is not UTF-8, and a `pipeline
  compile` output KFP cannot write are messages that name the file, not tracebacks.
- The governance diagram names `smlops train` as what enforces the evaluation gate; there is no `smlops gate`.
- JSON nested too deep is a 400 from the relay, a 422 from the model server and a message from `smlops
  retrain-check`. It was a 500, which counted towards the critical TicketRouterErrors alert, or a traceback.
- The relay refuses text that cannot be encoded before it starts a retraining run, not after, and answers its probe
  and scrape while a dispatch waits for GitHub.
- `smlops load` refuses to judge a run whose requests were redirected (a login page passed as a fast server), and an
  API key outside ASCII.
- `smlops drift` refuses a batch or reference with tickets that have no text, allows an accuracy drop of exactly the
  limit, and names the file it cannot read.
- `smlops retire` marks a model retired last, so a registry that fails on the way leaves one that can be retired
  again.
- `smlops versions` flags a pin that is itself too new also when the latest release is not.
- A settings file with an impossible date (`2027-02-30`) is named, not a bare Python error.
- The runbook of TicketRouterAccuracyDropped reads the whole audit log, not the last ten lines of each pod.
- An alert the relay refuses (a token it does not know, a body it cannot read) is counted as `refused` and logged, and
  TicketRouterRetrainTriggerFailing fires for it. Alertmanager does not send an alert again after a 4xx answer, so a
  token rotated on one side only ended retraining without a sign.
- TicketRouterErrors is a share of the requests the server accepted. A flood of 401 or 429 answers in the total hid
  that every prediction failed. For the same reason `smlops_predict_latency_seconds` leaves refused requests out:
  their answers in a millisecond pulled the 95th percentile down.
- `smlops load` ends with exit 2 when a 200 holds no prediction for each ticket. A sign-in page that answers 200
  passed as a fast server without errors.
- Personal-data scan: a date with a time after it (`05.11.2026 14:30`) was read as a phone number, and one such ticket
  blocked training.
- A signing key that is encrypted, RSA or Ed25519 is refused by its file name, and `smlops train` stops with exit 2.
  It was a traceback with exit 1, which reads as a blocked gate.
- A registered model whose file is cut off is refused by name and version in `smlops verify`, `drift` and `train`.
- A run file, bundle file, MLmodel file, signature or attestation nested too deeply is refused by name in place of a
  traceback, and `smlops audit-summary` skips such a line and counts the others.
- The risk register judges a review date by the UTC date, as retirements are dated. The same entry could be overdue on
  one machine and current on another.
- The docs say what they had left out: feedback and the ticket budget are kept per replica, so in prod feedback that
  reaches another replica gets a 404; and admission asks for an ML-BOM only of images named `ticket-router*`. A model
  image under another name is stopped by `smlops render-release`, not by the cluster.
- `TicketRouterRateLimited` no longer calls every 413 over budget: a body over the size limit is one too. The text
  names both, and feedback bodies that are too large count as those of predict do, so the alert is slightly broader.
- A public key that cannot verify (RSA, Ed25519, a private key) is named as such; the signature file was blamed.
  `smlops drift` names the model version that has no `run_id` tag; it printed only `'run_id'`.

### Changed

- `configs/drift.yaml` states today's new-word ratios beside its thresholds (0.94, 1.06, 1.14 and 1.36). It still gave
  an older generator's, by which half-shifted traffic would warn. The thresholds are the same.

## [0.11.0] - 2026-12-22

Two more review rounds, each fix with a test, and a pipeline image on Python 3.13 without pip. Empty keys and empty
expected names are refused instead of skipping a check, a signed model loads only files its signature covers, and
`verify-image` ties the ML-BOM to the model the image's provenance names. Monitoring gains an alert for a retrain relay
that is down, and commands report bad input with a message instead of a traceback.

### Security
- The dependency scan lets GHSA-rr9w-vmjp-9cg9 (pillow, no fixed release yet) through until 2027-01-21. Pillow is only
  in the lock through mlflow's matplotlib and nothing here imports it. A test refuses any ignore without a reason or
  with more than 30 days to run.
- `smlops verify --public-key ""` (an unset variable, say) printed "verified" without checking anything, as the
  registry reads an empty key as "no key"; it is refused.
- A signed model loads its weights only from inside its own signed directory: `pickled_model` set to `../x.skops` or
  an absolute path loaded a file the signature never covered. A directory named like MLflow's bookkeeping file, which
  the signing library leaves out, is refused in a signed model, so it cannot carry unsigned files.
- Image references follow the distribution spec's name grammar in `verify-image` and `render-release`: `/../`, `/./`,
  a trailing dot or a leading `-` (which cosign read as a flag) were accepted.
- The serving chart renders only into `serving`, the namespace the Kyverno policies, Argo CD projects and verify key
  cover; a release in another namespace got no signature or digest check.
- A risk entry is read only from the register: a model name such as `../elsewhere/x` loaded one from outside
  `configs/models`, which its code owners never reviewed.
- `publish-model.sh` refuses to sign provenance naming HEAD for an image built from a working tree that differs from it.
- An environment's own images are accepted on a re-render only when its committed manifests run them, not because
  its kustomization annotations name them.
- `verify-image` accepts only the ML-BOM of the model and version the image's provenance names; any model's BOM
  passed. An empty expected model or version is refused rather than skipping the check, and `drift`, `train` and
  `verify-image` refuse an empty key path instead of running unverified or unsigned.
- `safeload` refuses a signed MLmodel whose model file is one the signature leaves out (`registered_model_meta`), and
  the ML-BOM leaves that bookkeeping file out as the signature does.
- A NaN max age in the serving prediction log made every id expired, so one client could take over another's
  prediction id; it is refused, as is a log with no room.
- `smlops keys` never overwrites an existing public key, the one verifiers trust.
- A promotion request is written only when gate.json says `passed: true` (the string "false" read as a pass), for a
  release.json whose name, version and run are text, and with the model card of that same version.
- The chart, and a CI release source in GitOps, take image references only in the name grammar; the client namespace
  label must be a real label key. `publish-model.sh` refuses ignored files the image build would copy.

### Changed
- The pipeline image runs on python:3.13-slim and without the base image's pip, whose own copies of msgpack,
  setuptools and urllib3 failed the image scan (#65). It ran on python:3.12-slim.
- Dependencies, each taken after its 14 days: fastapi 0.165.2 (was 0.165.0), uvicorn 0.55.0 (was 0.54.0), kfp 2.18.3
  (was 2.18.2, pipeline recompiled), pandas 3.1.2 (was 3.1.1), pyopenssl 26.5.1 (was 26.4.0).
- New alert TicketRouterRetrainRelayDown, when Prometheus cannot scrape the relay that starts retraining; fourteen
  alerts. TicketRouterRateLimited counts feedback over a client's budget, and TicketRouterNoFeedback waits for a day
  of history before it says a day passed without feedback.
- Duplicates and the train/test overlap compare tickets as the vectorizer reads them (case, accents, spacing and
  punctuation ignored), and retraining drops recent test tickets the same way.
- The relay's one-hour cooldown is documented as covering every alert: one retrain run answers them all.
- The serving chart is 0.3.4. The relay's GitHub token mounts at `/etc/relay-github`, beside its key file: mounted
  inside the read-only key volume, the patched relay could not start.
- CI's drills run `api-keys add`, `rollback` and `retire`, as the README says; retiring a model twice is refused, so
  the first record is kept. The admission drill passes only on the refusal it drills, not on any failure.
- `smlops versions --json` gives an early pin's publish and adoptable dates. CODEOWNERS names the signing, image-check,
  pin and serving-namespace files. SECURITY.md says which upstream images still come by tag, and docs/monitoring.md
  gives the new-word ratios the generator gives today.

### Fixed
- `publish` moves the champion alias last, once the version's ML-BOM is recorded.
- Live drift counts words in any script, and its new-word ratio comes from the unrounded rate.
- Feedback that crashes is counted as `error`, never as `counted`, and feedback for an unknown model is counted.
- The load test and load drill judge p95 unrounded, and the load test keeps one connection per worker.
- The installer can be re-run on an installed cluster, and monitoring restarts so it runs the config just applied.
- Memory values in millibytes are refused and every Kubernetes memory unit is accepted.
- Generated data keeps every team under label noise; drift refuses unknown teams and shares above 1; risk entries
  must be text; the PII check finds names with an apostrophe; the model card says when a commit was not checked for
  local changes; YAML merge keys are read; a pin bumped early stays flagged after a newer release.
- A registry that cannot answer is reported as such, not as a model with no champion, and over a dozen commands and
  loaders refuse bad input (ports, key files, output paths, non-UTF-8 files, unloadable models, malformed profiles)
  with a message instead of a traceback.
- The PII check finds a name after "Hi,", names starting with an accented letter, "my name's" and a form's Name: line,
  numbers dialled abroad with 00, email addresses with accented letters and emails used as ticket ids; reports never
  quote a bad value.
- Retraining checks each split it combines against the contract, by file; training refuses splits that share a ticket;
  drift names a missing column and refuses unknown channels and tiers and a warn level above its alert level; an
  empty `SMLOPS_RISK_DIR` reads the register.
- Live accuracy drop is taken from the exact accuracy; feedback with a body that cannot be parsed is counted invalid;
  a profile whose team shares are all zero, a burst below one and an unloadable signed model are refused up front.
- Configs and serving objectives written as 0, false or [] are refused, not read as defaults; `smlops load` refuses a
  run too small to judge before it sends anything and an API key with a line break; the audit summary skips a
  feedback line without a count; `verify`, `promotion-request`, `verify-image` and `versions` report unreadable input,
  bad attestations and cut-short GitHub answers with a message instead of a traceback.

## [0.10.0] - 2026-12-20

Security fixes and review fixes across the pipeline. The image takes Debian's shadow-utils, glibc and OpenSSL fixes
(all high). Loading a model can no longer run code through a widened skops allow-list, a signature covers every file,
packaging verifies the exact files it ships, and a release reaches prod only through staging. The installer applies
no manifest it has not checked, and the defects two review rounds found are fixed, each with a test.

### Security
- The pipeline image takes Debian's shadow-utils 1:4.17.5-0+deb13u1 (passwd, login.defs) for CVE-2026-150246 (high:
  local privilege escalation), upgraded from the security archive before apt is removed; the image scan failed on it.
- The pipeline image takes Debian's glibc 2.41-12+deb13u6 (libc6, libc-bin) for CVE-2026-136270 (high: privilege
  escalation in AT_SECURE programs), upgraded from the security archive before apt is removed; the image scan failed
  on it, on main and on every open Dependabot pull request.
- The pipeline image takes Debian's OpenSSL 3.5.10-1~deb13u1 (libssl3t64, openssl, openssl-provider-legacy) for
  CVE-2026-107494 and CVE-2026-124709 (high: denial of service through QUIC frames and a QUIC memory leak), upgraded
  from the security archive before apt is removed, as zlib1g and libzstd1 already are; the image scan failed on them.
- `safeload` refuses a skops model whose MLmodel widens skops' allow-list (`skops_trusted_types`), which MLflow passed
  to skops and so let a model run code while it loaded, and one that ships a code directory MLflow would put first on
  the import path. A remote model is downloaded once, and that copy is both checked and loaded.
- A model's signature covers files named like git metadata (`.github/`, `.gitignore`), which the signing library left
  out by default, so a file added under them after signing still verified. Registry bookkeeping is excluded when a
  model is signed by a relative path too.
- `smlops verify-image` refuses provenance with fewer than two resolved dependencies, as the admission policy does.
- The PII scrubber finds a card number next to an expiry or CVV, an IBAN followed by a short word, phone numbers
  written (415)555-0134 or with a trunk 0, and a name after a lower-case greeting; a rejected ticket's report gives its
  length, not its text.
- Training registers no new version of a retired model, so `challenger` can no longer point at one.
- `smlops package` downloads the champion once and verifies those files, signature and safe format, where they lie;
  it verified one download and packaged a second. An empty `--public-key` is refused, not read as "verification off".
- `render-release` renders new images only for dev; staging and prod get only images they or the environment before
  them already run, so a release cannot reach prod without staging (the default `--env` was prod). It refuses to write
  into another environment's directory, `promote` re-renders the source release and refuses hand edits to it, and the
  model image must be in the registry's ticket-router repository, where admission checks its ML-BOM.
- The alert relay refuses a dispatch repository with a `.`/`..` segment or a trailing newline, which could move the
  dispatch URL out of `/repos/<owner>/<name>/`.
- `publish-model.sh` stops when an image fails to build or push; it went on and signed the digest an earlier run had
  left under the tag. The admission drill names its images by the registry's digest, so the unsigned-image drill
  tests the signature, not a missing image.
- TicketRouterRejectedKeys counts key guessing against `:feedback` as well as `:predict`; feedback refused for no key,
  size or schema is now counted with its reason.

### Changed
- Dependencies, each taken after its 14 days: fastapi 0.165.0 (was 0.162.6), kfp 2.18.1 (was 2.18.0, pipeline
  recompiled), requests 2.34.2 (was 2.33.0), httpx 0.29.0 (was 0.28.1), cyclonedx-python-lib 11.14.0 (was 11.12.0),
  sigstore/cosign-installer 4.1.4 (was 4.1.3), and the code review job runs agentic-code-review-tool v0.11.3.
- Kyverno stays on v1.19.2, and the image signature policy stays a ClusterPolicy. Kyverno v1.20 runs only the CEL
  policy types, and its ImageValidatingPolicy refuses every attestation signed without a transparency log, as this
  pipeline signs them, while accepting such signatures (v1.20.0 and main on 19 Dec). Tried on the cluster: the model
  pod was refused for its provenance. A test keeps Kyverno below v1.20 while the policy needs the older engine.
- `scripts/install-platform.sh` downloads Kyverno's install.yaml and applies it only if its SHA-256 is the one in
  `deploy/versions.env` (the release's checksums.txt); it applied the URL as served. cert-manager's manifest likewise,
  against a checksum taken from the release asset, as cert-manager publishes none, and KServe's CRDs and controller
  manifest. The installer now applies no URL directly.
- `smlops render-release` defaults to `--env dev`; a release reaches staging and prod through `smlops promote`.
- The serving chart is 0.3.1: the disruption budget check changed a template under 0.3.0. A test fingerprints the
  chart's templates, values and schema per version, so the next change without a version bump fails.
- The gate and publish steps of the Kubeflow pipeline never come from its cache.

### Fixed
- The kind node image is pinned by digest (`kindest/node:v1.37.0@sha256:a1ed56cf...`, the one kind v0.33.0 lists), as
  `smlops versions` said it was. It was pinned by tag, and the check passed anyway because the tag is part of the
  listed `tag@sha256:...`; it now fails on a pin without a digest.
- The cluster run installs kind and cosign at the versions in `deploy/versions.env`; `cluster.yml` repeated them, so a
  bump there left the cluster on the old ones.
- A debug container added to a serving pod (`kubectl debug`, the pods/ephemeralcontainers subresource) is checked
  for registry and digest again. A CEL policy matches a subresource only when it is listed, where a ClusterPolicy
  matches it under Pod, so since the digest policy moved to a ValidatingPolicy an ephemeral container could run any
  image by tag. The admission drill now adds one with an unsigned image, and the signature policy must refuse it.
- The model server stops reading a body at its 256 KB limit. A body sent without a Content-Length (chunked) was read
  in full before its size was checked, so one request, with or without an API key, could fill the server's memory. A
  caller without a key is now refused before any of its body is read.
- The alert relay releases its retrain cooldown and counts a failure whatever the dispatcher raised. An unreadable
  token file (a Secret not mounted yet) or a connection GitHub dropped escaped as a 500 and held the cooldown, so the
  next drift alert was suppressed for an hour and the failure was missing from `smlops_relay_retrain_requests`. An
  empty token file is refused before anything is sent.
- `smlops api-keys add` adds a client to a key file that holds only comments, which it refused as having no keys,
  and to one whose last line has no newline, which it ran into that line and broke. A client id with a trailing
  newline is refused, by `api-keys add` and in the key file: the check used `re.match` with `$`, which allows one.
- The alert relay refuses a body over 1 MB (413), whether its length is declared or it is sent in chunks; it read
  any body in full.
- A caller without an API key is refused (401) before its body is parsed: it used to get a 422 listing the fields
  the model endpoint expects, with the values it sent.
- A caller's `X-Request-ID` can no longer replace a logged prediction: one client could take over another's, so the
  owner's feedback got a 403, or reopen its own confirmed one. An id in use is answered under a fresh one.
- Feedback with more tickets than the client's burst gets a 413, as predictions do, not a 429 it would retry forever.
- Predictions refused for their size are counted in `smlops_predict_requests` whichever check refused them, and
  feedback refused for its size is no longer counted as a prediction.
- `smlops load` refuses to judge a run with refused requests (401, 404, 413, 422), as it does throttled ones: a wrong
  key or model name passed as a fast server without errors. Its percentiles are nearest-rank; p95 and p99 of 300
  requests were one rank too high.
- `smlops drift` measures accuracy on the tickets agents labelled, once there are `min_batch` of them: blank labels
  counted as wrong predictions, so a batch with 200 of 600 labelled showed a drop of 0.61 and asked for retraining.
- The data contract finds IBANs written in lower case and phone numbers written `+44 (0)20 7946 0958`.
- The cluster scripts name `--context kind-smlops` on every kubectl call after their guard, so switching kubectl to
  another cluster during a drill does not move the drill there.
- Every reviewed settings file (training config, gate and drift policies, serving objectives, risk register) is read
  with one reader that refuses a key set twice, at any depth: YAML kept the last, so a reviewer could approve one
  value and the pipeline use another. Text that is not YAML, keys that are not text, and values of the wrong type or
  range (NaN, inf, shares above 1, `min_df: 1.0`, `human_in_the_loop: "no"`, review dates with a time) are refused
  with the file named, instead of a traceback or a check that can never, or always, pass.
- A slice's macro F1 is averaged over the teams it holds: absent teams counted as 0 and shrank every slice drop
  before the gate saw it. The gate's latency percentiles are nearest-rank, as `smlops load`'s are; the load error
  rate is judged on the error count, not the rounded rate; `c: 4` and `c: 4.0` give one parameters hash.
- Drift: an agent's label is compared without surrounding spaces, an empty reference is refused rather than divided
  by, and `validate` reports every problem when some rows are malformed.
- Signature failures say what failed (a changed model, another key, a malformed signature, a missing key) instead
  of a traceback or "the model was changed"; a git status that fails records the checkout as unknown, not clean.
- `retrain.yml` fails when training crashes, not only when the gate blocks; `pipeline run-local` reports a failed
  run as failed; a pickled champion stops training with a reason; retraining data with one ticket in two splits is
  refused.
- `render()` removes files a new render no longer produces, so a release is not marked stale forever, and the chart
  refuses a disruption budget that blocks every drain. Rollback, retire and the monitoring docs name
  `deploy/gitops/rendered/prod/`, where production is released.
- `smlops serve` and `alert-relay` refuse a NaN or infinite ticket budget or cooldown, which switched the limit off;
  `load --rate nan` is refused; empty or non-UTF-8 CSVs, missing registry versions, bad retrain payloads and
  unwritable `-o` paths get a message and exit 2.
- The CI alert-routing job installs the pyyaml version uv.lock pins, and a test keeps every workflow pip pin equal to
  the lock.
- A prediction that crashes counts as a 500 in `smlops_predict_requests`, so the error-rate alert sees it; a request
  with a lone surrogate gets a 422, not a 500; a malformed or non-UTF-8 key file, release.json or unsafe bundle gets
  a message, not a traceback; `--burst` below 1, which refused every request, is refused.
- `smlops versions` marks a pin bumped to a release younger than 14 days as "pinned early" (`--strict` fails on it),
  reads `versions.env` as the shell does (quotes, comments, the last of a repeated key), and reports an unwritable
  `-o`; a release directory that lost its kustomization is stale; a Helm that cannot run is a release error.
- The ML-BOM refuses a dataset hash that is not a SHA-256 digest; malformed release.json or ML-BOM files are named.
- Dataset splits no longer depend on row order; leakage counts tickets that differ only in case or spacing; a data
  seed the splitter cannot take, or a training seed of 2**32 or more, is refused before any work.
- The model card takes its intended use from the risk register, prints scores to four decimals as the gate judges
  them, and describes a run against a champion as such; the threat model and audit diagrams draw only planned parts
  as planned.
- `retrain.yml` fails when training crashes after the gate passed; `test-alert-routing.sh` fails when it cannot read
  the alerts; the feedback drill accepts 10 to 19 confirmed tickets; `cluster-up.sh` starts a stopped registry; the
  load drill deletes its API key Secret; `deploy-model.sh` waits for Argo CD to sync this release, not the last one.
- Docs: the cluster run has twenty-five checks; CONTRIBUTING says to start the cluster workflow by hand; the security
  gaps list the relay, retirement and CI Argo CD as built.

## [0.9.0] - 2026-12-03

Security fixes and Kyverno's new policy types. Argo CD v3.6.3 fixes seven advisories, four high; uv 0.13.10, dnspython
2.9.2, OpenTelemetry 1.45.2 and the image's libzstd1 fix the rest, each taken before its 14 days because it is a
security fix. The digest policy and the serving pods' hardening move to ValidatingPolicy and MutatingPolicy ahead of
Kyverno v1.20, and `smlops versions` names an earlier release that is ready when the newest is not.

### Security
- The pipeline image takes Debian's libzstd1 1.5.7+dfsg-1+deb13u1 for CVE-2026-124851 (high: information disclosure
  through an uninitialized buffer), upgraded from the security archive before apt is removed, as zlib1g already is;
  the image scan failed on it.
- Argo CD v3.6.3 (was v3.6.2) fixes seven advisories, four high: a repository create with upsert that overwrites
  another without the update permission (GHSA-mfgm-4p7x-3ccr), an API server one unauthenticated request crashes
  (GHSA-w7rw-fg89-2cjf), stored XSS through a Helm chart's home link (GHSA-rxm8-qc6h-3c8h) and an ApplicationSet delete
  that ignores the allowed namespaces (GHSA-rvmf-gjc9-wjgq); and three moderate, among them a Helm release name
  evaluated as a template that discloses the repo-server's environment (GHSA-v2hj-322q-6cg4). The core install this
  project runs has no API server or UI, but its repo-server and controller take the rest. Published on 24 November and
  taken before its 14 days because it is a security release; the core-install manifest keeps Redis 8.10.1-alpine, and
  the installer checks it against the new recorded checksum.
- uv 0.13.10 (was 0.13.7), in CI and in the pipeline image, addresses GHSA-vjvj-3m3f-fgmm (low): a ZIP payload
  hidden by conflicting compressed sizes. It also checks that the dependency requirements in uv.lock match the locked
  versions. Published on 24 November and taken before its 14 days because it is a security fix; 0.13.8 and 0.13.9 come
  with it.
- dnspython 2.9.2 (was 2.9.0) fixes CVE-2026-128089 (GHSA-vvf4-9x63-8xvv, high), and opentelemetry-api and -sdk
  1.45.2 (were 1.45.1) fix GHSA-mf5v-w3w3-f6cg (medium). Both reach the image through MLflow. dnspython 2.9.2 was
  published on 3 November and is taken before its 14 days because it is a security fix.
- Argo CD v3.6.2 (was v3.5.7) fixes CVE-2026-77299 (GHSA-wq9v-j77v-qr26, high) in its regexp2 dependency, a pattern
  that makes memory grow without bound. It was published on 18 November and is taken before its 14 days because it is
  a security fix; v3.6.0 and v3.6.1, the minor release it patches, are past theirs. Its core-install manifest moves
  Redis to 8.10.1-alpine, and the installer's mirror holds that image's digest, the same on public.ecr.aws and Docker
  Hub. The installer checks the manifest against a recorded checksum.

### Changed
- The digest policy is a ValidatingPolicy (policies.kyverno.io/v1) with a CEL check, where it was a kyverno.io
  ClusterPolicy pattern: Kyverno v1.20 runs no legacy ClusterPolicy, and the new types run on v1.19.2 already, so the
  policies move first and Kyverno after. It now also requires the digest to be a full sha256 (64 hex digits).
- The serving pods' hardening is a MutatingPolicy: the pod's runAsNonRoot and default seccomp profile as apply
  configurations, the containers' allowPrivilegeEscalation and dropped capabilities as JSON patches (an apply
  configuration may not set an atomic list such as capabilities.drop); a container's added capabilities are kept. The
  Kyverno CLI test checks the same hardened predictor pod on v1.19.2 and v1.20.0. It applies to pods only, with
  Kyverno's autogen turned off: the copy autogen made for Deployments rewrote the typed Object.spec{...} constructors
  into a type CEL does not have, and denied the predictor Deployment, so the cluster run served no model.
- osv-scanner v2.7.1 (was v2.7.0; published 9 Nov, adoptable from 23 Nov) checks uv.lock in CI: report and
  configuration features, no change to what it finds; the binary's checksum is the release's.
- Alertmanager v0.35.0 (was v0.34.1; published 9 Nov, adoptable from 23 Nov), in the cluster and as amtool in CI. Its
  breaking changes (the auto-gomemlimit flag, named eventrecorder outputs) touch nothing here: the routing tests pass
  with its amtool, and the in-cluster image is pinned by the digest Docker Hub serves. v0.35.1 waits until 8 Dec.
- Prometheus v3.16.0 (was v3.15.1; published 5 Nov, adoptable from 19 Nov), in the cluster's monitoring and for
  promtool in CI, checked by SHA-256 and the image by digest. Its changes are to TLS external URLs, remote write,
  exemplars and query statistics, none of which the alerts and scrapes here use.
- The cluster's registry runs zot v2.1.23 (was v2.1.22; published 2 Nov, adoptable from 16 Nov). Its notes fix
  storage and garbage-collection bugs and leftover uploads after a full disk; the registry here runs with zot's
  defaults, and nothing in the notes changes pushes, pulls or signatures by digest.
- `smlops versions` names an earlier release that is already 14 days old when the newest is not, and `--strict`
  fails on it. Before, such a pin read as "too new" until the newest release aged: uv 0.13.6 (27 Oct) was adoptable
  from 10 Nov, but the report kept showing 0.13.7 (3 Nov) as too new until 17 Nov. `--json` adds `ready` and
  `ready_published`, and `adopt_now` counts the earlier release.
- Argo CD v3.5.7 (was v3.5.6; published 2 Nov, adoptable from 16 Nov), a patch release of bug fixes with the same Redis
  image; the installer checks its core-install manifest against a recorded checksum.
- uv 0.13.7 (was 0.13.5), in CI and in the pipeline image: 0.13.6 (published 27 Oct) from 12 Nov, then 0.13.7
  (published 3 Nov) from 17 Nov, the day it turned 14 days old. Bug fixes, no lockfile change.

## [0.8.0] - 2026-11-09

The pins and their rules: `smlops versions` holds a newer release back until it is 14 days old, checks the kind node
image against the kind release, and reports the newest stable release rather than the one GitHub marks latest;
Dependabot waits the same 14 days; and three high-severity advisories that failed the gates are fixed, two of them
before the wait because a known fix outweighs it.

### Security
- The pipeline image upgrades `zlib1g` from Debian's security archive before removing apt: CVE-2026-76844 and
  CVE-2026-85091 (HIGH) in the base image's 1:1.3.dfsg+really1.3.1-1+b1 failed the Trivy gate on 8 November, and the
  fixed 1:1.3.dfsg+really1.3.1-1+deb13u1 is not in a `python:3.12-slim` digest yet.
- `pyasn1` 0.6.4 to 0.6.5 in `uv.lock`, fixing four high-severity advisories (GHSA-2qm8-x737-gmw5, GHSA-9m75-vc3g-4x39,
  GHSA-fm9c-5rcf-2q5p, GHSA-mm57-4v3p-rchx) that failed the `dependencies` and `image` gates since 1 November. 0.6.5 was
  released on 27 October, so this takes it at 8 days, before the 14-day wait; a known high-severity fix outweighs the
  wait. Nothing else in the lock changed.
- `oauthlib` 4.0.0 to 4.0.1 in `uv.lock` (a dependency of kfp's Kubernetes client), fixing CVE-2026-49272 /
  GHSA-3jp2-3mrg-2vxc (HIGH) that failed the `dependencies` and `image` gates on 7 November. 4.0.1 was released on
  31 October, so this takes it at 7 days, before the 14-day wait, for the same reason as `pyasn1`. Nothing else in the
  lock changed.
- The pipeline image no longer contains apt: CVE-2026-109518 (HIGH, in `apt` and `libapt-pkg7.0` 3.0.3) failed the
  Trivy gate on 5 November. Nothing installs packages after the build, so removing apt fixes it without adopting a base
  image published the same day.

### Added
- Dependabot updates (uv, actions, docker) wait 14 days after a release, as CONTRIBUTING already said they should, and
  `tests/test_dependabot.py` holds the cooldown.
- `smlops versions` checks that the pinned kind node image, digest and all, is one the pinned kind release's notes
  list, and exits 1 when it is not; the report lists the pins it does not compare, with the reason, and a test holds
  every line of `deploy/versions.env` to one list or the other.
- `smlops versions --json` carries the node-image check as a final object beside the drift rows.
- CONTRIBUTING says that a `kfp` bump means recompiling `pipelines/ticket-router-training.yaml` in the same pull
  request, since the compiled file records the SDK version and a test compares it with a fresh compile.
- `smlops versions` holds back a newer release until it is 14 days old: the report marks it "too new", says from
  which date it qualifies, and `--strict` fails only on releases already old enough. On 2026-10-27 that held back
  cert-manager v1.21.3 (published 2026-10-23) and uv 0.13.6 (published that day).
- `smlops versions --json PATH`: the report as one object per pin, with publication and adoptable dates and whether to
  adopt it now.
- CI runs weekly as well as on every push, so the versions report in the summary stays current between pushes.
- The pull-request review workflow runs agentic-code-review-tool v0.7.0, which adds lock-file, HTTP-timeout,
  artifact-token and RBAC-escalation rules.

### Changed
- cert-manager v1.20.4 to v1.21.3 (published 2026-10-23, 14 days old). The 1.21 breaking changes are to the Helm
  chart's RBAC and metrics values; the platform applies the static manifest and uses none of them.
- `pandas` 3.0.6 to 3.1.0 and `kfp` 2.17.0 to 2.17.3, both 14 days old. kfp 2.17.3 pins `urllib3` 2.8.0 itself, so the
  resolver override that forced the CVE fix is gone from `pyproject.toml`; the lock still has 2.8.0.
- `pandera` 0.34.1 to 0.35.0 (published 2026-10-25, 14 days old). The release adds DataFusion schemas; nothing the
  platform uses changed, and the dataframe-schema tests pass unchanged. Nothing else in the lock changed.
- Pull requests are reviewed with the code review tool at v0.9.0.
- `smlops versions` reports the newest stable release (the highest plain x.y.z that is not a draft or prerelease), not
  the one GitHub marks latest, so a project that marks its release candidates is not compared against one.
- Dependabot's bumps wait the same 14 days as the platform pins before they are merged (README, governance G5).

### Fixed
- Every cluster run failed from 2026-10-29: `ubuntu-latest` had moved to Ubuntu 26.04, whose Docker reports an image
  digest after `docker push` that the registry does not hold, so the first pod to pull by digest got "not found".
  The cluster runner is pinned to `ubuntu-24.04` like everything else, and `publish-model.sh` now takes each image's
  digest from the registry's own answer after the push, which is what the cluster resolves.

## [0.7.1] - 2026-10-25

### Added
- `smlops versions`: every pin in `deploy/versions.env` against the latest release upstream, as a table in the CI
  job summary (`--strict` exits 1 when a pin is behind). Reports, never fails: a bump is a change to the cluster.
- CI job `dependencies`: osv-scanner (pinned, checksummed) scans `uv.lock` on every run and fails it on a known
  vulnerability, before any image is built.

### Changed
- Platform pins moved to the current patch releases, each verified by the cluster run: Helm v4.3.1, Kyverno v1.19.2,
  Argo CD v3.5.6, Prometheus v3.15.1, oras v1.3.6, cosign v3.1.4.
- The three acr findings on the monitoring manifests carry their reasons as suppressions: a digest substituted at
  install time, and a strategic-merge patch that inherits limits and the user from the deployment it patches.

### Security
- uv 0.13.5 (was 0.13.0) in `deploy/versions.env` and the server image: uv's bundled CA store trusted an emSign root
  whose intermediate CA keys were compromised (GHSA-hq85-5cpj-mr62, critical, fixed in 0.13.4). The checksum and the
  image digest are pinned to the new release; `certifi` in `uv.lock` already carries the matching fix (2026.10.23).

## [0.7.0] - 2026-10-24

What clients may expect, proven before the fact: serving objectives measured from inside the cluster on every
push, images verified as admission will before any release is rendered, and dependencies locked by a resolver so
updates arrive already resolved.

### Added
- **Serving objectives** in `configs/serving.yaml` (p95 under 250 ms, at most 1% of requests failing, judged over
  at least 200 requests) and `smlops load`, which sends concurrent prediction requests with a client's key,
  reports p50/p95/p99, throughput and the error rate, and exits 1 when the objectives are missed. The cluster
  workflow runs it from a pod in the support namespace, then reads the server's own p95 for the same minutes from
  Prometheus: the client's and the server's measurements have to agree. The latency alert and the dashboard's red
  line are the same objective, and tests keep the three equal.
- **`smlops verify-image`**: the checks admission makes (signature, SLSA provenance from this repository's publish
  step for the right kind, model and version, and the model image's ML-BOM), runnable from a laptop or a pipeline.
  `deploy-model.sh` runs it on both images before rendering a release, and the admission drill shows it refusing
  the unsigned and the signed-without-provenance images.
- **Chart 0.3.0**: the predictor scales on CPU utilisation between its min and max replicas
  (`autoscaling.targetCpuUtilization`, 70% by default, bounded by the schema).
- Twenty-four cluster checks on every push (was twenty).

### Changed
- **Dependencies are locked with uv.** `uv.lock` replaces the flat `requirements-lock.txt`: CI refuses a stale lock
  (`uv lock --check`), and CI, the server image and the cluster install exactly the lock (`uv sync --frozen`). The
  urllib3 CVE fix is a resolver override, `requests` is pinned as kfp pins it, and uv itself is pinned by version
  and checksum in `deploy/versions.env`. Dependabot now updates the lock as a whole; each of its five single-line
  bumps had broken the install because another package forbade the new version.
- Server provenance names `uv.lock` and its digest as the dependency lock the image was built from.
- `TicketRouterSlow` fires at the 250 ms serving objective instead of an unrelated 0.5 s.

## [0.6.0] - 2026-10-23

Is it still right, and what was it built from: agents' feedback measures live accuracy against the model's own
held-out bar, and every image carries signed provenance that admission requires.

### Added
- **Feedback endpoint** `POST /v1/models/ticket-router:feedback`: support agents' confirmed teams for a prediction,
  by request id. Only the client that asked may confirm it, once, with known teams, within its ticket budget; the
  audit line keeps counts, never teams or text.
- **Live accuracy** from feedback, against the held-out accuracy now signed into each model's reference profile,
  and live **recall per team**; `smlops_live_accuracy`, `_accuracy_drop`, `_recall{team}`, `_labelled_tickets`,
  `smlops_feedback_requests_total{outcome}`.
- Alerts: **TicketRouterAccuracyDropped** (more than 0.03 below the held-out bar for 30 minutes; critical, starts
  retraining) and **TicketRouterNoFeedback** (a day without feedback); dashboard panels for accuracy, recall per
  team and refused feedback.
- **`smlops audit-summary`**: per client the tickets sent and how many agents confirmed correct, per model digest
  the requests answered.
- **Provenance attestations:** `smlops provenance` writes SLSA v1 provenance (source commit; model, version,
  training run, signature and datasets; dependency lock), attested on both images at publish, and the ML-BOM
  attested on the model image. Kyverno requires both, with this repository's build type.
- Chart: a PodDisruptionBudget and topology spread for environments with two or more replicas (prod).
- Cluster drills, now twenty checks: an image signed with the pipeline's key but without provenance is rejected;
  feedback counted once, refused a second time, visible in Prometheus and in the audit summary.
- A test that exactly the retrain alerts in `alerts.yaml` start retraining through the relay and the workflow.

### Changed
- Releases can contain a fifth kind, the PodDisruptionBudget; every environment's project allows it.

## [0.5.0] - 2026-10-22

One Helm chart, three environments: dev, staging and prod differ only in a few lines of values, each has its own
folder, Argo CD Application and project, and a release moves between them one step at a time with the same digests.

### Added
- **Helm chart** `charts/ticket-router`: the only source of the serving manifests. Hardened defaults, images
  required by digest, a values schema that rejects unknown keys and wrong types, rate limits and resources as
  values, a README covering every value; rendered only with the Helm version pinned in `deploy/versions.env`.
- **Environments** `deploy/gitops/envs/{dev,staging,prod}`: small values files (staging has none, so it is
  prod-shaped; prod runs two to four replicas) and a target per environment.
- **Rendered releases** in `deploy/gitops/rendered/<env>/` (`smlops render-release --env`), and **promotion**
  (`smlops promote --from --to`) along dev → staging → prod only, copying exactly the previous environment's digests.
- **Argo CD per environment:** an ApplicationSet that makes one Application per rendered environment, and one
  AppProject per environment with the same fence; prod syncs on weekday working hours, by hand at any time.
- CI: the chart linted strictly in every environment; the hardening tested in every environment's render; a check
  that every committed release equals what the chart renders for it.
- A cluster drill that the endpoint runs the chart's dev release, synced under the dev project (fifteen checks).
- `docs/environments.md`; code owners for the chart.

### Changed
- The CI cluster deploys the chart's dev release, through the ApplicationSet's dev Application.
- `deploy/serving/` keeps only the namespace, which the platform owns; the old templates are gone.

### Fixed
- public.ecr.aws rate-limited anonymous pulls of Argo CD's Redis image from CI; the install falls back to the same
  image on Docker Hub, pinned to the identical digest.

## [0.4.0] - 2026-10-21

The loop closes: a drift alert starts a retraining run on its own, Argo CD delivers every release on the cluster
and undoes hand edits, a model can be rolled back or retired, and every installed package is locked.

### Added
- **Alertmanager** on the cluster, routing alerts labelled `action=retrain` to the alert relay and every alert to
  on-call, with inhibitions; routing tested with amtool in CI at a pinned, checksummed release.
- **Alert relay** (`smlops alert-relay`): turns a firing retrain alert into a GitHub repository dispatch that starts
  the retrain workflow. Bearer token checked against a stored hash, only the alert summary forwarded, a one-hour
  cooldown, 502 without cooldown when GitHub fails, outcomes on `/metrics`, and a production patch with a narrowly
  scoped token from a Secret. The CI cluster runs it as a dry run.
- **Argo CD on the CI cluster** (core install, checksum-verified): every release is pushed to the cluster registry
  as an OCI artifact and synced under the committed project; `smlops argocd-ci` derives CI's project and
  application from the committed ones, changing only the source.
- **Cluster drills**, now fourteen checks: a drift alert reaches the relay and an ordinary alert does not;
  Prometheus scrapes the relay; a hand edit to the endpoint is reverted by Argo CD; a release adding a ClusterRole
  and a Secret is refused with neither created.
- **Rollback and retirement:** `smlops rollback`, and `smlops retire`, which removes every release alias and records
  why and by whom; a `retired` date in the risk entry stops training and promotion.
- **Dependency lock** (`requirements-lock.txt`): CI, the image and the cluster install from it, and CI fails if
  anything outside it is installed.
- **Names in the PII scan:** self-introductions, greetings and sign-offs, masked like other personal data.
- An alert when the relay fails to start retraining; a dashboard panel of relay outcomes.
- Hardening tests for the monitoring manifests; a test that the docs show every check the cluster scripts make.
- Governance statuses: operate and retire (G7) built; GitOps delivery drilled under G6.

### Fixed
- Fresh installs broke overnight when sigstore 4.5.1 stopped pulling in pyOpenSSL, which model-signing imports
  without declaring; pinned, and prevented by the lock.
- A public registry error for Argo CD's Redis image failed a cluster run; the install now pulls Argo CD's images
  with retries and loads them into the node.
- `registry.rollback` existed with no command to run it.
- The architecture guide still listed model signatures and the ML-BOM as planned.

## [0.3.0] - 2026-10-20

Operating the model: only known clients can call it, it watches its own traffic for drift, alerts are tested like
code, drift leads to a retraining run the gate still judges, and releases are pull requests of rendered manifests.

### Added
- **API keys** (`smlops api-keys add`): every prediction needs a key; only SHA-256 hashes are stored, on disk and in
  the cluster's Secret; constant-time comparison; 401 with `WWW-Authenticate`; the audit line names the client.
  `smlops serve` refuses to start without a key file.
- **Rate limits:** a per-client ticket budget (600 a minute, bursts of 120 by default) answers 429 with Retry-After,
  or 413 for a batch over the burst.
- **Live drift on the serving path:** the server compares a window of recent tickets with the training profile
  signed into the model (team mix PSI; unknown words as a ratio to the model's own held-out baseline) and exports
  `smlops_live_*` metrics.
- **Alerts:** ten Prometheus rules for drift, health and endpoint abuse, with thresholds from `configs/drift.yaml`;
  unit-tested with promtool in CI at a pinned, checksummed Prometheus release.
- **Dashboard:** a Grafana dashboard generated by `scripts/grafana_dashboard.py`, drawing the alert thresholds.
- **Prometheus on the cluster:** least privilege (a Role in `serving` only, no inbound connections, restricted pods);
  the cluster workflow checks it scrapes the served model by digest, loads every rule and counts the 401 drill.
- **Retraining:** `smlops data combine` (existing plus recent tickets, judged on recent ones), `smlops retrain-check`
  (Alertmanager payload to a decision), and a `retrain` workflow that runs weekly, by hand or on a drift alert,
  with read-only permissions; the gate decides and a person approves.
- **GitOps delivery:** `smlops render-release` writes the serving manifests with both images by digest from the
  cluster registry; the cluster workflow deploys exactly those files; an Argo CD project and application confine
  releases to `serving` and the kinds they contain.
- A fourth cluster drill: a request without an API key must get 401.
- `docs/monitoring.md`; governance statuses: endpoint abuse (T9) and silent drift (T10) built.

### Fixed
- Workflow steps piped drills into `tee` under GitHub's default `bash -e`, so a failing drill passed the cluster
  run; every workflow now runs with `pipefail`, and a test enforces it.
- The keyless and outside-client drills could lose curl's output when the pod finished before kubectl attached;
  both now wait on stdin, and the outside-client drill passes only on curl's own "no connection".
- Cluster scripts acted on whatever context kubectl pointed at; they now refuse anything but the kind cluster.
- A release could not be synced under a project that forbids cluster-scoped objects, because it contained the
  namespace; the namespace now stays with the platform install.

### Security
- No workflow pastes event data into a script; drift-alert payloads reach the retraining job only through
  environment variables, and a test checks every workflow.

## [0.2.0] - 2026-10-19

Serving, and deploy-time security proven on a real cluster: a model that was not built and signed by the pipeline
cannot start, and a server cannot run a model whose signature does not verify.

### Added
- **Model server** (`smlops serve`): KServe v1 protocol; starts only after the bundle's signature verifies, with no
  bypass flag; 1-64 tickets of 1-2000 characters, no extra fields, 256 KB bodies; every response and audit line names
  the model version and signature digest; audit log without ticket text; Prometheus metrics.
- **Packaging** (`smlops package`): the verified champion as a KServe modelcar image, with its signature and ML-BOM,
  on a digest-pinned base.
- **Kubernetes manifests:** a Pod Security "restricted" serving namespace with a token-less service account; a
  ServingRuntime and InferenceService by digest; default-deny network policies with one client allowlist and no egress.
- **Admission policies (Kyverno):** signed images only in serving (server and model), cluster registry and digests only,
  and hardening of KServe's injected modelcar containers; tested offline with the Kyverno CLI in CI.
- **Cluster in CI:** kind with a zot registry, cert-manager, KServe v0.21 and Kyverno v1.19; train, sign, publish, deploy
  and call the model, then drill an unsigned image, a tag reference and an outside client, on every push.
- `docs/serving.md`; governance statuses: deploy admission (G6), tampering (T7) and pickle loading (T8) built.

### Fixed
- Loading a registry model outside training needed a tracking store a serving pod does not have; local models are now
  read from their MLmodel file.
- KServe's release manifest defaults to Serverless (Knative) and does not create its namespace; the install sets
  Standard mode and creates it, and the InferenceService pins Standard mode.
- Pods created before Kyverno registered its Pod webhook missed the hardening and were retried for minutes; the install
  now waits for the webhook.

[0.6.0]: https://github.com/sunilmehta-si/kubernetes-secure-mlops-pipeline/releases/tag/v0.6.0
[0.5.0]: https://github.com/sunilmehta-si/kubernetes-secure-mlops-pipeline/releases/tag/v0.5.0
[0.4.0]: https://github.com/sunilmehta-si/kubernetes-secure-mlops-pipeline/releases/tag/v0.4.0
[0.3.0]: https://github.com/sunilmehta-si/kubernetes-secure-mlops-pipeline/releases/tag/v0.3.0
[0.2.0]: https://github.com/sunilmehta-si/kubernetes-secure-mlops-pipeline/releases/tag/v0.2.0

## [0.1.0] - 2026-10-18

The first release: the training pipeline and the governance and security controls around it, all runnable on a
laptop CPU and in CI. Deployment to Kubernetes, admission control and live monitoring are the next phase.

### Added
- **Pipeline:** seeded support-ticket generator with a drift knob; data contract (schema, balance, duplicates,
  personal data) on the whole set and every split; content fingerprints; TF-IDF + logistic regression; evaluation with
  per-team recall, channel/tier/length slices, calibration and latency; MLflow tracking and registry with `champion`,
  `challenger` and `previous` aliases; a Kubeflow Pipelines v2 definition that runs locally and compiles for a cluster.
- **Evaluation gate (G3):** absolute floors, then no regression against the champion overall, per team and per slice.
- **Risk register (G0):** one reviewed entry per model in `configs/models/`, required before training.
- **PII scan (G1, T2):** emails, phone numbers, card numbers (Luhn) and IBANs (mod-97), reported masked.
- **Safe model format (T8):** models stored with skops; anything stored as pickle is refused before it is opened.
- **Model signing (G5, T7):** OpenSSF model signing of every stored model file; verification before any load,
  including the champion the gate compares against; `smlops keys generate` and `smlops verify`.
- **ML-BOM (G5):** a CycloneDX 1.6 bill of materials per model version, validated against the schema.
- **Provenance (G2):** git commit and a dirty-tree flag, Python, platform, image and a hash of every installed package on
  every run, with the frozen package list attached; shown in the model card.
- **Release approval (G4):** CODEOWNERS for release-deciding files; `smlops promotion-request` writes the PR body with
  an approver checklist.
- **Drift (G7, T10):** `smlops drift` with calibrated PSI, new-word and accuracy thresholds; exits 1 on an alert.
- **CI:** tests on Python 3.12 and 3.13 with two full Kubeflow local runs; image built from a digest-pinned base, run as
  a non-root user and scanned with Trivy; governance drills; pull request review; Dependabot.
- **Docs:** architecture and governance diagrams generated from code, light and dark; governance and security design
  with eight gates, roles, a threat model and the audit trail; SECURITY.md.

### Fixed
- The default dataset failed its own data contract (28% duplicate text), and the CLI and the pipeline checked data
  differently; both now share one `prepare` step.
- Train/test leakage of 37% inflated accuracy to 0.958; the honest score after the fix is 0.938 with word trigrams,
  tuned on the validation split.
- MLflow writes `registered_model_meta` into a model directory on registration, after signing; exactly that file is
  excluded from the signature, and every other file is covered.

[0.1.0]: https://github.com/sunilmehta-si/kubernetes-secure-mlops-pipeline/releases/tag/v0.1.0
