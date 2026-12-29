#!/usr/bin/env bash
# Try to get around the deploy-time controls; every attempt must fail, or this script fails.
#   1. an unsigned image in serving        -> rejected by verify-model-signatures (G6, T7)
#   1b. an image signed with the pipeline's key but without provenance -> rejected by the same policy (G5)
#   1e. a signed image whose provenance, signed too, names no source commit -> rejected by the same policy (G5)
#   1c. `smlops verify-image`, the pre-release check, refuses both of those images too
#   1d. a debug container (kubectl debug) with the unsigned image, added to the running model pod -> rejected too
#   2. a signed image referenced by tag    -> rejected by require-registry-and-digest
#   2b. the unsigned image mounted as a volume, not run as a container -> rejected by the same policy
#   3. a client outside the allowed namespaces calls the model -> blocked by the network policy
#   4. an allowed client without an API key                    -> 401 from the server (T9)
# Usage: scripts/drill-admission.sh WORK   (after scripts/deploy-model.sh)
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/versions.env
# Only ever the local kind cluster: never whatever cluster kubectl happens to point at.
[ "$(kubectl config current-context 2>/dev/null)" = "$KIND_CONTEXT" ] \
  || { echo "refusing to run: kubectl context is not $KIND_CONTEXT (scripts/cluster-up.sh creates it)" >&2; exit 1; }
# Every later call names the context, so switching kubectl to another cluster mid-run changes nothing here.
kubectl() { command kubectl --context "$KIND_CONTEXT" "$@"; }
work="${1:?usage: drill-admission.sh WORK_DIR}"
set -a; . "$work/images.env"; set +a
CURL_IMAGE="curlimages/curl:8.17.0@sha256:935d9100e9ba842cdb060de42472c7ca90cfe9a7c96e4dacb55e79e560b3ff40"
failed=0

pod() {   # name image [volume-image] -> a pod that meets Pod Security "restricted", so only the policies can reject it
  cat <<YAML
apiVersion: v1
kind: Pod
metadata: {name: $1, namespace: serving}
spec:
  automountServiceAccountToken: false
  securityContext: {runAsNonRoot: true, runAsUser: 65532, seccompProfile: {type: RuntimeDefault}}
  containers:
    - name: c
      image: $2
      command: ["sleep", "60"]
      securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: ["ALL"]}}
YAML
  [ -z "${3:-}" ] || printf '  volumes: [{name: v, image: {reference: "%s"}}]\n' "$3"
}

pushed() {   # repository:tag, already pushed -> repository@sha256:digest, as the registry holds it
  # From the registry, as scripts/publish-model.sh does: the digest Docker reports after a push can be one the
  # registry does not hold, and a pod naming a missing image is rejected whether or not it is signed: no proof.
  local repo="${1%:*}" tag="${1##*:}"
  curl -sSfI "http://${repo%%/*}/v2/${repo#*/}/manifests/${tag}" -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json' \
    | tr -d '\r' | awk -v repo="$repo" 'tolower($1) == "docker-content-digest:" {print repo "@" $2; found = 1} END {exit !found}'
}

expect_denied() {   # label, policy name, pod name, image [volume-image]. Never at the end of a pipe: failed=1 would be lost there
  # Two policies may refuse the same pod (an image by tag has no digest to verify either). The API server asks their
  # webhooks at once and returns one refusal, so a refusal by another policy is asked again until this one answers.
  for _ in {1..20}; do
    if out="$(pod "$3" "$4" "${5:-}" | kubectl apply -f - 2>&1)"; then
      echo "FAIL: $1 was admitted"; failed=1; return
    elif grep -q "$2" <<<"$out"; then
      echo "PASS: $1 rejected by $2"; return
    fi
  done
  echo "FAIL: $1 rejected, but not by $2: $out"; failed=1
}

# 1. unsigned: the same kind of image, pushed but never signed
printf 'FROM %s\nLABEL smlops.io/drill=unsigned\n' "$(grep '^FROM' "$work/bundle/Dockerfile" | cut -d' ' -f2)" \
  | docker build -q -t "${REGISTRY}/drill-unsigned:1" - >/dev/null
docker push -q "${REGISTRY}/drill-unsigned:1" >/dev/null
unsigned="$(pushed "${REGISTRY}/drill-unsigned:1")"
expect_denied "an unsigned image" "verify-model-signatures" drill-unsigned "$unsigned"

# 1b. signed with the real key, but by hand: no provenance attestation saying what it was built from
printf 'FROM %s\nLABEL smlops.io/drill=signed-only\n' "$(grep '^FROM' "$work/bundle/Dockerfile" | cut -d' ' -f2)" \
  | docker build -q -t "${REGISTRY}/drill-signed-only:1" - >/dev/null
docker push -q "${REGISTRY}/drill-signed-only:1" >/dev/null
signed_only="$(pushed "${REGISTRY}/drill-signed-only:1")"
COSIGN_PASSWORD="" cosign sign --yes --key "$work/keys/cosign.key" --tlog-upload=false --use-signing-config=false \
  --new-bundle-format=false --allow-http-registry "$signed_only" >/dev/null 2>&1
if out="$(pod drill-signed-only "$signed_only" | kubectl apply -f - 2>&1)"; then
  echo "FAIL: an image signed without provenance was admitted"; failed=1
elif grep -q "verify-model-signatures" <<<"$out" && grep -qi "attestation" <<<"$out"; then
  echo "PASS: an image signed by the pipeline's key but without provenance rejected by verify-model-signatures"
else
  echo "FAIL: the signed-only image was rejected, but not for missing provenance: $out"; failed=1
fi

# 1e. signed, and attested with the same key, but the provenance names two datasets and no source commit
printf 'FROM %s\nLABEL smlops.io/drill=no-commit\n' "$(grep '^FROM' "$work/bundle/Dockerfile" | cut -d' ' -f2)" \
  | docker build -q -t "${REGISTRY}/drill-no-commit:1" - >/dev/null
docker push -q "${REGISTRY}/drill-no-commit:1" >/dev/null
no_commit="$(pushed "${REGISTRY}/drill-no-commit:1")"
jq '.buildDefinition.resolvedDependencies |= [.[] | select(.digest.gitCommit | not)] + [{uri: "smlops:dataset/drill",
  digest: {sha256: ("0" * 64)}}]' "$work/provenance-server.json" > "$work/provenance-no-commit.json"
COSIGN_PASSWORD="" cosign sign --yes --key "$work/keys/cosign.key" --tlog-upload=false --use-signing-config=false \
  --new-bundle-format=false --allow-http-registry "$no_commit" >/dev/null 2>&1
COSIGN_PASSWORD="" cosign attest --yes --key "$work/keys/cosign.key" --type slsaprovenance1 \
  --predicate "$work/provenance-no-commit.json" --tlog-upload=false --use-signing-config=false \
  --new-bundle-format=false --allow-http-registry "$no_commit" >/dev/null 2>&1
if out="$(pod drill-no-commit "$no_commit" | kubectl apply -f - 2>&1)"; then
  echo "FAIL: an image whose provenance names no source commit was admitted"; failed=1
elif grep -q "verify-model-signatures" <<<"$out" && grep -qi "attestation checks failed" <<<"$out"; then
  echo "PASS: an image whose signed provenance names no source commit rejected by verify-model-signatures"
else
  echo "FAIL: the image without a source commit was rejected, but not for its provenance: $out"; failed=1
fi

# 1d. a debug container added to the running model pod (what `kubectl debug` does): the unsigned image again. It
# arrives through the pods/ephemeralcontainers subresource, which the CEL policies cover only because they list it.
# Server-side dry run: nothing is added either way. The container meets Pod Security "restricted", so only the
# policy can refuse it.
predictor="$(kubectl -n serving get pod -l serving.kserve.io/inferenceservice=ticket-router \
  -o jsonpath='{.items[0].metadata.name}')"
patch="$(jq -cn --arg image "$unsigned" '{spec: {ephemeralContainers: [{name: "drill-debug", image: $image,
  command: ["sleep", "60"], targetContainerName: "kserve-container",
  securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: ["ALL"]}}}]}}')"
if out="$(kubectl -n serving patch pod "$predictor" --subresource=ephemeralcontainers --type=merge \
            -p "$patch" --dry-run=server 2>&1)"; then
  echo "FAIL: a debug container with an unsigned image was added to $predictor"; failed=1
elif grep -q "verify-model-signatures" <<<"$out"; then
  echo "PASS: a debug container with an unsigned image rejected by verify-model-signatures"
else
  echo "FAIL: the debug container was rejected, but not by verify-model-signatures: $out"; failed=1
fi

# 1c. the pre-release check must agree with admission on both images, and refuse each for the reason drilled: a
# refusal for anything else (smlops or cosign missing, a registry that cannot answer) proves nothing.
for case in "unsigned|$unsigned|signature" "signed without provenance|$signed_only|attestation|provenance"; do
  IFS='|' read -r what image reason <<<"$case"
  if out="$(smlops verify-image --model-image "$image" --cosign-key "$work/keys/cosign.pub" --plain-http 2>&1)"; then
    echo "FAIL: smlops verify-image accepted an $what image"; failed=1
  elif grep -q "NOT VERIFIED" <<<"$out" && grep -qiE "$reason" <<<"$out"; then
    echo "PASS: smlops verify-image refused the $what image before any release was rendered"
  else
    echo "FAIL: smlops verify-image failed on the $what image, but not for its missing ${reason//|/ or }: $out"
    failed=1
  fi
done

# 2. signed image, but by tag: what runs could change after approval
expect_denied "an image referenced by tag" "require-registry-and-digest" drill-by-tag "${MODEL_IMAGE%@*}:v1"
# 2b. a properly signed container, with the unsigned image's files mounted beside it
expect_denied "an unsigned image mounted as a volume" "require-registry-and-digest" drill-volume "$SERVER_IMAGE" "$unsigned"

# 3. network: a namespace without smlops.io/model-clients=true
kubectl create namespace outsider --dry-run=client -o yaml | kubectl apply -f - >/dev/null
url="http://ticket-router-predictor.serving.svc.cluster.local/v1/models/ticket-router"
# Only curl's own "no connection" (status 000) passes: if kubectl itself fails, the drill proves nothing and fails.
# A header arrives on stdin (-H @-), so curl waits for kubectl to attach and its output is never lost.
code="$(printf 'X-Drill: outsider\n' \
  | kubectl -n outsider run "probe-$(date +%s)" --rm -i --quiet --restart=Never --image "$CURL_IMAGE" -- \
    -s -o /dev/null -w '%{http_code}' --max-time 8 -H @- "$url" || true)"
if [ "$code" = "000" ]; then
  echo "PASS: a client outside the allowed namespaces could not reach the model"
elif [ -z "$code" ]; then
  echo "FAIL: the outside-client probe did not run, so the network policy is unproven"; failed=1
else
  echo "FAIL: a client outside the allowed namespaces reached the model (HTTP $code)"; failed=1
fi
# 4. right namespace, no key. The body goes in on stdin (-d @-), so curl waits until kubectl has attached: a
# container that finishes first loses its output, and the drill read an empty status code on some runs.
code="$(printf '%s' '{"instances": [{"text": "my parcel never arrived"}]}' \
  | kubectl -n support run "nokey-$(date +%s)" --rm -i --quiet --restart=Never --image "$CURL_IMAGE" -- \
    -s -o /dev/null -w '%{http_code}' --max-time 10 -X POST -H "content-type: application/json" -d @- \
    "${url}:predict" || true)"
if [ "$code" = "401" ]; then
  echo "PASS: a request without an API key was refused (401)"
else
  echo "FAIL: a request without an API key got HTTP $code"; failed=1
fi
exit "$failed"
