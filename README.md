# OpenShell 3.6 GA on the TMM cluster (`api.ocp.cloud.rhai-tmm.dev`)

Standalone kustomize + Makefile automation deploying, in order:

1. namespaces `openshell` + `keycloak`
2. RH-SSO 7.6 (rhsso-operator) + CloudNativePG, one Keycloak instance, two CNPG databases
3. Keycloak realm `openshell` brokering identities from the cluster's own OpenShift
   OAuth server (Keycloak `openshift-v4` provider — identity via the OpenShift API,
   immune to the OAuth server's opaque-token/no-JWKS limitations)
4. OpenShell gateway + dashboard (two Helm releases) via the documented installer
   from the pinned release checkout (`v0.1.13-rhaiv.3` — newest tag carrying
   `config.example-rhoai-3.6-postgresql-keycloak.json`), RH images digest-pinned

Detailed design + phase gates: `~/.opencode/plan/openshell-36-ga-deploy.md`.
**Client-user onboarding (getting the CLI, gateway login, dashboard): `USER-GUIDE.md`.**
References: RHOAI 3.6 install PDF pp.149–205,
`agent-ops/guides/user-auth-keycloak.md` (client/claim model).

## Status: WORKING (2026-12-22)

Gateway + dashboard deployed, realm federated to the TMM OpenShift OAuth, end-to-end
login verified (CLI `whoami` returns the TMM identity with `openshell-user`; admin
granted via `make grant-admin`). Full runbook + every live-verified gotcha:
`~/.opencode/plan/openshell-36-ga-deploy.md`.

## Run

```bash
make apply-namespaces && make apply-operators   # P1: ns + operators (wait for CSVs)
make stage                                      # P1: $CONFIG_DIR files + DB secrets
make apply-keycloak                             # P1: Keycloak CR + both CNPG clusters
make verify-keycloak                            # P1 gate: pod/route/discovery (README §3)

make issuer                                     # P2: derive KEYCLOAK_URL / OIDC_ISSUER
make apply-oauthclient                          # P2: cluster-scoped OAuthClient (secret via stdin)
make apply-realm                                # P2: realm import (roles, clients, openshift-v4 IdP)
make configure-realm                            # P2: IdP repair + secrets + client scopes + default role
make grant-admin U=mhepburn@redhat.com          # P2: after your first login via the IdP
make verify-keycloak                            # P2 gate: issuer match + live login + token eval

make install                                    # P3: direct helm from vendored charts/
make verify-openshell                           # P3 gate: releases/rollouts/routes/CA
```

Then onboard users with **`USER-GUIDE.md`** (CLI install, gateway login, dashboard).
CLI version matches the gateway chart version → **0.1.13** (the upstream "0.1.3"
strings are stale doc values; see the chart note below). The upstream install script
refuses v0.1.13 (no RPM); install the binary tarball directly:

```bash
curl -fsSL -o /tmp/os.tar.gz \
  https://github.com/NVIDIA/OpenShell/releases/download/v0.1.13/openshell-x86_64-unknown-linux-musl.tar.gz
tar -xzf /tmp/os.tar.gz -C /tmp && install -m755 /tmp/openshell ~/.local/bin/openshell
```

**MaaS provider for sandboxes** (worked example: persistent sandbox + opencode +
GLM 5.3 Flash): profile at `openshell-install/provider-profiles/openai.yaml`,
full walkthrough in `USER-GUIDE.md` §5.

## Key facts baked into the manifests

- OCP 5.0.4 catalogs have **no rhbk-operator** → rhsso-operator (`keycloak.org/v1alpha1`).
- **No External Secrets Operator** on this cluster → secrets are generated/staged by
  `make stage` into `$CONFIG_DIR` (0600) and applied via stdin. Nothing secret in git.
- Realm model mirrors the shipped GA example: realm roles `openshell-admin` /
  `openshell-user`, `roles_claim: realm_access.roles`, plain `allowed_roles`,
  audience `openshell-api-openshell` via `oidc-audience-mapper` on the dashboard+CLI
  clients, PKCE S256 everywhere, device grant on the CLI client.
- Keycloak 18's `openshift-v4` provider has **no groups/role mapper** (verified in
  source) → `openshell-user` rides the default-roles composite; `openshell-admin`
  is granted per-user with `make grant-admin`.
- RH-SSO realm import is **create-only**: editing `keycloak-realm/realm-cr.yaml`
  means delete + re-apply of the KeycloakRealm.
- Charts: the GA example's `ghcr.io/nvidia/openshell/helm-chart:0.1.3` is **403-anonymous**
  and no 0.1.3 was ever mirrored to Red Hat's public chart org. The coherent pairing is
  everything from the release tag `v0.1.13-rhaiv.3`: gateway chart
  **`oci://quay.io/ai-openshell/charts/openshell:0.1.13`** (public RH mirror) + dashboard
  `oci://quay.io/ai-openshell/charts/console:0.1.5` + the same-release digest-pinned RH
  images + CLI 0.1.13. The "0.1.3" strings in the README/PDF/example are stale doc values.
- Databases use CNPG; the gateway connects with `sslmode=require` (CNPG's CA is
  private — the release README documents that `verify-full` is unsupported).

## Drift boundary

The installer owns the two Helm releases (`openshell`, `openshell-dashboard`) and
their Secrets/ConfigMaps. The kustomize layers own everything else. Re-running
`make install` is the documented upgrade path. Once working, this tree lifts into
`gitops-clusters` (P5) beside the `cloud-rhai-tmm` overlay.
