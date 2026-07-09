# infrastructure

| Directory | Responsibility |
|---|---|
| `docker/` | Dockerfiles for the two images: `api` (slim, no ffmpeg/ML) and `worker` (ffmpeg + ML deps). Multi-stage builds, non-root users, pinned bases. Arrives Milestone 2 |
| `kubernetes/` | Manifests/Helm: deployments (api + one per worker queue), Redis, Postgres, MinIO, Ingress, HPA, probes, PVCs. Arrives Milestone 7 |

`docker-compose.yml` at the repo root is the development environment;
Kubernetes is the deployment target. Compose is never used in production.
