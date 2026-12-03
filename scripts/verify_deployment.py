"""Record release image and readiness evidence from read-only Kubernetes queries."""

import argparse
import json
from pathlib import Path
import re
import subprocess


def controller_uid(resource, kind):
    return next(
        (ref["uid"] for ref in resource["metadata"].get("ownerReferences", [])
         if ref["kind"] == kind and ref.get("controller")),
        None,
    )


def check_release(items, release, image, components):
    deployments = {}
    pod_groups = {}
    replica_set_owners = {}
    for item in items:
        metadata = item["metadata"]
        if item["kind"] == "Deployment":
            component = metadata.get("labels", {}).get("app.kubernetes.io/component")
            owner = metadata.get("annotations", {}).get("meta.helm.sh/release-name")
            if owner == release and component in components:
                if component in deployments:
                    raise ValueError(f"More than one Deployment for {component}.")
                deployments[component] = item
        elif item["kind"] == "ReplicaSet":
            replica_set_owners[metadata["uid"]] = controller_uid(item, "Deployment")
        elif item["kind"] == "Pod" and not metadata.get("deletionTimestamp"):
            pod_groups.setdefault(controller_uid(item, "ReplicaSet"), []).append(item)

    missing = components - deployments.keys()
    if missing:
        raise ValueError(f"Missing Helm Deployment components: {', '.join(sorted(missing))}.")

    evidence = []
    for component, deploy in sorted(deployments.items()):
        metadata, spec, status = deploy["metadata"], deploy["spec"], deploy.get("status", {})
        name = metadata["name"]
        count = spec.get("replicas", 1)
        containers = {entry["name"]: entry["image"] for entry in spec["template"]["spec"]["containers"]}
        if containers.get(component) != image:
            raise ValueError(f"{name} does not declare the approved image for {component}.")
        if (
            count < 1
            or status.get("observedGeneration", 0) < metadata["generation"]
            or any(status.get(field, 0) != count for field in ("replicas", "updatedReplicas", "availableReplicas"))
        ):
            raise ValueError(f"{name} has not completed its rollout.")
        pods = [
            pod
            for replica_set, owner in replica_set_owners.items()
            if owner == metadata["uid"]
            for pod in pod_groups.get(replica_set, [])
        ]
        if len(pods) != count:
            raise ValueError(f"{name} has {len(pods)} active Pods, expected {count}.")
        instances = []
        for pod in sorted(pods, key=lambda entry: entry["metadata"]["name"]):
            pod_name = pod["metadata"]["name"]
            declared = {entry["name"]: entry["image"] for entry in pod["spec"]["containers"]}
            pod_status = pod.get("status", {})
            ready = any(c["type"] == "Ready" and c["status"] == "True" for c in pod_status.get("conditions", []))
            runtime = next((c for c in pod_status.get("containerStatuses", []) if c["name"] == component), {})
            if declared.get(component) != image or not (ready and runtime.get("ready") and runtime.get("imageID")):
                raise ValueError(f"Pod {pod_name} is not ready on the approved image.")
            instances.append({"name": pod_name, "runtime_image_id": runtime["imageID"]})
        evidence.append({"deployment": name, "component": component, "image": image, "pods": instances})
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context")
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--components", nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._:/-]+@sha256:[a-f0-9]{64}", args.image):
        parser.error("--image must be a complete SHA-256 digest reference.")
    command = ["kubectl"]
    if args.context:
        command.extend(["--context", args.context])
    command.extend([
        "--namespace", args.namespace, "--request-timeout=30s", "get", "deployments,replicasets,pods",
        "--selector", f"app.kubernetes.io/instance={args.release}", "--output", "json",
    ])
    try:
        response = subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True, timeout=90)
        workloads = check_release(json.loads(response.stdout)["items"], args.release, args.image, set(args.components))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Release verification failed: {error}\n")
    report = {"release": args.release, "namespace": args.namespace, "workloads": workloads}
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Verified {len(workloads)} ready Deployments for {args.namespace}/{args.release}.")


if __name__ == "__main__":
    main()
