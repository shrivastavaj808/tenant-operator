"""The Tenant operator: watches Tenant objects and builds each tenant."""

import logging
from datetime import datetime, timezone

import kopf
from kubernetes import config, dynamic
from kubernetes.client import api_client
from kubernetes.dynamic.exceptions import DynamicApiError, NotFoundError
from prometheus_client import Counter, Gauge, Histogram, start_http_server

from tenant_operator.resources import GROUP, MANAGED_BY, VERSION, build_all, namespace_name

FIELD_MANAGER = "tenant-operator"
client = None

METRICS_PORT = 9100

RECONCILES = Counter(
    "tenant_operator_reconciles_total",
    "Reconcile runs, by result",
    ["result"],
)
RECONCILE_SECONDS = Histogram(
    "tenant_operator_reconcile_duration_seconds",
    "Time taken to reconcile one tenant",
)
TENANT_READY = Gauge(
    "tenant_operator_tenant_ready",
    "1 if the tenant is Ready, 0 if not",
    ["tenant"],
)


@kopf.on.startup()
def connect(settings, logger, **_):
    global client
    settings.posting.level = logging.WARNING
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()
    client = dynamic.DynamicClient(api_client.ApiClient())
    start_http_server(METRICS_PORT)
    logger.info("Connected to Kubernetes cluster")


def apply(obj):
    api = client.resources.get(api_version=obj["apiVersion"], kind=obj["kind"])
    client.server_side_apply(
        api,
        body=obj,
        namespace=obj.get("metadata", {}).get("namespace"),
        field_manager=FIELD_MANAGER,
        force_conflicts=True,
    )


def delete_if_exists(api_version, kind, name, namespace):
    api = client.resources.get(api_version=api_version, kind=kind)
    try:
        api.delete(name=name, namespace=namespace)
    except NotFoundError:
        pass


@RECONCILE_SECONDS.time()
def reconcile(name, uid, spec, logger):
    objects = build_all(name, uid, spec)
    for obj in objects:
        apply(obj)
    logger.info(f"Tenant {name} reconciled: {len(objects)} objects applied")
    if spec["plan"] != "large":
        delete_if_exists(
            "autoscaling/v2", "HorizontalPodAutoscaler", "tenant-app", namespace_name(name)
        )


def deployment_replicas(name, spec):
    deployments = client.resources.get(api_version="apps/v1", kind="Deployment")
    dep = deployments.get(name="tenant-app", namespace=namespace_name(name))
    ready = dep.status.readyReplicas or 0
    desired = spec.get("replicas", 1)
    return ready, desired


def ready_condition(old_status, ok, reason, message):
    new = "True" if ok else "False"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    old = next(
        (c for c in (old_status or {}).get("conditions", []) if c.get("type") == "Ready"),
        None,
    )
    since = old["lastTransitionTime"] if old and old.get("status") == new else now
    return {
        "type": "Ready",
        "status": new,
        "lastTransitionTime": since,
        "reason": reason,
        "message": message,
    }


def reconcile_and_report(name, uid, spec, meta, status, body, patch, logger):
    try:
        reconcile(name, uid, spec, logger)
    except DynamicApiError as e:
        RECONCILES.labels(result="error").inc()
        logger.error(f"Applying tenant {name} failed: {e.reason}")
        cond = ready_condition(status, False, "ApplyFailed", str(e.reason))
    else:
        RECONCILES.labels(result="success").inc()
        ready, desired = deployment_replicas(name, spec)
        if ready >= desired:
            cond = ready_condition(
                status, True, "AllReplicasReady", f"{ready}/{desired} replicas ready"
            )
        else:
            cond = ready_condition(
                status, False, "ReplicasNotReady", f"{ready}/{desired} replicas ready"
            )
    patch.status["conditions"] = [cond]
    patch.status["observedGeneration"] = meta.get("generation")
    TENANT_READY.labels(tenant=name).set(1 if cond["status"] == "True" else 0)

    old_ready = next(
        (c.get("status") for c in (status or {}).get("conditions", []) if c.get("type") == "Ready"),
        None,
    )
    if cond["status"] != old_ready:
        event_type = "Normal" if cond["status"] == "True" else "Warning"
        kopf.event(body, type=event_type, reason=cond["reason"], message=cond["message"])


@kopf.on.create(GROUP, VERSION, "tenants")
def on_create(name, uid, spec, meta, status, body, patch, logger, **_):
    reconcile_and_report(name, uid, spec, meta, status, body, patch, logger)


@kopf.on.update(GROUP, VERSION, "tenants", field="spec")
def on_update(name, uid, spec, meta, status, body, patch, logger, **_):
    reconcile_and_report(name, uid, spec, meta, status, body, patch, logger)


@kopf.on.resume(GROUP, VERSION, "tenants")
def on_resume(name, uid, spec, meta, status, body, patch, logger, **_):
    reconcile_and_report(name, uid, spec, meta, status, body, patch, logger)


@kopf.timer(GROUP, VERSION, "tenants", interval=30, initial_delay=30)
def on_timer(name, uid, spec, meta, status, body, patch, logger, **_):
    reconcile_and_report(name, uid, spec, meta, status, body, patch, logger)


@kopf.on.delete(GROUP, VERSION, "tenants")
def on_delete(name, annotations, logger, **_):
    if annotations.get("platform.example.com/protected") == "true":
        raise kopf.TemporaryError(
            f"Tenant {name} is protected; remove the annotation to let the deletion finish",
            delay=15,
        )

    ns_name = namespace_name(name)
    namespaces = client.resources.get(api_version="v1", kind="Namespace")
    try:
        ns = namespaces.get(name=ns_name)
    except NotFoundError:
        logger.info(f"Tenant {name}: namespace {ns_name} is gone, cleanup finished")
        try:
            TENANT_READY.remove(name)
        except KeyError:
            pass
        return

    if not ns.metadata.deletionTimestamp:
        logger.info(f"Tenant {name}: deleting namespace {ns_name}")
        namespaces.delete(name=ns_name)
    raise kopf.TemporaryError(f"Waiting for namespace {ns_name} to be deleted", delay=5)


@kopf.on.event(
    "networking.k8s.io",
    "v1",
    "networkpolicies",
    labels={"app.kubernetes.io/managed-by": MANAGED_BY},
)
def on_policy_event(event, logger, **_):
    if event["type"] != "DELETED":
        return
    policy = event["object"]
    tenant = policy["metadata"]["labels"]["tenant"]
    tenants = client.resources.get(api_version=f"{GROUP}/{VERSION}", kind="Tenant")
    try:
        obj = tenants.get(name=tenant)
    except NotFoundError:
        return
    if obj.metadata.deletionTimestamp:
        return
    message = f"NetworkPolicy {policy['metadata']['name']} was deleted; restoring it"
    logger.warning(message)
    kopf.event(obj.to_dict(), type="Warning", reason="NetworkPolicyDeleted", message=message)
    reconcile(tenant, obj.metadata.uid, obj.to_dict()["spec"], logger)
