# Tenant Operator

![CI](https://github.com/shrivastavaj808/tenant-operator/actions/workflows/ci.yml/badge.svg?branch=main)

A Kubernetes operator, written in Python with [kopf](https://kopf.readthedocs.io/), that onboards
customers onto a multi-tenant platform. One small `Tenant` object becomes a fully isolated, monitored,
self-repairing environment, delivered through GitOps.

Personal portfolio project (2026), built step by step to learn platform engineering end to end.

## Why it exists

On a multi-tenant SaaS platform, onboarding one customer means creating more than ten Kubernetes
objects by hand: a namespace, access rules, network isolation, resource limits, the app, TLS, scaling.
Done by hand, that is slow and error-prone, and the objects drift over time as people change things.

This operator turns onboarding into one declarative step and keeps every tenant in its intended state.

## At a glance

- **One object in, a full environment out.** A `Tenant` states the plan and replica count. The operator
  builds the namespace (Pod Security `restricted`), a Role for the tenant's developers, default-deny
  NetworkPolicies, a ResourceQuota and PriorityClass per plan, the app with probes and an init container,
  a Service, a TLS Ingress, and an autoscaler on the `large` plan.
- **Self-repairing.** Objects changed or deleted by hand are put back. Everything is server-side applied
  with ownerReferences, so Kubernetes cleans up when a tenant is removed. A finalizer deletes the tenant's
  namespace in order, and status reports a `Ready` condition.
- **Delivered through GitOps.** Argo CD syncs both the operator's Helm chart and the Tenant objects from Git.
  CI lints, tests, smoke-tests the image, scans it with Trivy, and builds multi-arch images.
- **Locked down.** The operator runs with a least-privilege ClusterRole (no access to Secrets) in a hardened
  container, and an admission policy refuses deleting protected tenants.
- **Observable and tested under failure.** Prometheus metrics and three alerts, each verified by a real
  drill (cordoned node, operator scaled to zero, RBAC permission removed), with a [runbook](docs/runbook.md)
  for every alert.

```yaml
apiVersion: platform.example.com/v1alpha1
kind: Tenant
metadata:
  name: acme
spec:
  displayName: Acme Corp
  plan: small      # small | large
  replicas: 2
```

## What the operator builds for every tenant

| Piece | Kubernetes objects | Why |
|---|---|---|
| Own space | Namespace (Pod Security `restricted`) | Isolation between customers |
| Access | Role + RoleBinding | Tenant developers get least-privilege access to their namespace only |
| Walls | 4 NetworkPolicies (default deny + narrow allows) | Tenants can't reach each other; only Traefik and Prometheus get in |
| Fair share | ResourceQuota + PriorityClass per plan | One tenant can't starve the others |
| The app | ConfigMap, Deployment (init container, probes), Service, Ingress with TLS | The product itself |
| Scaling | HorizontalPodAutoscaler (`large` plan) | Scales on CPU; the operator hands replicas over to the HPA |

If anything is changed or deleted by hand, the operator puts it back (event handlers plus a 30-second
reconcile timer). Status is reported as a `Ready` condition, and Events are posted only when it changes.

## Architecture

```mermaid
flowchart LR
  dev[Developer] -->|git push| repo[(GitHub repo)]
  repo -->|CI: lint, test, Trivy scan, multi-arch build| ghcr[(GHCR images)]
  repo -->|watched by| argo[Argo CD]
  argo -->|syncs Helm chart| op[Tenant operator]
  argo -->|syncs Tenant YAMLs| t[Tenant objects]
  op -->|watches| t
  op -->|creates and repairs| res[Per tenant: Namespace, RBAC, NetworkPolicies, Quota, Deployment, Service, Ingress, HPA]
  ghcr -.->|image pulled| op
  user[Customer] -->|HTTPS only| traefik[Traefik] --> res
  prom[Prometheus] -->|scrapes metrics| op
  prom -->|scrapes metrics| res
```

Two control loops, each owning one layer: **Argo CD** keeps the cluster matching Git (Git to Tenant),
the **operator** keeps every tenant matching its spec (Tenant to workloads).

## Features

**Operator**
- Server-side apply with a dedicated field manager; ownerReferences so Kubernetes garbage-collects tenant objects
- `Ready` condition with `observedGeneration`, Events only on state changes
- Finalizer that deletes the tenant namespace in order and waits for it to be gone
- CRD validation with CEL rules (for example: the `small` plan allows at most 2 replicas)

**Security**
- Operator runs with a least-privilege ClusterRole: no access to Secrets
- Hardened containers: non-root, read-only root filesystem, all capabilities dropped, seccomp `RuntimeDefault`
- ValidatingAdmissionPolicy refuses deleting a Tenant marked `platform.example.com/protected=true`
- Secrets stored in Git only as Sealed Secrets; HTTP is redirected to HTTPS for every tenant
- Images scanned with Trivy in CI; the build fails on fixable HIGH or CRITICAL vulnerabilities

**Delivery**
- GitHub Actions: ruff lint and format, pytest, Helm lint, image smoke test, Trivy, multi-arch build (amd64 + arm64), push to GHCR with SHA tags
- Helm chart for the operator (CRD in `crds/`, protected from Argo CD prune and delete)
- Argo CD with auto-sync and self-heal; tenants are never pruned automatically
- Zero-downtime tenant rollouts (`maxUnavailable: 0`, `maxSurge: 1`)

**Observability**
- Operator metrics: reconcile count by result, reconcile duration, readiness per tenant
- Prometheus alerts: `TenantNotReady`, `TenantOperatorDown`, `TenantReconcileErrors`
- [Runbook](docs/runbook.md) with a section per alert, each tested by breaking the system on purpose

## Design decisions

| Decision | Why |
|---|---|
| Python + kopf instead of Go + controller-runtime | Fastest way for me to learn the operator pattern; the concepts (watch, reconcile, finalizers, status) map one to one |
| Cluster-scoped `Tenant` | A tenant owns a namespace, so it can't live inside one |
| Server-side apply for everything | Declarative, idempotent, and clear field ownership (the HPA owns `replicas` on the `large` plan) |
| Finalizer **and** admission policy for protection | The policy refuses the delete up front; the finalizer is a second layer if the policy is ever removed |
| `prune: false` for tenants in Argo CD | Removing a file from Git must never delete a customer |
| One operator replica with `Recreate` strategy | Two copies without leader election would fight; a few seconds without the operator is harmless |
| Platform-wide HTTPS redirect in Traefik | One rule for every host, instead of per-tenant config |

## Repository layout

```
tenant_operator/      operator code (resources.py builds objects, main.py has the handlers)
tests/                pytest unit tests for the builders and status logic
app/                  the tenant web app (Flask, /healthz, /metrics)
charts/               Helm chart for the operator, including the CRD
manifests/argocd/     Argo CD Applications (operator and tenants)
manifests/examples/   the Tenant objects, managed by Argo CD
manifests/platform/   platform tools: Argo CD, Prometheus, Traefik, cert-manager, PriorityClasses
manifests/secrets/    Sealed Secrets per tenant
docs/runbook.md       what to do when an alert fires
```

## Running it

Developed on a single-node [kind](https://kind.sigs.k8s.io/) cluster (Apple Silicon, 4 CPU / 4 GB).

```bash
pip install -r requirements-dev.txt
ruff format --check . && ruff check . && python -m pytest -q   # the same checks CI runs
```

Platform tools are installed once with Helm, using the values in `manifests/platform/` (Traefik,
cert-manager, Sealed Secrets, Prometheus, Argo CD). Then everything else comes from Git:

```bash
kubectl apply -f manifests/platform/priorityclasses.yaml -f manifests/operator/namespace.yaml
kubectl apply -f manifests/argocd/
```

Note: the Sealed Secrets in this repo can only be decrypted by the controller key of the original cluster.

## Lessons learned

Things that broke along the way, and what they taught me:

- **Tests green, container crashing**: the operator couldn't import its own code inside the image (missing `PYTHONPATH`). Added a smoke test that runs inside the image.
- **Image built in CI didn't run on Apple Silicon**: amd64-only image on an arm64 node. CI now builds multi-arch images.
- **"Synced successfully" but wrong**: the API server silently dropped a misspelled field (`repicas`); the Argo CD diff caught it.
- **A rollback isn't "undo"**: `helm rollback` restored a broken revision; you have to pick the revision from `helm history`.
- **Monitoring blocked by my own security**: default-deny NetworkPolicies dropped Prometheus scrapes; fixed with a narrow allow, not by removing the deny.
- **The watcher can't report its own death**: when the operator is down, its readiness metric disappears, so a separate `absent()` alert watches the operator itself.

## Roadmap

- [x] Phase 0: Project setup
- [x] Phase 1: Tenant web app and secure container image
- [x] Phase 2: One tenant set up by hand
- [x] Phase 3: `Tenant` CRD with validation
- [x] Phase 4: Operator handlers and drift correction
- [x] Phase 5: Status conditions, events, finalizers
- [x] Phase 6: Tests and CI pipeline
- [x] Phase 7: Helm chart, least-privilege RBAC, Argo CD, hardening
- [x] Phase 8: Metrics, alerts, runbook
- [x] Phase 9: Documentation

Possible next steps: leader election for more than one operator replica, a Go port with controller-runtime,
a pre-commit hook, and strict manifest validation in CI.