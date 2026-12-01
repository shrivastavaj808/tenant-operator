# Tenant platform runbook

What to do when an alert fires or something looks wrong. Every procedure here was
tested by breaking the system on purpose (see "Drill" under each alert).

## Access

| What | Command | Then open |
|---|---|---|
| Argo CD | `kubectl port-forward svc/argocd-server -n argocd 8443:443` | https://localhost:8443 |
| Prometheus | `kubectl port-forward svc/prometheus-server -n monitoring 9090:80` | http://localhost:9090/alerts |
| A tenant site | `kubectl port-forward svc/traefik -n traefik 9443:443` | `curl -sSk --resolve acme.tenants.local:9443:127.0.0.1 https://acme.tenants.local:9443/` |

## First five minutes (any alert)

```bash
kubectl get tenants                                    # which tenants are not Ready?
kubectl get pods -n tenant-operator-system             # is the operator running?
kubectl get applications -n argocd                     # does the cluster match Git?
kubectl top node                                       # is the node overloaded?
kubectl get events -A --sort-by=.lastTimestamp | tail -20
```

Remember: alerts clear a few minutes after the fix (1-minute scrapes, 5-minute rate windows).
Check the system itself, not only the alert.

---

## TenantNotReady

**Meaning:** a tenant's app has fewer ready Pods than it should, for 2+ minutes.
**Impact:** that tenant's site may be down or degraded. Other tenants are not affected.

**Check, in order:**
```bash
kubectl get tenant <name> -o jsonpath='{.status.conditions[0].reason}: {.status.conditions[0].message}{"\n"}'
kubectl get pods -n tenant-<name>
kubectl describe pod -n tenant-<name> -l app=tenant-app | tail -10
```

| Reason / what you see | Likely cause | Fix |
|---|---|---|
| `ReplicasNotReady`, Pod `Pending`, "node(s) were unschedulable" | Node cordoned or drained | `kubectl uncordon <node>`, or add capacity |
| `ReplicasNotReady`, Pod `Pending`, "Insufficient cpu/memory" | Node full | Free capacity or add a node; check quotas |
| `ReplicasNotReady`, `ImagePullBackOff` | Image missing or wrong tag | Check the image exists; fix the tag in the operator |
| `ReplicasNotReady`, `CrashLoopBackOff` | App crashing | `kubectl logs -n tenant-<name> <pod> --previous` |
| `ApplyFailed` | The operator cannot apply objects | See [TenantReconcileErrors](#tenantreconcileerrors) |

The operator cannot fix capacity or node problems. Those are what this alert is for.

**Drill (tested 2026-12-01):** `kubectl cordon` the node and delete the globex Pod. The new Pod
stayed Pending, globex went Ready=False, the alert fired after about 3 minutes, `uncordon` fixed it.

---

## TenantOperatorDown

**Meaning:** Prometheus cannot scrape the operator for 2+ minutes (it's not running, or it's unreachable).
**Impact:** tenant sites **keep running** (the operator is not in the traffic path). But nothing is
repaired or updated: new tenants are not created, spec changes are not applied, and drift (for example a
deleted NetworkPolicy) is not fixed. **TenantNotReady cannot fire** while the operator is down,
because the operator is what reports readiness.

**Check, in order:**
```bash
kubectl get pods -n tenant-operator-system
kubectl describe pod -n tenant-operator-system -l app.kubernetes.io/name=tenant-operator | tail -15
kubectl logs -n tenant-operator-system deploy/tenant-operator --previous --tail=30
kubectl get application tenant-operator -n argocd -o jsonpath='{.spec.syncPolicy}{"\n"}'
kubectl get events -n tenant-operator-system --sort-by=.lastTimestamp | tail -10
```

| What you see | Likely cause | Fix |
|---|---|---|
| No Pods, Deployment at 0 replicas, Argo CD OutOfSync | Scaled down while auto-sync was off | `kubectl apply -f manifests/argocd/tenant-operator.yaml` |
| No Pods, ReplicaSet event "serviceaccount ... not found" | Chart missing an object | Fix the chart in Git; `rollout restart` after it exists (ReplicaSet backs off) |
| `CrashLoopBackOff`, `ModuleNotFoundError` | Image built wrong (import path, missing dependency) | Fix Dockerfile or requirements; the CI smoke test should catch it |
| `CrashLoopBackOff`, "No usable temporary directory" | Read-only root filesystem without a writable `/tmp` | Keep the `emptyDir` at `/tmp` in the chart |
| `ErrImagePull` / "no match for platform" | Image tag missing or wrong CPU architecture | Check the tag exists on GHCR with amd64 + arm64 |
| Running, but restarts, liveness probe timeouts | Node overloaded | See [Node overloaded](#node-overloaded) |

**After recovery:** the operator's `on.resume` reconciles every tenant, so drift is repaired automatically.

**Drill (tested 2026-12-01):** auto-sync paused, operator scaled to 0, a globex NetworkPolicy deleted.
The alert fired, sites kept working, the policy stayed missing. Re-applying the Application restored the
operator, and the policy came back.

---

## TenantReconcileErrors

**Meaning:** the operator is running, but its API calls to apply tenant objects are failing.
**Impact:** existing tenants keep serving traffic, but **no changes reach the cluster**. All tenants
usually go Ready=False with reason `ApplyFailed`.

**Check, in order:**
```bash
kubectl logs -n tenant-operator-system deploy/tenant-operator --tail=30 | grep -i failed
kubectl get events -n default --field-selector reason=ApplyFailed
kubectl get application tenant-operator -n argocd
```

| Log message | Likely cause | Fix |
|---|---|---|
| `Forbidden` | RBAC permission missing | Find the verb and resource; check with `kubectl auth can-i <verb> <resource> -n tenant-<name> --as=system:serviceaccount:tenant-operator-system:tenant-operator`; restore the ClusterRole from Git (Argo CD self-heal does it when auto-sync is on) |
| `Invalid` / `unprocessable` | Operator builds an object the API rejects | Fix the builder in `resources.py`, add a test, release |
| Admission policy denied | A policy blocks the change | Read the message; decide whether the policy or the change is wrong |

**Drill (tested 2026-12-01):** auto-sync paused, `patch` removed from the Ingress rule. Every apply got
`Forbidden`, all tenants went `ApplyFailed`, and both this alert and TenantNotReady fired. Re-applying the
Application restored the ClusterRole, and all tenants recovered within 30 seconds.

---

## Node overloaded

**Signs:** probes fail in **many namespaces at the same time**; healthy Pods restart (exit code 143);
`kubectl port-forward` drops; `kubectl top` shows CPU near 100%.

```bash
kubectl top node
kubectl top pods -A --sort-by=cpu | head
kubectl get events -A --sort-by=.lastTimestamp | grep -i unhealthy | tail
```

**Fix:** add capacity (on the laptop: `colima stop`, then `colima start --cpu 4 --memory 4`).
Don't chase individual Pods: the cause is the node.
After a restart, `kubectl top` says "Metrics API not available" for about a minute (metrics-server warming up).

---

## Argo CD app OutOfSync and not fixing itself

```bash
kubectl get application <app> -n argocd -o jsonpath='{.status.operationState.message}{"\n"}'
```

| What you see | Likely cause | Fix |
|---|---|---|
| "successfully synced" but still OutOfSync | A field the API drops (typo, like `repicas`) | Fix the spelling in Git |
| `unrecognized type` / `Invalid value` | Wrong YAML structure (for example annotations indented under labels) | Check `helm template` output; fix in Git |
| "is invalid: spec: ... at most 2 replicas" | CRD validation rejected the change | Change Git to a valid value |
| Revision older than `git rev-parse HEAD` | Change not pushed, or not refreshed yet | `git push`; click Refresh |
| Empty `syncPolicy` | Auto-sync paused (maintenance mode) | `kubectl apply -f manifests/argocd/<app>.yaml` |

---

## Procedures

### Maintenance mode (pause Argo CD for one app)
```bash
kubectl patch application <app> -n argocd --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
# ... do the work ...
kubectl apply -f manifests/argocd/<app>.yaml      # always restore from Git
```

### Release a new operator version
1. Merge code to `main`; wait for CI to go green (it builds and pushes the image tagged with the commit SHA).
2. Set `image.tag` in `charts/tenant-operator/values.yaml` to that SHA; commit and push.
3. Argo CD rolls it out. Tenant Pods restart only if the Pod template changed (`maxUnavailable: 0`, no downtime).

### Off-board a tenant
1. Remove the `platform.example.com/protected` annotation from `manifests/examples/<name>.yaml`; commit, push, sync.
2. Delete the file; commit, push (Argo CD will not prune it: `prune: false`).
3. `kubectl delete tenant <name>`; the operator deletes the namespace and releases its finalizer.

### Tenant stuck Terminating
1. Is it protected? `kubectl get tenant <name> -o jsonpath='{.metadata.annotations}'`
2. Is the operator running? (see [TenantOperatorDown](#tenantoperatordown))
3. Operator logs: what is it waiting for?
4. Last resort only: remove the finalizer by hand. This skips cleanup, so you must clean up the namespace yourself.

## Quick reference: what an error means

| You see | Meaning | Look at |
|---|---|---|
| Connection refused | Nothing listening on that port | Port-forward running? App up? Right port? |
| Timeout | Packets dropped | NetworkPolicy, firewall, overloaded node |
| 404 | Router reached, no matching route | Host header, Ingress rules |
| 502 / 504 | Router reached nothing behind it | Service endpoints, NetworkPolicy from Traefik |
| `bind: address already in use` | Port taken on your Mac | `lsof -nP -iTCP:<port> -sTCP:LISTEN` |
| `Forbidden` | RBAC | `kubectl auth can-i ... --as=...` |