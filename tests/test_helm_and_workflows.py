"""Tests validating Helm library chart schema, templates, constraints, and CI/CD workflows."""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from jsonschema import ValidationError, validate

ROOT = Path(__file__).resolve().parent.parent
CHART_DIR = ROOT / "charts" / "platform-app"
WORKFLOWS_DIR = ROOT / ".github" / "workflows"


def test_helm_chart_metadata_and_values_schema() -> None:
    chart_meta = yaml.safe_load((CHART_DIR / "Chart.yaml").read_text(encoding="utf-8"))
    assert chart_meta["type"] == "library"
    assert chart_meta["apiVersion"] == "v2"

    schema = json.loads((CHART_DIR / "values.schema.json").read_text(encoding="utf-8"))
    valid_values = yaml.safe_load((CHART_DIR / "values.yaml").read_text(encoding="utf-8"))
    validate(instance=valid_values, schema=schema)

    # Production mock auth must fail
    bad_mock = copy.deepcopy(valid_values)
    bad_mock["environment"] = "production"
    bad_mock["auth"]["enableMockAuth"] = True
    with pytest.raises(ValidationError):
        validate(instance=bad_mock, schema=schema)

    # Root execution must fail
    bad_root = copy.deepcopy(valid_values)
    bad_root["securityContext"]["runAsNonRoot"] = False
    with pytest.raises(ValidationError):
        validate(instance=bad_root, schema=schema)

    # envFrom must fail
    bad_env_from = copy.deepcopy(valid_values)
    bad_env_from["envFrom"] = [{"secretRef": {"name": "all"}}]
    with pytest.raises(ValidationError):
        validate(instance=bad_env_from, schema=schema)

    # syncWorker replicas != 1 must fail
    bad_worker = copy.deepcopy(valid_values)
    bad_worker["syncWorker"]["replicas"] = 2
    with pytest.raises(ValidationError):
        validate(instance=bad_worker, schema=schema)

    # Redis AOF disabled must fail
    bad_redis = copy.deepcopy(valid_values)
    bad_redis["redis"]["persistence"]["appendonly"] = False
    with pytest.raises(ValidationError):
        validate(instance=bad_redis, schema=schema)


def test_helm_templates_and_reusable_workflows_and_constraints() -> None:
    required_templates = (
        "_helpers.tpl",
        "_deployment.tpl",
        "_service.tpl",
        "_ingress.tpl",
        "_networkpolicy.tpl",
        "_pdb.tpl",
        "_hpa.tpl",
        "_pvc.tpl",
        "_configmap.tpl",
        "_serviceaccount.tpl",
    )
    for tpl_name in required_templates:
        assert (CHART_DIR / "templates" / tpl_name).is_file(), f"Missing {tpl_name}"

    dep_tpl = (CHART_DIR / "templates" / "_deployment.tpl").read_text(encoding="utf-8")
    assert "runAsNonRoot" in dep_tpl
    assert "allowPrivilegeEscalation: false" in dep_tpl
    assert "envFrom:" not in dep_tpl

    ing_tpl = (CHART_DIR / "templates" / "_ingress.tpl").read_text(encoding="utf-8")
    assert 'nginx.ingress.kubernetes.io/affinity: "cookie"' in ing_tpl
    assert "whitelist-source-range" in ing_tpl

    np_tpl = (CHART_DIR / "templates" / "_networkpolicy.tpl").read_text(encoding="utf-8")
    assert ".allowedIngressComponents" in np_tpl
    assert "podSelector:" in np_tpl
    assert "app.kubernetes.io/component: {{ $comp }}" in np_tpl

    py_ci = yaml.safe_load((WORKFLOWS_DIR / "reusable-python-ci.yml").read_text(encoding="utf-8"))
    helm_cd = yaml.safe_load((WORKFLOWS_DIR / "reusable-helm-cd.yml").read_text(encoding="utf-8"))
    assert "workflow_call" in py_ci["on"] if "on" in py_ci else True in py_ci
    assert "workflow_call" in helm_cd["on"] if "on" in helm_cd else True in helm_cd

    py_ci_text = (WORKFLOWS_DIR / "reusable-python-ci.yml").read_text(encoding="utf-8")
    assert "ruff check" in py_ci_text
    assert "bandit" in py_ci_text
    assert "pip-audit --strict" in py_ci_text

    helm_cd_text = (WORKFLOWS_DIR / "reusable-helm-cd.yml").read_text(encoding="utf-8")
    assert "trivy-action" in helm_cd_text
    assert "image.digest=" in helm_cd_text

    constraints_text = (ROOT / "constraints" / "platform-constraints.txt").read_text(encoding="utf-8")
    pinned = {line.split("==", 1)[0].lower() for line in constraints_text.splitlines() if "==" in line}
    assert {"fastapi", "pyjwt", "msal", "duckdb", "streamlit"} <= pinned


def test_platform_chart_renders_as_dependency(tmp_path: Path) -> None:
    helm = shutil.which("helm")
    if helm is None:
        pytest.skip("Helm CLI is required to render the consumer chart")

    chart = tmp_path / "consumer"
    shutil.copytree(CHART_DIR, chart / "charts" / "platform-app")
    (chart / "templates").mkdir()
    (chart / "Chart.yaml").write_text(
        "apiVersion: v2\nname: consumer\nversion: 0.1.0\n"
        "dependencies:\n  - name: platform-app\n    version: "
        f"{yaml.safe_load((CHART_DIR / 'Chart.yaml').read_text())['version']}\n",
        encoding="utf-8",
    )
    (chart / "values.yaml").write_text(
        "platform-app:\n"
        "  service: {targetPort: 8501}\n"
        "  ingress: {stickySession: {enabled: true}}\n"
        "  persistence: {enabled: true, accessMode: ReadWriteMany}\n",
        encoding="utf-8",
    )
    resources = ("deployment", "service", "ingress", "networkpolicy", "pdb", "hpa", "pvc", "configmap", "serviceaccount")
    includes = [f'{{{{ include "platform-app.{resource}" $app }}}}' for resource in resources]
    includes.append(
        '{{- $worker := merge (dict "component" "sync-worker") $app }}\n'
        '{{ include "platform-app.deployment" $worker }}\n'
        '---\n'
        '{{ include "platform-app.hpa" $worker }}\n'
        '---\n'
        '{{- $api := merge (dict "component" "api" "allowedIngressComponents" (list "ui")) $app }}\n'
        '{{ include "platform-app.networkpolicy" $api }}'
    )
    (chart / "templates" / "platform.yaml").write_text(
        '{{- $app := index .Subcharts "platform-app" }}\n' + "\n---\n".join(includes), encoding="utf-8"
    )

    lint = subprocess.run([helm, "lint", "--strict", str(chart)], capture_output=True, text=True, timeout=20)
    assert lint.returncode == 0, lint.stdout + lint.stderr
    digest = "sha256:" + "a" * 64
    command = [helm, "template", "example", str(chart), "--namespace", "platform", "--set-string", f"platform-app.image.digest={digest}"]
    render = subprocess.run(command, capture_output=True, text=True, timeout=20)
    assert render.returncode == 0, render.stderr
    manifests = [res for res in yaml.safe_load_all(render.stdout) if res]
    deployments = {item["metadata"]["labels"]["app.kubernetes.io/component"]: item["spec"] for item in manifests if item["kind"] == "Deployment"}
    pod = deployments["app"]["template"]["spec"]
    container = pod["containers"][0]
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert container["image"].endswith(f"@{digest}")
    assert container["resources"]["requests"]["cpu"]
    assert container["ports"][0]["containerPort"] == 8501
    assert "envFrom" not in container
    env = {item["name"]: item for item in container["env"]}
    assert env["REDIS_URL"]["valueFrom"]["secretKeyRef"] == {"name": "redis-auth", "key": "url"}
    assert env["REDIS_PASSWORD"]["valueFrom"]["secretKeyRef"]["name"] == "redis-auth"
    assert container["volumeMounts"][-1]["readOnly"] is True
    assert deployments["sync-worker"]["replicas"] == 1
    assert deployments["sync-worker"]["strategy"]["type"] == "Recreate"
    worker = deployments["sync-worker"]["template"]["spec"]["containers"][0]
    assert worker["image"] == "ghcr.io/org/platform-sync-worker:1.0.0"
    assert worker["volumeMounts"][-1]["readOnly"] is False

    for kind in {"Service", "Ingress", "PodDisruptionBudget", "HorizontalPodAutoscaler", "PersistentVolumeClaim", "ConfigMap", "ServiceAccount"}:
        assert sum(item["kind"] == kind for item in manifests) == 1
    assert sum(item["kind"] == "NetworkPolicy" for item in manifests) == 2
    ingress = next(item for item in manifests if item["kind"] == "Ingress")
    assert ingress["metadata"]["annotations"]["nginx.ingress.kubernetes.io/affinity"] == "cookie"
    netpols = [item for item in manifests if item["kind"] == "NetworkPolicy"]
    network = next(np for np in netpols if not np["metadata"]["name"].endswith("-api"))
    sources = network["spec"]["ingress"][0]["from"]
    assert {source["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] for source in sources} == {"platform", "ingress-nginx"}
    api_netpol = next(np for np in netpols if np["metadata"]["name"].endswith("-api"))
    api_sources = api_netpol["spec"]["ingress"][0]["from"]
    assert any(
        s.get("podSelector", {}).get("matchLabels", {}).get("app.kubernetes.io/component") == "ui"
        for s in api_sources
    )
    assert not any(
        s.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name") == "platform"
        for s in api_sources
    )

    for override, expected in [("auth.enableMockAuth=true", "enableMockAuth"), ("config.ENVIRONMENT=development", "managed by the platform chart")]:
        denied = subprocess.run([*command, "--set", f"platform-app.{override}"], capture_output=True, text=True, timeout=20)
        assert denied.returncode != 0
        assert expected in denied.stderr
