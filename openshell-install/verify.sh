#!/usr/bin/env bash
# Phase gates from the plan:
#   verify.sh keycloak   — P1/P2 gate: pod Ready, route, admin secret, README §3 discovery
#   verify.sh openshell  — P3 gate: helm releases, rollouts, routes, gateway CA extract
set -euo pipefail

PHASE="${1:?usage: verify.sh keycloak|openshell}"
CONFIG_DIR="${CONFIG_DIR:?export CONFIG_DIR (make does)}"
NS="${NS:?export NS (make does)}"
KC_NS="${KC_NS:?export KC_NS (make does)}"
KC_ROUTE_NAME="${KC_ROUTE_NAME:-secure-keycloak}"
umask 077

fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
for tool in oc curl python3; do command -v "$tool" >/dev/null || fail "missing tool: $tool"; done

kc_host() {
  local host
  host=$(oc -n "$KC_NS" get route "$KC_ROUTE_NAME" -o jsonpath='{.spec.host}' 2>/dev/null || true)
  [[ -n "$host" ]] || host=$(oc -n "$KC_NS" get route -o jsonpath='{.items[0].spec.host}' 2>/dev/null || true)
  [[ -n "$host" ]] || fail "no Keycloak Route in ns $KC_NS"
  echo "$host"
}

case "$PHASE" in

keycloak)
  echo '== pods =='
  oc -n "$KC_NS" get pods -l app=keycloak 2>/dev/null || oc -n "$KC_NS" get pods
  # RH-SSO 7.6 (v1alpha1) runs Keycloak as a StatefulSet
  oc -n "$KC_NS" rollout status statefulset/keycloak --timeout=120s 2>/dev/null \
    || oc -n "$KC_NS" rollout status deployment/keycloak --timeout=60s

  echo '== admin credential secret =='
  oc -n "$KC_NS" get secret credential-keycloak >/dev/null || fail 'credential-keycloak missing'

  echo '== CNPG cluster =='
  oc -n "$KC_NS" get cluster keycloak-postgres -o jsonpath='{.status.phase}{"\n"}' 2>/dev/null || \
    echo '(CNPG status unavailable)'

  echo '== OIDC discovery (README §3) =='
  KC_HOST=$(kc_host)
  OIDC_ISSUER="https://${KC_HOST}/auth/realms/openshell"
  CA_FILE="$CONFIG_DIR/ingress-ca.crt"
  CURLARGS=(--fail --silent --show-error --max-time 20)
  [[ -s "$CA_FILE" ]] && CURLARGS+=(--cacert "$CA_FILE")
  RETURNED=$(set -o pipefail; curl "${CURLARGS[@]}" \
    "${OIDC_ISSUER%/}/.well-known/openid-configuration" | \
    python3 -c 'import json,sys; print(json.load(sys.stdin)["issuer"])') \
    || fail "discovery request failed — check the Keycloak pod log for 'Could not initialize oAuth metadata'"
  echo "configured: $OIDC_ISSUER"
  echo "returned  : $RETURNED"
  [[ "$RETURNED" == "$OIDC_ISSUER" ]] || fail 'issuer mismatch'
  echo 'PASS: keycloak phase gate'
  ;;

openshell)
  echo '== helm releases =='
  helm list -n "$NS"

  echo '== rollouts =='
  oc -n "$NS" rollout status deployment/openshell --timeout=60s
  oc -n "$NS" rollout status deployment/openshell-dashboard --timeout=60s

  echo '== routes =='
  oc -n "$NS" get routes openshell openshell-dashboard

  echo '== gateway CA (README §6) =='
  [[ -f "$CONFIG_DIR/gateway-ca.crt" ]] || {
    tmp=$(mktemp "$CONFIG_DIR/.gateway-ca.XXXXXX")
    oc -n "$NS" get secret openshell-client-tls -o jsonpath='{.data.ca\.crt}' | base64 -d > "$tmp"
    openssl x509 -in "$tmp" -noout >/dev/null || { rm -f "$tmp"; fail 'invalid gateway CA'; }
    mv "$tmp" "$CONFIG_DIR/gateway-ca.crt"
  }
  openssl x509 -in "$CONFIG_DIR/gateway-ca.crt" -noout -subject -dates
  chmod 600 "$CONFIG_DIR/gateway-ca.crt"
  echo "gateway CA: $CONFIG_DIR/gateway-ca.crt"
  echo
  echo 'next: CLI + user onboarding — USER-GUIDE.md'
  echo "  mkdir -p ~/.config/openshell/gateways/$NS/mtls"
  echo "  cp $CONFIG_DIR/gateway-ca.crt ~/.config/openshell/gateways/$NS/mtls/ca.crt"
  echo '  openshell gateway add --name '"$NS"' --oidc-issuer "<OIDC_ISSUER>" \'
  echo '    --oidc-client-id openshell-cli-openshell --oidc-audience openshell-api-openshell \'
  echo "    \"https://gateway-$NS.$(oc get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}'):443\""
  echo 'PASS: openshell phase gate'
  ;;

*)
  fail "unknown phase: $PHASE (keycloak|openshell)"
  ;;
esac
