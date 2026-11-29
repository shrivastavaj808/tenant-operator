"""Tests for the Ready condition logic in tenant_operator/main.py."""

from tenant_operator.main import ready_condition

OLD_TIME = "2026-01-01T00:00:00Z"


def old_status(state):
    return {"conditions": [{"type": "Ready", "status": state, "lastTransitionTime": OLD_TIME}]}


def test_time_is_kept_when_status_does_not_change():
    cond = ready_condition(old_status("True"), True, "AllReplicasReady", "2/2 replicas ready")
    assert cond["lastTransitionTime"] == OLD_TIME


def test_time_is_updated_when_status_flips():
    cond = ready_condition(old_status("True"), False, "ReplicasNotReady", "1/2 replicas ready")
    assert cond["status"] == "False"
    assert cond["lastTransitionTime"] != OLD_TIME


def test_works_before_any_status_exists():
    cond = ready_condition(None, True, "AllReplicasReady", "2/2 replicas ready")
    assert cond["status"] == "True"
