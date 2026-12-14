# Common Platform Security Hardening Notes (December 2026)

This document summarizes the platform-wide security controls hardened in `data-platform-common` (`platform-core`, `platform-ui`, `charts/platform-app`, and `.github/workflows/reusable-helm-cd.yml`) following the December 2026 cross-repository vulnerability scan.

---

## 1. Shared Python Libraries

### `platform-ui`
- **Safe Inline JS Serialization (`platform_ui/chrome.py`)**: `build_header_observer_js` now serializes theme maps with `_safe_js_json()` (escaping `<`, `>`, `&`, U+2028, and U+2029) instead of raw `json.dumps()` inside `<script>` tags, preventing `</script>` breakout / DOM XSS.
- **Brand Logo URL & Token Normalization (`platform_ui/chrome.py`, `platform_ui/components.py`)**: `build_brand_hero_mark_html` routes logo URLs through `sanitize_logo_url()`, and `build_brand_preview_card_html` normalizes theme tokens through `normalize_tokens(..., DEFAULT_LIGHT_TOKENS)` so unsafe CSS values or relative path traversal tricks cannot be injected.

### `platform-core`
- **Global Entra Group Cache Epoch (`platform_core/auth.py`, `platform_core/browser_auth.py`)**: Exported `get_entra_groups_epoch()` and keyed `BrowserAuth.groups()` cache keys by `:e{epoch}:` so global group-cache flushes invalidate active overage sessions immediately.
- **Mock Token Isolation & Cache Bounds (`platform_core/table_api_client.py`)**: Restricted `TABLE_DATA_API_MOCK_TOKEN` fallback strictly to `is_mock_auth_enabled()` (`ENVIRONMENT=development` and `ENABLE_MOCK_AUTH=true`) and bounded `_PUBLISHED_APIS_CACHE` at `_MAX_CACHE_ENTRIES = 256` with expired-entry pruning and FIFO eviction.
- **CSV Formula Neutralization (`platform_core/admin.py`)**: Exported `sanitize_csv_cell()` to neutralize leading formula characters (`=`, `+`, `-`, `@`, `\t`, `\r`) with a leading `'`, preventing spreadsheet formula injection across service exports.
- **HSTS & Referrer Policy (`platform_core/middleware.py`)**: Enabled `Strict-Transport-Security` for all non-`development` environments (including `staging`) and defaulted `Referrer-Policy` to `strict-origin-when-cross-origin`.

---

## 2. Shared Helm Library Chart (`charts/platform-app`)

- **Scoped DNS Egress (`templates/_networkpolicy.tpl`)**: Restricted default DNS egress on UDP/TCP port 53 to `namespaceSelector: kubernetes.io/metadata.name: kube-system` + `podSelector: k8s-app: kube-dns`, and added `egressPeers` / `egressCidrs` extension hooks for consumer charts.
- **Ephemeral Volume Bounds (`templates/_deployment.tpl`)**: Bounded `/tmp` `emptyDir` mounts with `sizeLimit: 256Mi`.
- **Ingress Hardening (`templates/_ingress.tpl`, `values.schema.json`)**: Set `nginx.ingress.kubernetes.io/session-cookie-secure: "true"` when `tls.enabled` is true and disallowed raw `nginx.ingress.kubernetes.io/*-snippet` annotations in the JSON schema.

---

## 3. Reusable CI/CD Workflows

- **Environment-Gated Helm Deploy (`reusable-helm-cd.yml`)**: Split Helm deployment into a dedicated `deploy` job bound to `environment: ${{ inputs.environment }}` so image build/scan stages cannot access production kubeconfig secrets without approval gates, and passed optional `python-image` build args cleanly.

---

## 4. Verification & Operational Follow-Ups

- **Regression Tests**: Covered in [`tests/test_security_remediations.py`](../tests/test_security_remediations.py).
- **Operational Follow-Ups**:
  1. Pin external third-party GitHub Actions (`actions/checkout`, `azure/setup-helm`, `aquasecurity/trivy-action`, etc.) to immutable 40-character commit SHAs in connected CI.
  2. Enforce blocking live PyPI `pip-audit --strict` checks inside connected CI runners.
