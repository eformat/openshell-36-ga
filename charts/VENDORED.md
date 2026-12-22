# Vendored charts (extracted, source of truth for this deployment)

| Dir | Chart | Version | Pulled from |
|---|---|---|---|
| `charts/openshell/` | openshell (gateway) | 0.1.13 | `oci://quay.io/ai-openshell/charts/openshell:0.1.13` |
| `charts/console/` | console (dashboard + oauth2-proxy) | 0.1.5 | `oci://quay.io/ai-openshell/charts/console:0.1.5` |

Both from the Red Hat `ai-openshell` quay org, release tag `v0.1.13-rhaiv.3`
(the 3.6 GA release this repo deploys). The GA config example's
`ghcr.io/nvidia/openshell/helm-chart:0.1.3` is NVIDIA-org-only and was never
mirrored to the RH org — see README.md "Charts".

The installer requires OCI chart URLs for the real install
(`--*-chart-directory` is `--check`-only), so `make charts-push` publishes these
vendored charts to a registry the workstation can reach (default
`quay.io/mhepburn/charts/...`, private, created on first push) and
`config.json` points there. Re-vendor by replacing these directories and
bumping the versions in `openshell-install/config.json.template`.
