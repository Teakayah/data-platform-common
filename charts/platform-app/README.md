# Service transport and policy migration

Apply the library and the four application charts together. Rebuild chart dependencies from matching sibling checkouts and rebuild the application images with the matching platform-core. Do not reuse an older vendored library or carry old release values forward unchanged.

## Before installing

Use the top level of Dictionary and Admin values. For Portal and Table API place these settings under `platform-app`. In the joint chart use `data-dictionary` and `data-portal.platform-app`. Render with your release name, namespace and approved image digests. Read the actual Service names from the output.

1. Provision separate edge certificates through the site's ingress configuration. Each internal Service also needs a Kubernetes TLS Secret named **<service>-tls**, with keys `tls.crt` (leaf and intermediates) and `tls.key`. Give each listener its own key. Include the short Service name, any fully qualified names used by clients, and **<fullname>-backend** as DNS SANs. For example, the joint Portal API uses `dd-portal-api-tls` and SANs `dd-portal-api` and `dd-portal-backend`. Both Portal listeners need the latter name because one Ingress routes to both. Workers receive no listener keys.
2. Supply the ConfigMap `platform-service-ca` (override with `serviceCAConfigMap`) containing `ca.crt`. Include trusted service issuers and required public roots in this PEM bundle. The chart mounts it as SSL_CERT_FILE. Keep signing keys outside the namespace. For Redis with a separate issuer configure `redis.tls.caSecret.name` and optionally `key`.
3. Provision an ingress trust Secret `platform-upstream-ca` in the release namespace with `ca.crt` for internal issuers, or override `ingress.upstreamCASecret`. Verify that your controller implements the nginx.ingress.kubernetes.io upstream TLS annotations and accepts the trust Secret. Inspect its active configuration and test the routed backend. Different controllers require their own equivalent policy. These charts implement server authentication. They do not provision client identities or mutual TLS.
4. Provision authenticated Redis TLS URLs with DNS names covered by the Redis certificate. Use separate Redis users or instances. Supplying different Secret names alone cannot enforce ACLs. Do not grant wildcard key access across apps. Permit each service's own state, streams, locks and any explicitly shared session and preference keys used by your version. Exercise login, logout, theme propagation, write-behind and snapshot recovery with those accounts. Check that one application's account is denied unrelated application state. Provision persistence and backup separately.

| Application | Default Secret | URL key | Password key |
|---|---|---|---|
| Dictionary | dd-secrets | REDIS_URL | REDIS_PASSWORD |
| Portal | data-portal-redis | url | password |
| Admin | admin-console-redis | url | password |
| Table API | table-data-api-redis | url | password |

Migrate Portal and Admin away from the old shared redis-auth Secret. Use a URL such as `rediss://portal@redis.internal:6379/0` with the password in the separate key. Never commit live credentials.

## Traffic rules

Use a NetworkPolicy-enforcing CNI. Match `ingress.controllerNamespace` and `networkPolicy.controllerPodLabels` to the actual controller. Check the DNS pod and namespace labels, particularly if using node-local DNS. External HTTPS is denied by default. Add only approved identity, warehouse, gateway and other required destinations. Configure the Admin environment registry with HTTPS URLs. Remove `egressPorts` and `egressCidrs` before upgrading.

Example for an external Redis endpoint and a warehouse reachable only from the sync worker, using documentation addresses that must be replaced.

```yaml
networkPolicy:
  redisCidrs: ["192.0.2.8/32"]
  httpsCidrs: []  # TCP 443 destinations shared by all roles
  componentPeers:
    sync-worker:
      - to:
          - ipBlock: {cidr: "192.0.2.21/32"}
        ports:
          - {protocol: TCP, port: 443}
```

For in-cluster Redis leave redisCidrs empty and specify redisPodLabels and optionally redisNamespace. Use the Redis destination port in redis.port. For direct API calls between releases in the same namespace, configure both policies and the caller URL. Match the labels in the rendered workloads. Omit release for peers in the same Helm release. See the Dictionary joint production example for Portal to Dictionary. For a separate Admin release reading Table API readiness, an example pair is

```yaml
# Admin values
networkPolicy:
  apiTargets:
    - {name: platform-app, release: table-data-api, components: [api], port: 8000}
---
# Table API values
platform-app:
  networkPolicy:
    apiClients:
      - {name: admin-console, release: admin-console, component: api}
```

Policies follow workload labels across replicas. Check for additional policies granting broader access. Allowing traffic to an IP range does not validate the remote service identity. Enforce the TLS and application authorization checks as well.

## Verification and cutover

From the Dictionary checkout with all five repositories side by side, Helm 3, Python and PyYAML installed, run

```powershell
python scripts/check_service_charts.py
python scripts/package_joint_chart.py
```

The first command checks production rendering, listener mounts, trust, probes, default policies and rejected overrides. The second packages Dictionary and Portal. Build the companion charts separately with `helm dependency build` in their chart directories.

Stage in a separate namespace with its own endpoints and test data. A rolling switch from HTTP to TLS on the same port can mix incompatible old and new pods. After rollout, use an operator account with permission to list pods and execute commands in the staging namespace. Substitute actual release names.

```powershell
python scripts/check_cluster_links.py --context staging --namespace platform-test --release joint --release table-data-api --release admin-console
```

This checks ready replicas, local TLS names, Redis PING and selected configured API readiness routes. It does not exercise the external gateway, Admin registry, browser flows or prohibited traffic. Before shifting traffic, verify those separately, including negative network tests from an unrelated test workload, certificate rejection at ingress, two personas with different permissions, worker restart and a scale-out cycle. Restart workloads after rotating certificate material. Keep the previous namespace and compatible state available for rollback until verification passes.

The local Compose and Kubernetes showcase profiles intentionally use development auth and plaintext transport. Keep them isolated with synthetic data. Run `python scripts/check_demo_links.py` after starting the full Compose profile to check demo communication only.
