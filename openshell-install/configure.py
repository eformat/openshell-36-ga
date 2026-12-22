#!/usr/bin/env python3
"""Configuration helpers for the openshell-36-ga Keycloak realm.

All Keycloak admin traffic is in-process (urllib); secrets are read from 0600
files under $CONFIG_DIR and never appear in argv. Idempotent throughout.

Modes:
  --render-oauthclient SECRET_FILE     print the rendered OAuthClient manifest (stdout)
  --render-config                      write $CONFIG_DIR/config.json from the template
  --check                              connectivity + realm/IdP/clients report
  --all                                set client secrets + default user role + report
  --list-mappers                       list available mapper types for the tmm-openshift IdP
  --grant-admin USER                   assign realm role openshell-admin to a brokered user
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

KC_NS = os.environ.get("KC_NS", "keycloak")
CONFIG_DIR = Path(os.environ.get("CONFIG_DIR", os.path.expanduser("~/.config/openshell-rhoai/openshell-36-ga")))
REALM = "openshell"
IDP_ALIAS = "tmm-openshift"
API_CLIENT = "openshell-api-openshell"
DASHBOARD_CLIENT = "openshell-dashboard-openshell"
CLI_CLIENT = "openshell-cli-openshell"
USER_ROLE = "openshell-user"
ADMIN_ROLE = "openshell-admin"
HERE = Path(__file__).resolve().parent


def fail(msg: str) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def sh(*args: str) -> str:
    """Run a read-only oc command, return stdout."""
    res = subprocess.run(args, capture_output=True, text=True)
    if res.returncode != 0:
        fail(f"{' '.join(args[:3])}... failed: {res.stderr.strip()}")
    return res.stdout.strip()


def keycloak_host() -> str:
    # RH-SSO v1alpha1 operator names the Route after the CR ("keycloak");
    # fall back to any route in the namespace.
    res = subprocess.run(["oc", "-n", KC_NS, "get", "routes", "-o", "json"],
                         capture_output=True, text=True)
    if res.returncode != 0:
        fail(f"oc get routes failed: {res.stderr.strip()}")
    routes = json.loads(res.stdout).get("items", [])
    if not routes:
        fail("no Keycloak Route found in ns keycloak — is the Keycloak CR up?")
    for r in routes:  # prefer the main route, skip the metrics rewrite
        if r["metadata"]["name"] == "keycloak":
            return r["spec"]["host"]
    return routes[0]["spec"]["host"]


def base_url() -> str:
    return f"https://{keycloak_host()}"


def ca_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ca_file = CONFIG_DIR / "ingress-ca.crt"
    if ca_file.is_file() and ca_file.stat().st_size > 0:
        try:
            ctx.load_verify_locations(cafile=str(ca_file))
        except Exception as exc:  # noqa: BLE001
            print(f"note: could not load {ca_file}: {exc}", file=sys.stderr)
    return ctx


CTX = ca_context()


def http(method: str, url: str, *, token: str | None = None, body: dict | None = None,
         form: dict | None = None) -> tuple[int, dict | list | str]:
    data = None
    headers = {}
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, context=CTX, timeout=30) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw.strip().startswith(("{", "[")) else raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw
    except urllib.error.URLError as exc:
        fail(f"cannot reach {url}: {exc}")


def admin_token(base: str) -> str:
    pw = sh("oc", "-n", KC_NS, "get", "secret", "credential-keycloak",
            "-o", "jsonpath={.data.ADMIN_PASSWORD}")
    if not pw:
        pw = sh("oc", "-n", KC_NS, "get", "secret", "credential-keycloak",
                "-o", "jsonpath={.data.admin-password}")
    if not pw:
        fail("credential-keycloak secret has no ADMIN_PASSWORD/admin-password key")
    import base64
    pw = base64.b64decode(pw).decode()
    status, resp = http("POST", f"{base}/auth/realms/master/protocol/openid-connect/token",
                        form={"client_id": "admin-cli", "grant_type": "password",
                              "username": "admin", "password": pw})
    if status != 200 or not isinstance(resp, dict) or "access_token" not in resp:
        fail(f"admin token acquisition failed: HTTP {status}: {str(resp)[:300]}")
    return resp["access_token"]  # noqa: S105 — in-process only


def api(base: str, token: str, method: str, path: str, body: dict | list | None = None):
    return http(method, f"{base}/auth/admin/realms/{REALM}{path}", token=token, body=body)


def client_by_id(base: str, token: str, client_id: str) -> dict | None:
    status, reps = api(base, token, "GET", f"/clients?clientId={urllib.parse.quote(client_id)}")
    if status != 200 or not isinstance(reps, list):
        fail(f"clients lookup failed: HTTP {status}")
    for rep in reps:
        if rep.get("clientId") == client_id:
            return rep
    return None


def ensure_client_default_scopes(base: str, token: str) -> None:
    """Attach the realm default client scopes + audience mapper to our clients.

    The RH-SSO realm import creates clients WITHOUT the realm default client
    scopes (roles/profile/email/web-origins), so tokens carried no
    realm_access.roles and oauth2-proxy's --allowed-role 403'd. Live-verified.
    """
    default_scopes = ["profile", "email", "roles", "web-origins"]
    audience_mapper = {
        "name": "audience-openshell-api",
        "protocol": "openid-connect",
        "protocolMapper": "oidc-audience-mapper",
        "consentRequired": False,
        "config": {
            "included.client.audience": API_CLIENT,
            "id.token.claim": "false",
            "access.token.claim": "true",
        },
    }
    for cid in (API_CLIENT, DASHBOARD_CLIENT, CLI_CLIENT):
        rep = client_by_id(base, token, cid)
        if rep is None:
            fail(f"client {cid} not found — did apply-realm succeed?")
        current = rep.get("defaultClientScopes") or []
        missing = [s for s in default_scopes if s not in current]
        if missing:
            rep["defaultClientScopes"] = current + missing
            status, _ = api(base, token, "PUT", f"/clients/{rep['id']}", rep)
            if status not in (200, 204):
                fail(f"setting defaultClientScopes on {cid} failed: HTTP {status}")
            print(f"ok    {cid}: default client scopes {current + missing}")
        # the audience mapper is a client-level protocol mapper
        status, mappers = api(base, token, "GET", f"/clients/{rep['id']}/protocol-mappers/models")
        names = {m.get("name") for m in mappers} if isinstance(mappers, list) else set()
        if audience_mapper["name"] not in names:
            status, _ = api(base, token, "POST",
                            f"/clients/{rep['id']}/protocol-mappers/models", audience_mapper)
            if status not in (200, 201):
                fail(f"audience mapper creation on {cid} failed: HTTP {status}")
            print(f"ok    {cid}: audience mapper created")
        else:
            print(f"ok    {cid}: audience mapper present")


def set_client_secret(base: str, token: str, client_id: str, secret: str) -> None:
    rep = client_by_id(base, token, client_id)
    if rep is None:
        fail(f"client {client_id} not found in realm {REALM} — did apply-realm succeed?")
    status, _ = api(base, token, "PUT", f"/clients/{rep['id']}", {"secret": secret})
    if status not in (200, 204):
        fail(f"setting secret on {client_id} failed: HTTP {status}")


IDP_BASE = "/identity-provider/instances"  # RH-SSO 7.6 admin REST (NOT the modern /identityProviders)


def idp_path(suffix: str = "") -> str:
    return f"{IDP_BASE}/{IDP_ALIAS}{suffix}"


def ensure_idp(base: str, token: str, broker_secret: str) -> None:
    """Create/repair the tmm-openshift IdP via the admin API (legacy path family)."""
    idp = {
        "alias": IDP_ALIAS,
        "providerId": "openshift-v4",
        "enabled": True,
        "trustEmail": True,
        "storeToken": False,
        "firstBrokerLoginFlowAlias": "first broker login",
        "config": {
            "baseUrl": "https://api.ocp.cloud.rhai-tmm.dev:6443",
            "clientId": "openshell-keycloak-broker",
            "clientSecret": broker_secret,
            "defaultScope": "user:info",
            "useJwksUrl": "false",
        },
    }
    status, existing = api(base, token, "GET", idp_path())
    if status == 200 and isinstance(existing, dict):
        # mappers live in a sub-resource; strip them from the PUT body
        status, _ = api(base, token, "PUT", idp_path(), idp)
        if status not in (200, 204):
            fail(f"IdP update failed: HTTP {status}")
        print(f"ok    IdP {IDP_ALIAS} updated (openshift-v4)")
    else:
        status, resp = api(base, token, "POST", IDP_BASE, idp)
        if status not in (200, 201, 204):
            fail(f"IdP creation failed: HTTP {status}: {str(resp)[:300]}")
        print(f"ok    IdP {IDP_ALIAS} created (openshift-v4)")
    ensure_idp_mappers(base, token)


def ensure_idp_mappers(base: str, token: str) -> None:
    mapper = {
        "name": "email-from-username",
        "identityProviderAlias": IDP_ALIAS,  # required on RH-SSO 7.6: else the
        # identity_provider_mapper insert violates the idp_alias NOT NULL constraint
        "identityProviderMapper": "openshift-v4-user-attribute-mapper",
        "config": {
            "jsonField": "metadata.name",
            "user.attribute": "email",
            # NO syncMode: RH-SSO 7.6 (18.0.22-redhat) does valueOf() on the raw
            # string in IdentityProviderMapperModel.getSyncMode — lowercase
            # "force" throws IllegalArgumentException on every SECOND login
            # (updateFederatedIdentity path) and the broker page shows
            # "Unexpected error when authenticating with identity provider".
            # Omitted key -> default INHERIT, which is what worked originally.
        },
    }
    status, existing = api(base, token, "GET", idp_path("/mappers"))
    existing_by_name = {m.get("name"): m for m in existing} if isinstance(existing, list) else {}
    current = existing_by_name.get(mapper["name"])
    if current is not None and current.get("config") == mapper["config"] \
            and current.get("identityProviderMapper") == mapper["identityProviderMapper"]:
        print("ok    IdP mapper email-from-username present")
        return
    # The RH-SSO operator's realm import can leave a BROKEN or half-written
    # mapper (live-verified: transient 'Attribute is not configured' +
    # IdentityProviderMapperSyncMode valueOf crash during re-import). Name
    # presence is not enough — repair on any config mismatch.
    if current is not None:
        status, _ = api(base, token, "DELETE", f"{idp_path('/mappers')}/{current['id']}")
        if status not in (200, 204):
            fail(f"IdP mapper delete failed: HTTP {status}")
    status, resp = api(base, token, "POST", idp_path("/mappers"), mapper)
    if status not in (200, 201, 204):
        fail(f"IdP mapper creation failed: HTTP {status}: {str(resp)[:200]}")
    print("ok    IdP mapper email-from-username created/repaired")


def set_idp_secret(base: str, token: str, secret: str) -> None:
    status, idp = api(base, token, "GET", idp_path())
    if status != 200 or not isinstance(idp, dict):
        fail(f"IdP {IDP_ALIAS} not found: HTTP {status}")
    idp.setdefault("config", {})["clientSecret"] = secret
    status, _ = api(base, token, "PUT", idp_path(), idp)
    if status not in (200, 204):
        fail(f"updating IdP secret failed: HTTP {status}")


def ensure_default_user_role(base: str, token: str) -> None:
    """Add realm role openshell-user to the default-roles composite so every
    realm user (federated on first login) holds it. NOTE: RH-SSO 7.6 addresses
    roles by NAME under /roles/... (id-addressed paths 404 with 'Could not
    find role' — live-verified)."""
    status, role = api(base, token, "GET", f"/roles/{USER_ROLE}")
    if status != 200 or not isinstance(role, dict):
        fail(f"realm role {USER_ROLE} missing — did apply-realm succeed?")
    status, default_composite = api(base, token, "GET", f"/roles/default-roles-{REALM}")
    if status != 200 or not isinstance(default_composite, dict):
        print(f"note: no default-roles-{REALM} composite found; skipping (grant roles manually)")
        return
    status, existing = api(base, token, "GET",
                           f"/roles/default-roles-{REALM}/composites/realm")
    existing = existing if isinstance(existing, list) else []
    if any(r.get("name") == USER_ROLE for r in existing):
        print(f"ok    {USER_ROLE} already in {default_composite['name']}")
        return
    status, _ = api(base, token, "POST", f"/roles/default-roles-{REALM}/composites",
                    [{"id": role["id"], "name": USER_ROLE}])
    if status not in (200, 204):
        fail(f"adding {USER_ROLE} to default composite failed: HTTP {status}")
    print(f"ok    {USER_ROLE} added to {default_composite['name']} (every new user gets it)")


def ensure_email_verified(base: str, token: str) -> None:
    """Set emailVerified=true on realm users with an email address.

    Federated users are imported with emailVerified=false (the openshift-v4
    broker does not assert email verification), and oauth2-proxy hard-rejects
    unverified emails at callback ("email not verified: email in id_token ...
    isn't verified") — live-verified. There is no oauth2-proxy flag to skip
    that check, so we assert verification here. Idempotent; covers users
    created since the last run.
    """
    status, users = api(base, token, "GET", "/users?max=200&emailVerified=false")
    if status != 200 or not isinstance(users, list):
        fail(f"user listing failed: HTTP {status}")
    fixed = 0
    for user in users:
        if not user.get("email"):
            continue  # no email -> oauth2-proxy email check doesn't apply
        user["emailVerified"] = True
        status, _ = api(base, token, "PUT", f"/users/{user['id']}", user)
        if status not in (200, 204):
            fail(f"emailVerified update for {user.get('username')} failed: HTTP {status}")
        fixed += 1
        print(f"ok    {user.get('username')}: emailVerified=true")
    if fixed == 0:
        print("ok    all users already emailVerified")


def grant_admin(base: str, token: str, username: str) -> None:
    status, users = api(base, token, "GET",
                        f"/users?username={urllib.parse.quote(username)}&exact=true")
    if status != 200 or not isinstance(users, list) or len(users) != 1:
        console = f"{base}/auth/admin/{REALM}/console"
        fail(f"user {username!r} not found in realm {REALM} — log in once via "
             f"the tmm-openshift IdP ({console}), then re-run grant-admin")
    user_id = users[0]["id"]
    if not users[0].get("emailVerified") and users[0].get("email"):
        users[0]["emailVerified"] = True
        status, _ = api(base, token, "PUT", f"/users/{user_id}", users[0])
        if status not in (200, 204):
            fail(f"emailVerified update for {username} failed: HTTP {status}")
        print(f"ok    {username}: emailVerified=true (oauth2-proxy requires it)")
    status, roles = api(base, token, "GET", "/roles")
    admin = next((r for r in roles if r.get("name") == ADMIN_ROLE), None)
    if admin is None:
        fail(f"realm role {ADMIN_ROLE} missing")
    status, existing = api(base, token, "GET", f"/users/{user_id}/role-mappings/realm")
    names = {r.get("name") for r in existing} if isinstance(existing, list) else set()
    if ADMIN_ROLE in names:
        print(f"ok    {username} already has {ADMIN_ROLE}")
        return
    status, _ = api(base, token, "POST", f"/users/{user_id}/role-mappings/realm",
                    [{"id": admin["id"], "name": ADMIN_ROLE}])
    if status not in (200, 204):
        fail(f"grant failed: HTTP {status}")
    print(f"ok    {username} granted {ADMIN_ROLE}")


def report(base: str, token: str) -> None:
    status, realm = api(base, token, "GET", "")
    print(f"realm        : {realm.get('realm')} enabled={realm.get('enabled')}" if status == 200
          else f"realm        : NOT FOUND (HTTP {status})")
    status, idp = api(base, token, "GET", idp_path())
    if status == 200 and isinstance(idp, dict):
        cfg = idp.get("config", {})
        secret_set = cfg.get("clientSecret", "") not in ("", "SET-BY-configure.py", None)
        print(f"idp          : {idp.get('alias')} ({idp.get('providerId')}) enabled={idp.get('enabled')} "
              f"secretSet={secret_set}")
    else:
        print(f"idp          : NOT FOUND (HTTP {status})")
    for cid in (API_CLIENT, DASHBOARD_CLIENT, CLI_CLIENT):
        rep = client_by_id(base, token, cid)
        if rep is None:
            print(f"client       : {cid} NOT FOUND")
            continue
        print(f"client       : {cid} enabled={rep.get('enabled')} public={rep.get('publicClient', False)}")
    print(f"discovery    : run `make verify-keycloak` for the README §3 issuer check")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--render-oauthclient", metavar="SECRET_FILE",
                        help="print the rendered OAuthClient manifest to stdout")
    parser.add_argument("--render-config", action="store_true",
                        help="write $CONFIG_DIR/config.json from the template")
    parser.add_argument("--check", action="store_true", help="report realm/IdP/clients state")
    parser.add_argument("--all", action="store_true",
                        help="set client secrets, ensure default user role, report")
    parser.add_argument("--list-mappers", action="store_true",
                        help="list mapper types available for the tmm-openshift IdP")
    parser.add_argument("--grant-admin", metavar="USERNAME")
    args = parser.parse_args()

    if args.render_oauthclient:
        secret = Path(args.render_oauthclient).read_text().strip()
        template = (HERE.parent / "keycloak-realm" / "oauthclient.yaml.template").read_text()
        print(template.replace("SECRET_PLACEHOLDER", secret).replace("KEYCLOAK_HOST", keycloak_host()))
        return

    if args.render_config:
        template = (HERE / "config.json.template").read_text()
        rendered = template.replace("KEYCLOAK_HOST", keycloak_host())
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        out = CONFIG_DIR / "config.json"
        out.write_text(rendered)
        os.chmod(out, 0o600)
        print(f"ok    wrote {out}")
        return

    base = base_url()
    token = admin_token(base)

    if args.list_mappers:
        status, types = api(base, token, "GET", idp_path("/mapper-types"))
        if status != 200 or not isinstance(types, dict):
            fail(f"mapper-types lookup failed: HTTP {status}")
        print("\n".join(sorted(types)))
        return

    if args.grant_admin:
        grant_admin(base, token, args.grant_admin)
        return

    if args.all:
        dashboard_secret = (CONFIG_DIR / "dashboard-client-secret.txt")
        broker_secret = (CONFIG_DIR / "broker-client-secret.txt")
        for f in (dashboard_secret, broker_secret):
            if not f.is_file() or f.stat().st_size == 0:
                fail(f"{f} missing/empty — run `make stage` first")
        ensure_idp(base, token, broker_secret.read_text().strip())
        set_idp_secret(base, token, broker_secret.read_text().strip())
        print("ok    IdP tmm-openshift clientSecret set")
        set_client_secret(base, token, DASHBOARD_CLIENT, dashboard_secret.read_text().strip())
        print(f"ok    {DASHBOARD_CLIENT} secret set")
        ensure_client_default_scopes(base, token)
        ensure_default_user_role(base, token)
        ensure_email_verified(base, token)
        report(base, token)
        print("\nnext : make grant-admin U=<your-username>  (after your first login)")
        print("       make config && make preflight && make install")
        return

    if args.check:
        report(base, token)
        return

    parser.print_help()


if __name__ == "__main__":
    main()
