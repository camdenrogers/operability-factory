# pcfb-backend: not reporting (test)

**Severity:** page · **Owner:** camdenrogers · **Tier:** tier-2

## What fired

Grafana has received no telemetry from `pcfb-backend` in test for 10 minutes. The SDK exports
metrics every 60 seconds even with no traffic, so this means the process is down or can't reach
Grafana Cloud, not that the service is idle.

This alert covers outages the SLOs can't see: if the backend isn't running, it records no failed
requests, so error budget doesn't move.

## First checks

1. **Is Grafana Cloud ingest healthy?** Check status.grafana.com. If ingest is degraded, every
   service will show this alert; wait it out.
2. **Is the site up?** Open the test URL. A Cloudflare error page means the request never reached
   the cluster or the backend.
3. **Are the nodes up?** Nodes are Spot VMs and can be preempted. Open the IAP tunnel and run
   `kubectl get nodes`. A missing node is normally recreated by its instance group within minutes.
4. **Is the pod running?** `kubectl get pods -n pcfb-test -l app.kubernetes.io/name=backend` and
   `kubectl describe` for crash loops or image pull errors.
5. **Is telemetry blocked?** If the pod is healthy but nothing arrives, check the pod logs for OTLP
   export errors (401 = token wrong or rotated; timeouts = egress).

## Likely causes

| Cause | Signal |
|---|---|
| Spot preemption | Node missing or recently created; recovers on its own |
| Crash loop | Pod restarts; read the previous container's logs |
| OTLP token rotated or missing | Pod healthy, 401s in logs; check the ExternalSecret sync status |
| Grafana Cloud incident | All services silent at once |

## Escalation

1. Service owner: camdenrogers.
2. Platform issues: `docs/platform.md` → Runbook.
