# OpenShell — User Guide (start here)

OpenShell lets you spin up **sandboxes** — disposable, isolated Linux machines for AI
agent workloads — from your terminal or your browser. This guide gets you from zero to
working in ~10 minutes. No cluster access, no Kubernetes knowledge needed.

You need:

- a Linux (x86_64) or Apple Silicon Mac laptop
- a browser
- your **Red Hat account** (the same one you use for the TMM OpenShift environment)
- one small file from your admin: **`gateway-ca.crt`** (attached/emailed to you — it is
  a public certificate, not a secret)

Throughout, `openshell` is both the product name and the name of *this* gateway — when
a command says `openshell`, type it exactly as shown.

---

## 1. Install the CLI

> **Why not the official installer?** The official `install.sh` script does not support
> version 0.1.13 on Linux yet (it looks for an RPM that no longer exists). Install the
> binary directly — same result, 30 seconds.

### Linux (x86_64)

```bash
curl -fsSL -o /tmp/openshell.tar.gz \
  https://github.com/NVIDIA/OpenShell/releases/download/v0.1.13/openshell-x86_64-unknown-linux-musl.tar.gz
tar -xzf /tmp/openshell.tar.gz -C /tmp
mkdir -p ~/.local/bin
install -m 755 /tmp/openshell ~/.local/bin/openshell
```

Make sure it's on your PATH permanently:

```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc
source ~/.bashrc
```

### macOS (Apple Silicon)

```bash
curl -fsSL -o /tmp/openshell.tar.gz \
  https://github.com/NVIDIA/OpenShell/releases/download/v0.1.13/openshell-aarch64-apple-darwin.tar.gz
tar -xzf /tmp/openshell.tar.gz -C /tmp
sudo install -m 755 /tmp/openshell /usr/local/bin/openshell
```

### Verify

```bash
openshell --version
```

Expected output:

```
openshell 0.1.13
```

---

## 2. Connect to the gateway and log in

### 2.1 Trust the gateway certificate (one time)

The gateway uses its own certificate authority. Save the `gateway-ca.crt` file your
admin gave you (e.g. it's in your `~/Downloads`), then:

```bash
mkdir -p ~/.config/openshell/gateways/openshell/mtls
cp ~/Downloads/gateway-ca.crt ~/.config/openshell/gateways/openshell/mtls/ca.crt
```

(Adjust the source path to wherever you saved the file.)

### 2.2 Register the gateway (one time)

Copy-paste this whole block:

```bash
openshell gateway add --name openshell \
  --oidc-issuer "https://keycloak-keycloak.apps.ocp.cloud.rhai-tmm.dev/auth/realms/openshell" \
  --oidc-client-id openshell-cli-openshell \
  --oidc-audience openshell-api-openshell \
  "https://gateway-openshell.apps.ocp.cloud.rhai-tmm.dev:443"
```

### 2.3 Log in (browser opens automatically)

Right after the command above, **your browser opens a login page**.

1. If you're not already signed in, log in with your **Red Hat account**.
2. Approve/continue if asked.
3. That's it — the terminal confirms it.

Expected output:

```
✓ Gateway 'openshell' added and set as active
✓ Authenticated successfully
```

> **Browser didn't open?** Copy the `https://...` URL the CLI printed into your browser
> manually. Login lands back in the terminal automatically.

### 2.4 Check it worked

```bash
openshell status --gateway openshell
```

Expected output:

```
Status: Connected
Authentication: Authenticated (OIDC)
```

> If you see `Authentication: Authenticated (OIDC; authorization denied)` — that's
> **not broken**. It means you're logged in as a standard user and probed an
> admin-only API. Sandboxes still work fine. See [Roles](#4-roles-user-vs-admin).

### 2.5 Smoke test: create your first sandbox

```bash
openshell sandbox create --name hello --no-keep -- sh -c 'echo it works && uname -a'
```

Expected output (numbers will differ):

```
Created sandbox: hello
  [0.0s] Requesting compute...
  [7.0s] Sandbox allocated
  ...
it works
Linux ... x86_64 GNU/Linux
✓ Sandbox hello already deleted
```

`--no-keep` means "throw it away when the command finishes" — nothing left behind.
For a sandbox you can keep working in, drop that flag (and see
`openshell sandbox --help` for everything else).

---

## 3. Log in to the dashboard

Open:

**https://dashboard-openshell.apps.ocp.cloud.rhai-tmm.dev**

1. You'll be redirected to a login page — sign in with your **Red Hat account**
   (same as the CLI; if you just did the CLI login, it's one click).
2. You land on the **Workspaces** page. Top-right shows
   `Gateway status: Healthy` and your username. Done.

Useful pages: **Workspaces** (isolation boundaries), **Sandboxes** (your running
sandboxes), **Resources/Provider profiles** (admin-configured, visible to all).

> **New users just work.** First login imports the user with `openshell-user` (via the
> realm's default-roles composite), and the dashboard accepts unverified emails
> (`--insecure-oidc-allow-unverified-email` — the IdP is the cluster's own OAuth, which
> asserts no verification). If you ever see a 403 on the dashboard after logging in,
> it's a *roles* problem, not email — check `oc -n openshell logs
> deploy/openshell-dashboard -c oauth2-proxy | tail`.

---

## 4. Roles: user vs admin

**Not everyone is an admin by default.** It works like this:

| Role | Who gets it | What it means |
|---|---|---|
| `openshell-user` | **Everyone, automatically** on first login | Dashboard access, create/use own sandboxes |
| `openshell-admin` | Granted per-person by the admin | Everything above + dashboard admin pages (Provider profiles, Global policy, Settings) and admin APIs |

Admins are added by the deployment admin (not by users):

```bash
make grant-admin U=<their-login-email>
```

The new role appears the next time that person **logs in again** (tokens are minted at
login — an existing session keeps the old roles until re-login).

---

## 5. Worked example: a persistent sandbox running opencode on MaaS (GLM)

This is the full, tested recipe for a **long-lived sandbox** with the **opencode** AI
coding agent inside, talking to the on-cluster **MaaS** endpoint (model
`publishers/prelude-maas/models/glm-53-flash`) — no secrets in files, no cluster access.

The easy path: use a **team agent image** (§5.3) — the agent is preinstalled — then
wire its config (§5.4). Sandboxes from the bare default image need the manual install
in §5.5 instead.

Two things make this example worth copying:

- **Sandboxes are egress-denied by default.** Every outbound connection is checked
  per-*binary* + per-*endpoint*; anything not explicitly allowed is refused (and
  logged). That's a feature — you grant exactly what a tool needs.
- **Provider credentials are injected as resolve-references.** You attach the provider;
  the sandbox sees an environment variable — but its value is a *reference*
  (`openshell:resolve:env:…`), not the key. The sandbox egress proxy swaps in the real
  key when a request leaves. **The raw key never enters the sandbox at all** — nothing
  to leak from dotfiles, `env`, or crash dumps.

### 5.1 Admin, once: import the provider profile

```bash
# provider profile = allowlist of endpoint + binaries (no secrets in it)
openshell profile lint   --file openshell-install/provider-profiles/openai.yaml -g openshell
openshell profile import --file openshell-install/provider-profiles/openai.yaml --global
```

**There is no shared MaaS key.** Every user provisions their own provider with their
own API key (next step) — nothing to share, nothing to leak.

### 5.2 You, once: provision your MaaS provider (your key)

Get an API key from the MaaS portal, then — with the key in **your shell's
environment** (never a shell argument):

```bash
export OPENAI_API_KEY="<your own MaaS key>"
openshell provider create -g openshell \
  --name maas --type openai --workspace <your-workspace> \
  --credential "OPENAI_API_KEY" \
  --config "OPENAI_BASE_URL=https://maas.apps.ocp.cloud.rhai-tmm.dev/v1"
unset OPENAI_API_KEY
```

`<your-workspace>` is your personal workspace (see `openshell workspace list` —
per-user workspaces are named after the user). The key is stored gateway-side only:
the CLI never displays it, and sandboxes receive only a resolve-reference that the
egress proxy swaps at request time. Rotate anytime with `provider update` (same
flags).

### 5.3 Create the persistent sandbox — pick a team agent image

The team publishes ready-to-use agent images on quay — the agent is already
installed inside, at the paths the `maas` egress policy allowlists:

| Image (prefix `quay.io/aipcc/base-images/agentic/`) | Agent inside |
|---|---|
| `opencode` | opencode |
| `codex` | OpenAI Codex CLI |
| `goose` | Goose |
| `openclaw` | OpenClaw |
| `pi` | pi |

**Dashboard**: *Create sandbox* → paste the full image reference
(`quay.io/aipcc/base-images/agentic/opencode`) into **Image**, tick
**Providers: maas**, *Create*.

> First sandbox on a freshly-added agent image can take a few minutes (the node
> pulls it once). The platform pre-pulls the team images on every worker
> (`make prepull-images`), so this is normally instant.

**CLI**:

```bash
openshell sandbox create --name opencode \
  --from quay.io/aipcc/base-images/agentic/opencode \
  --detach --restart-policy always --provider maas
sleep 10 && openshell sandbox get opencode -g openshell | grep Phase     # → Ready
```

> **Why `--detach --restart-policy always`?** A command passed to `create` becomes the
> sandbox's *main process* — when it exits, the sandbox idles at `Completed`. With
> `--detach` + `--restart-policy always`, the sandbox stays `Ready` and comes back even
> if its main process exits. This is the pattern for any long-lived sandbox.

Verify the credential arrived (presence only — never print it):

```bash
openshell sandbox exec opencode -- sh -c 'test -n "$OPENAI_API_KEY" && echo "key: present"'
```

### 5.4 Wire your agent to MaaS (one command)

Agents keep their model config in files inside the sandbox. For **opencode**, one
command writes it (durable — the sandbox home volume persists across stop/start):

```bash
echo '{"$schema":"https://opencode.ai/config.json","provider":{"openai":{"options":{"baseURL":"https://maas.apps.ocp.cloud.rhai-tmm.dev/v1","apiKey":"{env:OPENAI_API_KEY}"},"models":{"publishers/prelude-maas/models/glm-53-flash":{"name":"GLM 5.3 Flash"}}}},"model":"openai/publishers/prelude-maas/models/glm-53-flash"}' | openshell sandbox exec <SANDBOX> -g openshell --workspace <WORKSPACE> -- sh -c 'mkdir -p ~/.config/opencode && cat > ~/.config/opencode/opencode.json'
```

(= `make wire-opencode SB=<sandbox> WS=<workspace>`.)

The `apiKey` is the `{env:OPENAI_API_KEY}` **placeholder** — it resolves from the
provider-injected env at request time; no key material is stored in the file. The
config uses opencode's **built-in** `openai` provider, so nothing is fetched at
runtime (the egress policy only allows the MaaS endpoint for the agent binary).

Other team images (codex, goose, openclaw, pi) point at the same MaaS endpoint and
model, but each agent has its own config format — consult that agent's own docs.

### 5.5 Alternative: a bare default-image sandbox — installing opencode by hand

Only needed for sandboxes created **without** a team agent image (the gateway default
image is a minimal RHEL9 runtime — no opencode, no tar, no python).
The sandbox image is intentionally minimal (no `tar`, no `python`), and its egress is
denied by default — so we open three short-lived *download lanes* for `curl`, use a
1 MB static busybox as the extractor, and pull the **glibc** build of opencode (the
musl build needs a loader RHEL9 doesn't ship):

```bash
# download lanes (hot-reload, per-binary + per-endpoint)
for ep in github.com objects.githubusercontent.com release-assets.githubusercontent.com busybox.net; do
  openshell policy update opencode --rule-name "dl-$ep" \
    --binary /usr/bin/curl --add-endpoint "$ep:443:read-only:rest:enforce" --wait
done

# install
openshell sandbox exec opencode -- sh -c '
set -e
curl -fsSL -m 60  -o /sandbox/bin/busybox https://busybox.net/downloads/binaries/1.35.0-x86_64-linux-musl/busybox
chmod +x /sandbox/bin/busybox
curl -fsSL -m 240 -o /sandbox/oc.tar.gz https://github.com/sst/opencode/releases/download/v2.6.6/opencode-linux-x64.tar.gz
mkdir -p /sandbox/oc && /sandbox/bin/busybox tar -xzf /sandbox/oc.tar.gz -C /sandbox/oc
mv /sandbox/oc/opencode /sandbox/bin/opencode
rm -rf /sandbox/oc /sandbox/oc.tar.gz
/sandbox/bin/opencode --version'        # → opencode v2.6.6
```

Now give the **opencode binary itself** its egress: the MaaS endpoint (read-write) plus
npm and the model catalog (read-only, for its SDK bootstrap):

```bash
openshell policy update opencode --rule-name maas-egress \
  --binary /sandbox/bin/opencode \
  --add-endpoint maas.apps.ocp.cloud.rhai-tmm.dev:443:read-write:rest:enforce --wait
openshell policy update opencode --rule-name npm-registry \
  --binary /sandbox/bin/opencode \
  --add-endpoint registry.npmjs.org:443:read-only:rest:enforce --wait
openshell policy update opencode --rule-name models-catalog \
  --binary /sandbox/bin/opencode \
  --add-endpoint models.dev:443:read-only:rest:enforce --wait
```

Configure it — `apiKey` points at the injected env var (the resolve-reference from the
intro; the proxy resolves it per request, so no key material lands in the file):

```bash
openshell sandbox exec opencode -- sh -c 'mkdir -p ~/.config/opencode && cat > ~/.config/opencode/opencode.json' <<'JSON'
{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "maas": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "MaaS (GLM)",
      "options": {
        "baseURL": "https://maas.apps.ocp.cloud.rhai-tmm.dev/v1",
        "apiKey": "{env:OPENAI_API_KEY}"
      },
      "models": {
        "publishers/prelude-maas/models/glm-53-flash": { "name": "GLM 5.3 Flash" }
      }
    }
  },
  "model": "maas/publishers/prelude-maas/models/glm-53-flash"
}
JSON
```

### 5.6 Use it

One-shot from your laptop:

```bash
openshell sandbox exec opencode -- \
  /sandbox/bin/opencode run "Reply with exactly one word: pong"   # → pong
```

Interactive session (your shell lives inside the sandbox; `exit` detaches):

```bash
openshell sandbox connect opencode
opencode -c          # TUI; -c continues the last session
```

> `sandbox exec` is for **one-shot commands** (no TTY — a TUI won't render). For
> anything interactive — the opencode TUI, a shell, `top` — use `sandbox connect`.

Your files live in `/sandbox` and **survive** `sandbox stop` / `start` /
`suspend` / `resume` — only `sandbox delete` removes them.

### 5.7 When the policy denies you

Every denial is logged with the binary and endpoint — read it before guessing:

```bash
openshell logs opencode --source sandbox --since 10m | grep DENIED
```

```
DENIED /usr/bin/curl -> maas.apps...:443 [reason:binary not allowed in policy '_provider_maas']
```

Fix = a `policy update` rule for that binary + endpoint (as in 5.3). Policy changes
hot-reload; no restart needed.

---

## 6. Workspaces & onboarding teammates

A **workspace** is the hard isolation boundary for sandboxes, providers, and members.
This deployment runs **one workspace per OpenShift user** — each user is **admin of
their own workspace** (own sandboxes, own provider instances), nobody sees anyone
else's.

**Membership is explicit — nobody gets a workspace automatically** (that's the point
of the boundary). The sweep does it for everyone:

```bash
make workspaces-per-user                    # everyone (idempotent — safe to re-run)
make workspaces-per-user developer          # just one user
make workspaces-per-user a@x.com b@x.com    # several
```

For each OpenShift user it: **pre-provisions the Keycloak account if it doesn't exist
yet** (enabled, verified email, and the `tmm-openshift` federated-identity link bound
to the OpenShift user uid — so their first login matches the pre-provisioned account),
creates workspace `<username>` (sanitized), and adds them as admin (the OIDC subject
is looked up from Keycloak — you never handle UUIDs). **Providers are not provisioned
by the sweep** — each user provisions their own with their own key (§5.2).

**No first-login prerequisite**: the whole cluster user list is onboarded in one pass.
The sweep is idempotent and retries transient connection resets — re-run it anytime
(e.g. after new users are added to the cluster); only new entries are touched.

Prefer a shared workspace instead? Both work side by side:

```bash
make onboard-user U=<name>           # add one user to shared `users`
make reconcile-members               # all realm users -> shared `users`
```

### MaaS key ownership

There is **no shared key**: each user's `maas` provider holds **their own** API key,
stored gateway-side only — never readable via the CLI (`provider get` shows key names,
not values) and never present inside sandboxes (the injected env var is a
resolve-reference the egress proxy swaps at request time).

Rotation or replacement uses the same env-lookup pattern:

```bash
export OPENAI_API_KEY="<my new key>"
openshell provider update maas -g openshell --workspace <my-workspace> \
  --credential "OPENAI_API_KEY"
```

Existing sandboxes pick up the new credential via the gateway's provider refresh —
no restart needed.

---

## 7. Troubleshooting

| Symptom | Fix |
|---|---|
| `command not found: openshell` | PATH not set — run `export PATH="$HOME/.local/bin:$PATH"` (and add it to `~/.bashrc`) |
| Browser didn't open during login | Copy the printed URL into your browser manually |
| `status` says `authorization denied` | You're a standard user, not an admin — expected, ask your admin if you need admin |
| Dashboard 403 after login | Roles issue, not email — unverified emails are accepted (`--insecure-oidc-allow-unverified-email`). Check the user's realm roles: `make configure-realm` re-asserts `openshell-user` for everyone |
| Role was granted but dashboard still shows old role | Log out and back in (or `openshell gateway login openshell`) — roles apply at next login |
| TLS/certificate errors on `status` | Re-check step 2.1 — the `ca.crt` must sit at `~/.config/openshell/gateways/openshell/mtls/ca.crt` |
| CLI feels "stuck" on a gateway | `openshell gateway list` to see registered gateways; `openshell gateway login openshell` to re-authenticate |
| Sandbox blocks all outbound traffic (`403 from proxy after CONNECT`) | That's the default-deny egress policy — read `openshell logs <sandbox> --source sandbox` and add a `policy update` rule for the binary + endpoint (§5.5) |
| `binary 'X' not allowed in policy` | Policy rules are per-binary; use the path the deny log reports (the kernel-resolved binary, not a symlink) |
| Sandbox `<name>` no longer exists (dashboard) | Your first sandbox landed on a worker that was still pulling the agent image and blew the 5-minute fail-closed bootstrap window — the gateway rolled it back. The platform pre-pulls agent images on every worker (`make prepull-images`), so this shouldn't happen; if it does, **just create the sandbox again** (the image is now cached on the node that attempted it) |
| Downloaded binary says `No such file or directory` | You grabbed a **musl** build — RHEL9 has no musl loader. Use the glibc build (`opencode-linux-x64.tar.gz`, §5.3) |
| `sandbox upload` errors with `does not support openshell-upload-v1` | This gateway's sandbox supervisor predates file upload — download files inside the sandbox via a policy lane (§5.3) |
