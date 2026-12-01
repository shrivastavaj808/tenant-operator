"""Tests for the pure builder functions in tenant_operator/resources.py."""

from typing import Literal

import pytest

from tenant_operator.resources import PLANS, PRIORITY, build_all

UID = "test-uid-123"


def small_spec(replicas=2):
    return {"plan": "small", "replicas": replicas}


def large_spec(replicas=2):
    return {"plan": "large", "replicas": replicas}


def by_kind(objects, kind):
    return [o for o in objects if o["kind"] == kind]


def one(objects, kind):
    found = by_kind(objects, kind)
    assert len(found) == 1, f"expected exactly one {kind}, got {len(found)}"
    return found[0]


def pod_spec(objects):
    return one(objects, "Deployment")["spec"]["template"]["spec"]


def all_containers(objects):
    spec = pod_spec(objects)
    return spec.get("initContainers", []) + spec["containers"]


def test_small_plan_builds_12_objects_without_hpa():
    objects = build_all("acme", UID, small_spec())
    assert len(objects) == 12
    assert by_kind(objects, "HorizontalPodAutoscaler") == []


def test_small_plan_operator_sets_replicas():
    objects = build_all("acme", UID, small_spec(replicas=2))
    assert one(objects, "Deployment")["spec"]["replicas"] == 2


def test_large_plan_adds_hpa_and_leave_replicas_to_it():
    objects = build_all("initech", UID, large_spec(replicas=3))
    assert one(objects, "HorizontalPodAutoscaler")["spec"]["minReplicas"] == 3
    assert "replicas" not in one(objects, "Deployment")["spec"]


@pytest.mark.parametrize("plan", ["small", "large"])
def test_quota_and_priority_match_plan(plan: Literal["small"] | Literal["large"]):
    objects = build_all("acme", UID, {"plan": plan, "replicas": 2})
    assert one(objects, "ResourceQuota")["spec"]["hard"] == PLANS[plan]
    assert pod_spec(objects)["priorityClassName"] == PRIORITY[plan]


def test_every_object_is_owned_by_the_tenant():
    for obj in build_all("acme", UID, small_spec()):
        owner = obj["metadata"]["ownerReferences"][0]
        assert owner["uid"] == UID, obj["kind"]
        assert owner["controller"] is True, obj["kind"]
        if obj["kind"] != "Namespace":
            assert obj["metadata"]["namespace"] == "tenant-acme", obj["kind"]


def test_every_container_is_quota_ready_and_locked_down():
    objects = build_all("acme", UID, small_spec())
    assert pod_spec(objects)["securityContext"]["runAsNonRoot"] is True
    for c in all_containers(objects):
        assert "cpu" in c["resources"]["requests"], c["name"]
        assert "memory" in c["resources"]["requests"], c["name"]
        assert "memory" in c["resources"]["limits"], c["name"]
        assert c["securityContext"]["allowPrivilegeEscalation"] is False, c["name"]
        assert c["securityContext"]["capabilities"]["drop"] == ["ALL"], c["name"]


def test_secret_is_mounted_where_the_app_reads_it():
    app = pod_spec(build_all("acme", UID, small_spec()))["containers"][0]
    assert {m["mountPath"] for m in app["volumeMounts"]} == {"/etc/tenant-secrets"}


def test_ingress_host_uses_tenant_name():
    ingress = one(build_all("globex", UID, small_spec()), "Ingress")
    assert ingress["spec"]["rules"][0]["host"] == "globex.tenants.local"
    assert ingress["spec"]["tls"][0]["hosts"] == ["globex.tenants.local"]


def test_rolling_update_never_drops_below_desired_replicas():
    strategy = one(build_all("acme", UID, small_spec(replicas=1)), "Deployment")["spec"]["strategy"]
    assert strategy["rollingUpdate"]["maxUnavailable"] == 0
    assert strategy["rollingUpdate"]["maxSurge"] >= 1


def test_prometheus_can_scrape_the_app():
    objects = build_all("acme", UID, small_spec())
    deployment = one(objects, "Deployment")
    annotations = deployment["spec"]["template"]["metadata"]["annotations"]
    assert annotations["prometheus.io/scrape"] == "true"
    policies = {p["metadata"]["name"]: p for p in by_kind(objects, "NetworkPolicy")}
    allowed = policies["allow-monitoring"]["spec"]["ingress"][0]["from"][0]["namespaceSelector"]
    assert allowed["matchLabels"]["kubernetes.io/metadata.name"] == "monitoring"
