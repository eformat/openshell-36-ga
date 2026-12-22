#!/usr/bin/env python3
"""Write the MaaS/GLM opencode config into a running sandbox.

opencode reads ~/.config/opencode/opencode.json (HOME=/sandbox in the sandbox,
a persistent volume) — one write after provisioning, durable for the sandbox's
life. Uses opencode's BUILT-IN openai provider pointed at the MaaS endpoint, so
no npm fetch (which the default-deny egress policy would refuse).

The apiKey is the {env:OPENAI_API_KEY} placeholder: opencode reads the
provider-injected env var, whose value is a resolve-reference the sandbox
egress proxy swaps for the real key. No key material here or on disk.

Usage:
  wire_opencode.py --sandbox opencode --workspace developer
"""
import argparse
import subprocess
import sys

CONFIG = """{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "openai": {
      "options": {
        "baseURL": "https://maas.apps.ocp.cloud.rhai-tmm.dev/v1",
        "apiKey": "{env:OPENAI_API_KEY}"
      },
      "models": {
        "publishers/prelude-maas/models/glm-53-flash": { "name": "GLM 5.3 Flash" }
      }
    }
  },
  "model": "openai/publishers/prelude-maas/models/glm-53-flash"
}
"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sandbox", required=True)
    ap.add_argument("--workspace", required=True,
                    help="workspace owning the sandbox (usually the user's)")
    ap.add_argument("--gateway", default="openshell")
    args = ap.parse_args()

    cmd = ["openshell", "sandbox", "exec", args.sandbox,
           "-g", args.gateway, "--workspace", args.workspace,
           "--", "sh", "-c",
           "mkdir -p ~/.config/opencode && cat > ~/.config/opencode/opencode.json"]
    r = subprocess.run(cmd, input=CONFIG, capture_output=True, text=True)
    if r.returncode != 0:
        print((r.stdout or "") + (r.stderr or ""), file=sys.stderr)
        sys.exit(f"config write into {args.sandbox!r} failed — is the sandbox Ready?")
    print(f"ok    opencode config written into {args.sandbox} "
          f"(MaaS / GLM 5.3 Flash, key from injected env)")
    print("next : openshell sandbox exec "
          f"{args.sandbox} -- opencode run 'hello'   # or: sandbox connect + opencode")


if __name__ == "__main__":
    main()
