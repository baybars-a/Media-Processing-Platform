"""Policy check for the Kubernetes manifests.

Security posture is easy to add once and lose quietly: a new Deployment gets
copy-pasted from an older one, a `securityContext` block is dropped in a merge,
and nothing fails until an audit. This asserts the properties every application
workload must hold, so drift breaks CI instead of surviving to production.

Scope is application workloads only — the in-cluster postgres/redis/minio are
development conveniences, not things this project ships.

Run: python scripts/check_manifests.py   (CI: uv run --with pyyaml ...)
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

MANIFEST_DIR = Path(__file__).resolve().parents[1] / "infrastructure" / "kubernetes"
APP_IMAGE_PREFIXES = ("media-platform/api", "media-platform/worker")


def _pod_specs(doc: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Pod templates, wherever a workload kind happens to keep them."""
    template = doc.get("spec", {}).get("template", {})
    if isinstance(template, dict) and isinstance(template.get("spec"), dict):
        yield template["spec"]


def _containers(pod: dict[str, Any]) -> list[dict[str, Any]]:
    return [*pod.get("initContainers", []), *pod.get("containers", [])]


def _is_application(pod: dict[str, Any]) -> bool:
    return any(
        str(c.get("image", "")).startswith(APP_IMAGE_PREFIXES) for c in _containers(pod)
    )


def check_pod(name: str, pod: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    security = pod.get("securityContext") or {}

    if not security.get("runAsNonRoot"):
        problems.append(f"{name}: pod securityContext lacks runAsNonRoot")
    if not isinstance(security.get("runAsUser"), int):
        # The kubelet cannot verify a named USER from the image, only a numeric
        # UID — this is the M7 finding, kept enforced.
        problems.append(f"{name}: runAsUser must be numeric for runAsNonRoot to be checkable")
    if (security.get("seccompProfile") or {}).get("type") != "RuntimeDefault":
        problems.append(f"{name}: pod securityContext lacks seccompProfile RuntimeDefault")
    if pod.get("automountServiceAccountToken") is not False:
        problems.append(f"{name}: automountServiceAccountToken must be false (no API access)")

    for container in _containers(pod):
        label = f"{name}/{container.get('name', '?')}"
        security = container.get("securityContext") or {}

        if security.get("allowPrivilegeEscalation") is not False:
            problems.append(f"{label}: allowPrivilegeEscalation must be false")
        if (security.get("capabilities") or {}).get("drop") != ["ALL"]:
            problems.append(f"{label}: capabilities must drop ALL")
        if security.get("readOnlyRootFilesystem") is not True:
            problems.append(f"{label}: readOnlyRootFilesystem must be true")

        mounts = {m.get("mountPath") for m in container.get("volumeMounts", [])}
        if "/tmp" not in mounts:
            # Python, ffmpeg and celery beat all need scratch space; a
            # read-only root without it fails at runtime, not at apply time.
            problems.append(f"{label}: read-only root filesystem needs a writable /tmp volume")

        if "memory" not in (container.get("resources", {}).get("limits") or {}):
            problems.append(f"{label}: needs a memory limit (unbounded growth evicts neighbours)")
        if "requests" not in container.get("resources", {}):
            problems.append(f"{label}: needs resource requests for the scheduler to place it")

    return problems


def main() -> int:
    problems: list[str] = []
    checked = 0

    for path in sorted(MANIFEST_DIR.rglob("*.yaml")):
        try:
            documents = list(yaml.safe_load_all(path.read_text(encoding="utf-8")))
        except yaml.YAMLError as exc:
            problems.append(f"{path.relative_to(MANIFEST_DIR)}: invalid YAML: {exc}")
            continue

        for doc in documents:
            if not isinstance(doc, dict):
                continue
            for pod in _pod_specs(doc):
                if not _is_application(pod):
                    continue
                checked += 1
                name = f"{path.name}:{doc.get('metadata', {}).get('name', '?')}"
                problems.extend(check_pod(name, pod))

    if checked == 0:
        print("no application workloads found — is the manifest path right?")
        return 1

    print(f"checked {checked} application workload(s) in {MANIFEST_DIR.name}/")
    for problem in problems:
        print(f"  FAIL  {problem}")
    if problems:
        print(f"\n{len(problems)} policy violation(s)")
        return 1
    print("all workloads satisfy the required security and resource policy")
    return 0


if __name__ == "__main__":
    sys.exit(main())
