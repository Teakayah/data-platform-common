"""Tests validating Helm library chart schema, templates, constraints, and CI/CD workflows."""

from __future__ import annotations

import copy
import json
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
    for pkg in ("fastapi==0.136.3", "PyJWT==2.13.0", "msal==1.37.0", "duckdb==1.5.3", "streamlit==1.58.0"):
        assert pkg in constraints_text
