"""Rollout evidence must reflect the expected image and available replicas."""

from pathlib import Path
from runpy import run_path

import pytest

check_release = run_path(str(Path(__file__).resolve().parents[1] / "scripts/verify_deployment.py"))["check_release"]
IMAGE = f"ghcr.io/example/portal@sha256:{'a' * 64}"


@pytest.fixture
def rollout():
    container = {"name": "api", "image": IMAGE}
    return [
        {
            "kind": "Deployment",
            "metadata": {
                "name": "portal-api", "uid": "deployment-uid", "generation": 2,
                "labels": {"app.kubernetes.io/component": "api"},
                "annotations": {"meta.helm.sh/release-name": "portal"},
            },
            "spec": {"replicas": 1, "template": {"spec": {"containers": [dict(container)]}}},
            "status": {"observedGeneration": 2, "replicas": 1, "updatedReplicas": 1, "availableReplicas": 1},
        },
        {
            "kind": "ReplicaSet",
            "metadata": {
                "uid": "set-uid",
                "ownerReferences": [{"uid": "deployment-uid", "kind": "Deployment", "controller": True}],
            },
        },
        {
            "kind": "Pod",
            "metadata": {
                "name": "portal-api-test-1",
                "ownerReferences": [{"uid": "set-uid", "kind": "ReplicaSet", "controller": True}],
            },
            "spec": {"containers": [dict(container)]},
            "status": {
                "conditions": [{"type": "Ready", "status": "True"}],
                "containerStatuses": [{"name": "api", "ready": True, "imageID": f"sha256:{'b' * 64}"}],
            },
        },
    ]


def test_reports_pod_image_id_for_the_approved_image(rollout):
    workload, = check_release(rollout, "portal", IMAGE, {"api"})
    assert workload["image"] == IMAGE
    assert workload["pods"] == [{"name": "portal-api-test-1", "runtime_image_id": f"sha256:{'b' * 64}"}]


@pytest.mark.parametrize("gap", ["missing-worker", "stale-controller", "other-owner", "other-image", "not-ready"])
def test_refuses_incomplete_or_different_rollouts(rollout, gap):
    components = {"api"}
    if gap == "missing-worker":
        components.add("sync-worker")
    elif gap == "stale-controller":
        rollout[0]["status"]["observedGeneration"] = 1
    elif gap == "other-owner":
        rollout[1]["metadata"]["ownerReferences"][0]["uid"] = "other"
    elif gap == "other-image":
        rollout[2]["spec"]["containers"][0]["image"] = "ghcr.io/example/portal:old"
    else:
        rollout[2]["status"]["containerStatuses"][0]["ready"] = False
    with pytest.raises(ValueError):
        check_release(rollout, "portal", IMAGE, components)
