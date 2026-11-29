# pcfb-backend: predict-availability fast burn (test)

**Severity:** page · **Owner:** camdenrogers · **Tier:** tier-2
**Dashboard:** "pcfb-backend (test)" in Grafana, folder "pcfb-backend (test)"

## What fired

More than 7.2% of `GET /api/predict` requests returned a 5xx over both the last hour and the last
5 minutes. That's 14.4× the rate the 99.5% / 28-day SLO allows; left alone it spends 2% of the
month's error budget every hour.

## Impact

Visitors picking two teams get an error instead of a spread.

## First checks (5 minutes)

1. **Is it one status code?** Dashboard → "Errors: 5xx ratio by route". In Explore, break
   `http_server_request_duration_seconds_count{job="pcfb-backend",http_route="/api/predict"}` down by
   `http_response_status_code`.
   - **503 only** → the API has no trained model ("Model not trained yet"). Go to *Model missing*.
   - **500** → an exception. Open a failing trace (Explore → Tempo, `service.name=pcfb-backend`,
     status error) and read the exception event.
2. **Is the database reachable?** In the failing trace, look for a failed or slow SQLAlchemy span.
   Postgres is Neon in test/prod; check the Neon console for the `pcfb-test` project.
3. **Did something just change?** `git fetch && git show origin/env/test:DEPLOYED_SHA`, then compare
   with the time the alert started. A deploy right before the alert is the most likely cause.
4. **Is fault injection on?** In test, the factory's fault-injection middleware may be enabled for a
   demo. Check its status endpoint before debugging further.

## Likely causes (from the service's dependencies)

| Cause | Signal |
|---|---|
| No active model (fresh database, failed refresh) | 503s; `/api/model` returns `ready: false` |
| Postgres (Neon) unavailable or suspended | DB spans erroring; connection errors in logs |
| Bad deploy | Errors start at the deploy time |
| Pod restarting / OOM (384 Mi limit) | Heartbeat gaps; `kubectl get pods -n pcfb-test` shows restarts |

## Fixes

- **Model missing:** `kubectl create job -n pcfb-test refresh-$(date +%s) --from=cronjob/pcfb-refresh`.
- **Bad deploy:** revert the last commit on `env/test` with `git revert` and push.
- **Database:** wait for Neon to recover; nothing in the app to change.

## Escalation

1. Service owner: camdenrogers.
2. If the cause is the platform (nodes, ArgoCD, tunnel), follow `docs/platform.md` → Runbook.
