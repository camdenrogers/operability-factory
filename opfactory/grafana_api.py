"""Read-only Grafana API client (instant PromQL queries, health). Used by platform status, the UI and verify.

Authenticates with GRAFANA_SA_TOKEN (Viewer is enough). The token is never logged or returned.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from .secrets import get_setting, redact


class GrafanaError(Exception):
    pass


class Grafana:
    def __init__(self, url: str, datasource_uid: str, token: str | None = None, timeout: float = 15):
        self.url = url.rstrip("/")
        self.datasource_uid = datasource_uid
        self._token = token or get_setting("GRAFANA_SA_TOKEN")
        self.timeout = timeout

    def get(self, path: str) -> dict:
        """GET a Grafana API path (JSON)."""
        return self._get(path)

    def _get(self, path: str) -> dict:
        if not self._token:
            raise GrafanaError("GRAFANA_SA_TOKEN is not set (environment or .env)")
        req = urllib.request.Request(self.url + path, headers={"Authorization": f"Bearer {self._token}",
                                                               "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            raise GrafanaError(f"Grafana returned {exc.code} for {path.split('?')[0]}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise GrafanaError(redact(f"Can't reach Grafana at {self.url}: {exc}")) from exc

    def health(self) -> str:
        """Proves the token can read the metrics data source (what the factory needs); raises otherwise."""
        version = self._get("/api/health").get("version", "?")  # no auth: is Grafana up at all?
        ds = self._get(f"/api/datasources/uid/{self.datasource_uid}")  # auth: is the token valid and allowed?
        return f"Grafana {version}; token can read data source '{ds.get('name', self.datasource_uid)}'"

    def query(self, promql: str) -> list[dict]:
        """Instant query through Grafana's data source proxy. Returns Prometheus result vectors."""
        qs = urllib.parse.urlencode({"query": promql})
        data = self._get(f"/api/datasources/proxy/uid/{self.datasource_uid}/api/v1/query?{qs}")
        if data.get("status") != "success":
            raise GrafanaError(f"Query failed: {data.get('error', 'unknown error')}")
        return data["data"]["result"]
