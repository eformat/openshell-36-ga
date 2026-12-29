#!/usr/bin/env python3
"""Onboard realm users into an OpenShell workspace.

Workspaces are the hard isolation boundary for sandboxes, providers, and
members — membership is explicit (there is no auto-join), so onboarding is:
  ensure workspace -> ensure member.

The OIDC subject for `workspace member add` is the Keycloak user id (the `sub`
claim), looked up here via the admin API so the caller never handles UUIDs.

Providers are deliberately NOT provisioned here: each user creates their own
`maas` provider with their own MaaS API key (USER-GUIDE.md §5.2) — no shared
secrets anywhere.

Usage:
  onboard_user.py --username developer            # one user
  onboard_user.py --all                           # every realm user
  onboard_user.py --per-user                      # one workspace per oc-get-user
Options:
  --workspace users   target workspace for --username/--all (default: users)
  --role user         user | admin
"""
import argparse
import os
import subprocess
import sys
import importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("cfg", os.path.join(HERE, "configure.py"))
cfg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cfg)

GATEWAY = "openshell"
DEFAULT_WORKSPACE = "users"


def run(args):
    r = subprocess.run(args, capture_output=True, text=True)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def ensure_workspace(name: str) -> None:
    rc, out = run(["openshell", "workspace", "get", name, "-g", GATEWAY])
    if rc == 0:
        print(f"ok    workspace {name} exists")
        return
    rc, out = run(["openshell", "workspace", "create", "--name", name, "-g", GATEWAY])
    if rc != 0 and "already exist" not in out.lower():
        cfg.fail(f"workspace create failed: {out.strip()[:200]}")
    print(f"ok    workspace {name} created")


def ensure_member(workspace: str, subject: str, role: str, label: str) -> None:
    rc, out = run(["openshell", "workspace", "member", "list",
                   "--workspace", workspace, "-g", GATEWAY])
    if rc == 0 and subject in out:
        print(f"ok    {label} already a member of {workspace}")
        return
    rc, out = run(["openshell", "workspace", "member", "add", "--workspace", workspace,
                   "--subject", subject, "--role", role, "-g", GATEWAY])
    if rc != 0:
        cfg.fail(f"member add failed for {label}: {out.strip()[:200]}")
    print(f"ok    {label} added to {workspace} as {role}")


def subject_for(username: str) -> str:
    base = cfg.base_url()
    token = cfg.admin_token(base)
    status, users = cfg.api(base, token, "GET",
                            f"/users?username={username}&exact=true")
    if status != 200 or not isinstance(users, list) or len(users) != 1:
        cfg.fail(f"Keycloak user {username!r} not found — they must log in once "
                 f"(any OpenShell surface) before onboarding")
    return users[0]["id"]


def all_subjects() -> list:
    base = cfg.base_url()
    token = cfg.admin_token(base)
    status, users = cfg.api(base, token, "GET", "/users?max=200")
    if status != 200 or not isinstance(users, list):
        cfg.fail(f"user listing failed: HTTP {status}")
    return [(u.get("username"), u["id"]) for u in users if u.get("username")]


def oc_users() -> list:
    """(username, uid) pairs of all OpenShift User objects (`oc get users`).
    The uid is exactly what the tmm-openshift broker stores as the federated
    identity userId (live-verified against existing users' links)."""
    rc, out = run(["oc", "get", "users", "-o", "jsonpath={range .items[*]}"
                   "{.metadata.name}{\"\\t\"}{.metadata.uid}{\"\\n\"}{end}"])
    if rc != 0:
        cfg.fail(f"oc get users failed: {out.strip()[:200]}")
    pairs = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 2 and parts[0].strip() and parts[1].strip():
            pairs.append((parts[0].strip(), parts[1].strip()))
    return sorted(set(pairs))


def email_for(username: str) -> str:
    """Matches the broker-observed pattern: username as-is when it is an
    email, else username@redhat.com (developer -> developer@redhat.com)."""
    return username if "@" in username else f"{username}@redhat.com"


def api_retry(base, token, method, path, body=None, attempts: int = 3):
    """cfg.api with retry on transient TLS/connection resets (the Keycloak
    route dropped connections mid-sweep with 249 users — live-verified)."""
    import time
    last = None
    for i in range(attempts):
        try:
            return cfg.api(base, token, method, path, body)
        except (ConnectionResetError, TimeoutError, OSError) as e:
            last = e
            time.sleep(2 * (i + 1))
    cfg.fail(f"API {method} {path} failed after {attempts} attempts: {last}")


def ensure_keycloak_user(username: str, uid: str) -> str:
    """Pre-provision a Keycloak user for an OpenShift identity: enabled, with
    a verified synthesized email, and the tmm-openshift federated-identity
    link (userId = OpenShift uid) so their first login matches this account
    instead of importing a new one. Returns the Keycloak subject id."""
    base = cfg.base_url()
    token = cfg.admin_token(base)
    status, found = api_retry(base, token, "GET",
                              f"/users?username={username}&exact=true")
    if status == 200 and isinstance(found, list) and len(found) == 1:
        user_id = found[0]["id"]
    else:
        body = {"username": username, "enabled": True,
                "email": email_for(username), "emailVerified": True}
        status, resp = api_retry(base, token, "POST", "/users", body)
        if status not in (200, 201, 204):
            cfg.fail(f"user creation failed for {username}: HTTP {status}: "
                     f"{str(resp)[:200]}")
        status, found = api_retry(base, token, "GET",
                                  f"/users?username={username}&exact=true")
        if status != 200 or not isinstance(found, list) or len(found) != 1:
            cfg.fail(f"user {username} created but not found afterwards")
        user_id = found[0]["id"]

    # Link is ensured SEPARATELY from creation: a connection reset between the
    # two POSTs would otherwise leave a user that can never match its broker
    # identity (live-verified failure mode).
    status, links = api_retry(base, token, "GET",
                              f"/users/{user_id}/federated-identity")
    linked = (isinstance(links, list)
              and any(l.get("identityProvider") == "tmm-openshift"
                      and l.get("userId") == uid for l in links))
    if not linked:
        link = {"identityProvider": "tmm-openshift", "userId": uid,
                "userName": username}
        status, resp = api_retry(base, token, "POST",
                                 f"/users/{user_id}/federated-identity/tmm-openshift",
                                 link)
        if status not in (200, 201, 204):
            # some RH-SSO builds expose this as PUT
            status, resp = api_retry(base, token, "PUT",
                                     f"/users/{user_id}/federated-identity/tmm-openshift",
                                     link)
        if status not in (200, 201, 204):
            cfg.fail(f"federated-identity link failed for {username}: "
                     f"HTTP {status}: {str(resp)[:200]}")
        print(f"ok    pre-provisioned {username} (Keycloak {user_id[:8]}…, "
              f"linked to oc uid {uid[:8]}…)")
    return user_id


def sanitize_workspace(name: str) -> str:
    import re
    return re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:63]


def sweep_per_user(role: str = "admin", only: list | None = None) -> None:
    """One workspace per OpenShift user (from `oc get users`), the user as
    admin of their own workspace. Users without a Keycloak account are
    PRE-PROVISIONED first (enabled user + tmm-openshift federated-identity
    link), so the whole cluster user list is onboarded in one pass — no
    first-login prerequisite. `only` restricts the run to named users.
    Providers are NOT provisioned here: each user provisions their own `maas`
    provider with their own API key (USER-GUIDE.md §5.2) — no shared secrets."""
    users = oc_users()
    if only:
        want = set(only)
        unknown = want - {u for u, _ in users}
        if unknown:
            cfg.fail(f"not OpenShift users: {', '.join(sorted(unknown))}")
        users = [(u, uid) for u, uid in users if u in want]
    for oc_user, uid in users:
        subject = ensure_keycloak_user(oc_user, uid)
        ws = sanitize_workspace(oc_user)
        ensure_workspace(ws)
        ensure_member(ws, subject, role, oc_user)
    print("\nnext : users log in and reload the dashboard -> their own "
          "workspace is already there; they provision their own MaaS "
          "provider (USER-GUIDE.md §5.2) before creating sandboxes")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--username")
    ap.add_argument("--all", action="store_true",
                    help="onboard every realm user")
    ap.add_argument("--per-user", action="store_true",
                    help="one workspace per OpenShift user (oc get users), "
                         "user as admin of their own workspace")
    ap.add_argument("names", nargs="*",
                    help="optional user name(s) — restricts --per-user to these")
    ap.add_argument("--workspace", default=DEFAULT_WORKSPACE)
    ap.add_argument("--role", default="user", choices=["user", "admin"])
    args = ap.parse_args()
    if not args.username and not args.all and not args.per_user:
        ap.error("--username, --all or --per-user required")

    if args.per_user:
        sweep_per_user(role=args.role if args.role != "user" else "admin",
                       only=args.names or None)
        return

    ensure_workspace(args.workspace)

    targets = (all_subjects() if args.all
               else [(args.username, subject_for(args.username))])
    for username, subject in targets:
        ensure_member(args.workspace, subject, args.role, username)

    print(f"\nnext : the user reloads the dashboard -> Workspaces shows "
          f"'{args.workspace}'; then they provision their own MaaS provider "
          f"(USER-GUIDE.md §5.2) before creating sandboxes")


if __name__ == "__main__":
    main()
