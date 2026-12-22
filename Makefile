# OpenShell 3.6 GA on the TMM cluster (api.ocp.cloud.rhai-tmm.dev)
#
# Direct Helm from the vendored charts (charts/) — no chart registry, no installer.
# Phases (see ~/.opencode/plan/openshell-36-ga-deploy.md):
#   P1  apply-namespaces apply-operators stage apply-keycloak verify-keycloak
#   P2  issuer apply-oauthclient apply-realm configure-realm grant-admin
#   P3  install verify-openshell
#   P4  CLI (README) + sandbox E2E
#
# Secrets never touch argv (Falcon captures argv): generated values are written
# to 0600 files under CONFIG_DIR and applied via stdin (--from-file / -f -).

KUBECONFIG   ?= $(HOME)/.kube/config.ibm-tmm
export KUBECONFIG

# := on purpose: NS is a common env-var name and the kubeconfig context here is
# openshell-team/... — do not let a stale env NS redirect these applies.
NS           := openshell
KC_NS        := keycloak
APPS_DOMAIN  ?= apps.ocp.cloud.rhai-tmm.dev
CONFIG_DIR   := $(HOME)/.config/openshell-rhoai/openshell-36-ga
KC_ROUTE_NAME?= keycloak   # RH-SSO v1alpha1 operator names the Route after the CR

export NS KC_NS APPS_DOMAIN CONFIG_DIR

.PHONY: help render apply-namespaces apply-operators apply-keycloak verify-keycloak \
        issuer stage apply-oauthclient apply-realm configure-realm grant-admin \
        onboard-user reconcile-members workspaces-per-user wire-opencode \
        install verify-openshell

help:
	@sed -n '2,12p' $(firstword $(MAKEFILE_LIST))

render:  ## kustomize build the whole base (sanity check)
	kustomize build base/keycloak >/dev/null && echo 'base/keycloak renders OK'
	kustomize build keycloak-realm >/dev/null && echo 'keycloak-realm renders OK'
	kustomize build openshell-install >/dev/null && echo 'openshell-install renders OK'

# ---- P1: namespace + operators + Keycloak stack ------------------------------

apply-namespaces:  ## create ns keycloak + ns openshell
	oc apply -k base/namespaces

apply-operators:  ## OperatorGroup (keycloak+openshell) + rhsso + cloudnative-pg subscriptions
	oc apply -k base/operators

stage:  ## stage $CONFIG_DIR files + in-cluster DB secrets (idempotent, prompts only)
	./openshell-install/stage-secrets.sh

apply-keycloak:  ## Keycloak CR (RH-SSO 7.6) + CNPG clusters (ns keycloak + ns openshell)
	oc apply -k base/keycloak
	oc apply -k openshell-install --wait=false

verify-keycloak:  ## pod ready + route + admin secret + discovery issuer match (README §3)
	./openshell-install/verify.sh keycloak

issuer:  ## print KEYCLOAK_URL / OIDC_ISSUER / broker redirect URL from the live Route
	@KC_HOST=$$(oc -n $(KC_NS) get route $(KC_ROUTE_NAME) -o jsonpath='{.spec.host}' 2>/dev/null) ; \
	if [ -z "$$KC_HOST" ]; then \
	  KC_HOST=$$(oc -n $(KC_NS) get route -o jsonpath='{.items[0].spec.host}'); \
	fi ; \
	echo "KEYCLOAK_URL   = https://$$KC_HOST" ; \
	echo "OIDC_ISSUER    = https://$$KC_HOST/auth/realms/openshell" ; \
	echo "BROKER_REDIRECT= https://$$KC_HOST/auth/realms/openshell/broker/tmm-openshift/endpoint"

# ---- P2: realm + OpenShift identity brokering --------------------------------

apply-oauthclient:  ## create cluster-scoped OAuthClient (secret from CONFIG_DIR via stdin)
	@[ -s "$(CONFIG_DIR)/broker-client-secret.txt" ] || { echo 'run `make stage` first'; exit 1; }
	@oc get oauthclient openshell-keycloak-broker >/dev/null 2>&1 && \
	  echo 'OAuthClient openshell-keycloak-broker already exists' || \
	  python3 openshell-install/configure.py --render-oauthclient \
	    "$(CONFIG_DIR)/broker-client-secret.txt" | oc apply -f -

apply-realm:  ## KeycloakRealm CR (realm import: roles, clients, openshift-v4 IdP)
	oc apply -k keycloak-realm
	@echo 'NOTE: RH-SSO realm import is create-only; edit spec.realm => delete + reapply the KeycloakRealm.'

configure-realm:  ## set broker + dashboard client secrets, default user role, verify (idempotent)
	python3 openshell-install/configure.py --all

grant-admin:  ## assign realm role openshell-admin to a brokered user; make grant-admin U=mhepburn@redhat.com
	@[ -n "$(U)" ] || { echo 'usage: make grant-admin U=<username>'; exit 1; }
	python3 openshell-install/configure.py --grant-admin "$(U)"

W      ?= users
WSROLE ?= user
onboard-user:  ## add a logged-in user to workspace $(W) (+maas provider); make onboard-user U=developer
	@[ -n "$(U)" ] || { echo 'usage: make onboard-user U=<username> [W=users] [WSROLE=user|admin]'; exit 1; }
	python3 openshell-install/onboard_user.py --username "$(U)" --workspace "$(W)" --role "$(WSROLE)"

reconcile-members:  ## ensure EVERY realm user is a member of $(W); make reconcile-members [W=users]
	python3 openshell-install/onboard_user.py --all --workspace "$(W)"

workspaces-per-user:  ## one workspace per OpenShift user (oc get users), user as admin; needs OPENAI_API_KEY for providers
	python3 openshell-install/onboard_user.py --per-user

wire-opencode:  ## write the MaaS/GLM opencode config into a sandbox; make wire-opencode SB=<sandbox> WS=<workspace>
	@[ -n "$(SB)" ] && [ -n "$(WS)" ] || { echo 'usage: make wire-opencode SB=<sandbox> WS=<workspace>'; exit 1; }
	python3 openshell-install/wire_opencode.py --sandbox "$(SB)" --workspace "$(WS)"

# ---- P3: OpenShell gateway + dashboard (direct helm from vendored charts) ----

install:  ## helm upgrade --install both releases from charts/ (no registry)
	helm upgrade --install openshell charts/openshell \
	  -n $(NS) -f openshell-install/gateway-values.json --wait --timeout 10m
	helm upgrade --install openshell-dashboard charts/console \
	  -n $(NS) -f openshell-install/dashboard-values.json --wait --timeout 10m

upgrade-gateway:  ## re-apply gateway values only
	helm upgrade --install openshell charts/openshell \
	  -n $(NS) -f openshell-install/gateway-values.json --wait --timeout 10m

upgrade-dashboard:  ## re-apply dashboard values only
	helm upgrade --install openshell-dashboard charts/console \
	  -n $(NS) -f openshell-install/dashboard-values.json --wait --timeout 10m

verify-openshell:  ## helm releases, rollouts, routes, gateway CA extract (README §6–7)
	./openshell-install/verify.sh openshell
