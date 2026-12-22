#!/usr/bin/env bash
# Stage everything `make` needs that must not live in git:
#   $CONFIG_DIR/dashboard-client-secret.txt   (generated; pushed to Keycloak by configure.py)
#   $CONFIG_DIR/broker-client-secret.txt      (generated; OAuthClient + Keycloak IdP share it)
#   $CONFIG_DIR/keycloak-db-password.txt      (generated; -> Secret keycloak-db-secret)
#   $CONFIG_DIR/openshell-db-password.txt     (generated; -> Secret openshell-db-bootstrap)
#   $CONFIG_DIR/ingress-ca.crt                (cluster default ingress cert CA)
#   $CONFIG_DIR/gateway-db-uri.txt            (rendered postgres URI for the installer)
# and the in-cluster Secrets the Keycloak/CNPG CRs reference.
#
# Idempotent: existing 0600 files are kept; existing Secrets are left alone.
# No secret ever appears in argv: generated values pass via stdin/heredoc only.
set -euo pipefail

CONFIG_DIR="${CONFIG_DIR:?export CONFIG_DIR (make does)}"
NS="${NS:?export NS (make does)}"
KC_NS="${KC_NS:?export KC_NS (make does)}"
umask 077
mkdir -p "$CONFIG_DIR"
chmod 700 "$CONFIG_DIR"

fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
for tool in oc openssl python3; do command -v "$tool" >/dev/null || fail "missing tool: $tool"; done
oc whoami >/dev/null 2>&1 || fail 'not connected to the cluster (KUBECONFIG)'

gen() {  # gen FILE — create with random hex if missing/empty
  local f="$CONFIG_DIR/$1"
  if [[ -s "$f" ]]; then echo "keep  $f"; else
    openssl rand -hex 24 > "$f" && chmod 600 "$f" && echo "gen   $f"
  fi
}

echo "== staging $CONFIG_DIR =="
gen dashboard-client-secret.txt
gen broker-client-secret.txt
gen keycloak-db-password.txt
gen openshell-db-password.txt

# Cluster default ingress certificate CA (issuer of the Keycloak route cert).
if [[ -s "$CONFIG_DIR/ingress-ca.crt" ]]; then
  echo "keep  ingress-ca.crt"
else
  oc -n openshift-config-managed get configmap default-ingress-cert \
    -o jsonpath='{.data.ca-bundle\.crt}' > "$CONFIG_DIR/ingress-ca.crt" \
    && chmod 600 "$CONFIG_DIR/ingress-ca.crt" && echo "gen   ingress-ca.crt"
fi

# Gateway DB URI — CNPG -rw service in ns openshell, sslmode=require (CNPG CA is
# private; the release README documents that verify-full is unsupported without
# a mounted DB CA).
OS_PW=$(cat "$CONFIG_DIR/openshell-db-password.txt")
printf 'postgresql://openshell:%s@openshell-db-rw.openshell.svc:5432/openshell?sslmode=require\n' "$OS_PW" \
  > "$CONFIG_DIR/gateway-db-uri.txt" && echo "gen   gateway-db-uri.txt"

KC_PW=$(cat "$CONFIG_DIR/keycloak-db-password.txt")

# In-cluster Secret: RH-SSO operator externalDatabase contract (POSTGRES_* keys,
# fixed name keycloak-db-secret) + the CNPG initdb keys (username/password/dbname).
apply_secret() {  # apply_secret NS NAME JSON
  oc -n "$1" get secret "$2" >/dev/null 2>&1 && { echo "keep  secret/$2 (ns $1)"; return 0; }
  printf '%s' "$3" | oc apply -n "$1" -f - >/dev/null && echo "apply secret/$2 (ns $1)"
}

apply_secret "$KC_NS" keycloak-db-secret "$(printf '%s' "$KC_PW" | python3 -c '
import json, sys
pw = sys.stdin.read().strip()
data = {
    "POSTGRES_DATABASE": "keycloak",
    # NOTE: must be the FULL internal DNS name (...svc.cluster.local). The operator
    # wraps this in an ExternalName Service `keycloak-postgresql`; with the short
    # ...svc name CoreDNS emits a CNAME to a name outside its zone and the pod
    # resolver never resolves it (live-verified 2026-12-22).
    "POSTGRES_EXTERNAL_ADDRESS": "keycloak-postgres-rw.keycloak.svc.cluster.local",
    "POSTGRES_EXTERNAL_PORT": "5432",
    "POSTGRES_USERNAME": "keycloak",
    "POSTGRES_PASSWORD": pw,
    "username": "keycloak",
    "password": pw,
    "dbname": "keycloak",
}
print(json.dumps({
    "apiVersion": "v1", "kind": "Secret",
    "metadata": {"name": "keycloak-db-secret", "namespace": "keycloak"},
    "type": "Opaque",
    "stringData": data,
}))
')"

apply_secret "$NS" openshell-db-bootstrap "$(printf '%s' "$OS_PW" | python3 -c '
import json, sys
pw = sys.stdin.read().strip()
print(json.dumps({
    "apiVersion": "v1", "kind": "Secret",
    "metadata": {"name": "openshell-db-bootstrap", "namespace": "openshell"},
    "type": "Opaque",
    "stringData": {"username": "openshell", "password": pw, "dbname": "openshell"},
}))
')"

unset KC_PW OS_PW
echo
echo "staged. next:"
echo "  make apply-keycloak && make verify-keycloak && make issuer"
echo "  make apply-oauthclient && make apply-realm && make configure-realm"
