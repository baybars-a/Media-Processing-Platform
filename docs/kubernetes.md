# Kubernetes Deployment (Milestone 7)

Everything lives in [`infrastructure/kubernetes/`](../infrastructure/kubernetes/)
and applies with `kubectl apply -k`. Verified on a local kind cluster.

## Topology

| Workload | Kind | Notes |
|---|---|---|
| `api` | Deployment ×2 + HPA (CPU, 2–6) | liveness `/healthz`, readiness `/readyz` — a dead Redis fails readiness (no traffic), never liveness (no restart storm) |
| `worker-media` / `-transcription` / `-analysis` | Deployment per queue | probes on the `:9100` metrics server; 45s termination grace → Celery warm shutdown; transcription pins a model-cache PVC (Recreate strategy: RWO volume) |
| `beat` | Deployment ×1, Recreate | the only schedule producer; two beats = duplicate sweeps |
| `db-migrate` | Job | sole owner of Alembic migrations; app pods gate on the schema via a `wait-for-schema` initContainer (scaled replicas must not race migrations) |
| `postgres`, `minio` | StatefulSet + PVC | prod swaps these for RDS/S3; the app only sees a DSN and an S3 API |
| `redis` | Deployment, **no PVC** | lossy transport over the durable ledger (ADR-0002); the reconciliation sweep covers broker loss |

Worker autoscaling is deliberately **not** CPU-based: a backlogged-but-idle
queue shows low CPU exactly when you need replicas. `optional/keda-scaledobjects.yaml`
scales each worker on Redis queue depth (requires [KEDA](https://keda.sh)).

## Local run (kind)

```bash
# 1. Build and load images
docker compose build api worker-media
docker tag media-processing-platform-api media-platform/api:dev
docker tag media-processing-platform-worker-media media-platform/worker:dev
kind create cluster --name media-platform --config infrastructure/kubernetes/kind-cluster.yaml
kind load docker-image media-platform/api:dev media-platform/worker:dev --name media-platform

# 2. Deploy
kubectl apply -k infrastructure/kubernetes
kubectl -n media-platform wait --for=condition=available deployment --all --timeout=300s

# 3. Use it (NodePorts mapped by kind-cluster.yaml)
python scripts/smoke.py --api http://localhost:28080

# 4. HPA needs metrics-server on kind:
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
kubectl -n kube-system patch deployment metrics-server --type=json \
  -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
```

## The kill test on Kubernetes (both verified live)

```bash
# Graceful path: SIGTERM -> Celery warm shutdown finishes in-flight work
# within terminationGracePeriodSeconds; no retry is even needed.
python scripts/chaos_demo.py --api http://localhost:28080 --revive-command= \
  --kill-command "kubectl -n media-platform delete pod -l app=worker-media --wait=false"

# Crash path: SIGKILL orphans the RUNNING task; after the visibility timeout
# the redelivered message is TAKEN OVER (attempt 2) by the replacement pod.
python scripts/chaos_demo.py --api http://localhost:28080 --revive-command= \
  --kill-command "kubectl -n media-platform delete pod -l app=worker-media --grace-period=0 --force --wait=false"
```

Kubernetes recreates the pod automatically (no revive step). Rolling deploys
are the graceful path; node failure is the crash path — both end in a
completed job with zero loss (ADR-0002/0004).

## Production deltas (documented, deliberately not built)

- Postgres/MinIO → RDS/S3; secrets → ExternalSecrets/SSM, never manifests
- Ingress with TLS (manifest included; kind verification uses NodePort)
- kube-prometheus-stack scraping `api:8000/metrics` and `tier=worker` pods on `:9100`
- PodDisruptionBudgets and topology spread once replicas > 1 matters
