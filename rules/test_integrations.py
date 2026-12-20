import base64
import json
import unittest

import integrations


class Integrations(unittest.TestCase):
    def test_datasource_resolves_to_the_prometheus_http_port(self):
        ini = """[server]
root_url = https://grafana.tilheini.ch
[auth.generic_oauth]
enabled = true
client_id = grafana
auth_url = https://dex.tilheini.ch/auth
token_url = https://dex.tilheini.ch/token
api_url = https://dex.tilheini.ch/userinfo
"""
        data = {"grafana.ini": ini}
        service = {
            "kind": "Service",
            "metadata": {"name": "monitoring-prometheus", "namespace": "monitoring"},
            "spec": {
                "selector": {"operator.prometheus.io/name": "prom"},
                "ports": [{"name": "http-web", "port": 9090}, {"name": "reloader-web", "port": 8080}],
            },
        }
        docs = {
            "ConfigMap monitoring/grafana": {"kind": "ConfigMap", "data": data},
            "Prometheus monitoring/prom": {"kind": "Prometheus"},
            "Service monitoring/monitoring-prometheus": service,
        }
        for host, port in (("kps-prometheus", 9090), ("monitoring-prometheus", 8080), ("monitoring-prometheus", 9090)):
            source = {"type": "prometheus", "isDefault": True, "url": f"http://{host}.monitoring.svc:{port}"}
            data["datasources.yaml"] = json.dumps({"datasources": [source]})
            if host == "monitoring-prometheus" and port == 9090:
                integrations.monitoring(docs)
            else:
                with self.assertRaisesRegex(SystemExit, "datasource"):
                    integrations.monitoring(docs)
        del docs["Prometheus monitoring/prom"]
        with self.assertRaisesRegex(SystemExit, "datasource"):
            integrations.monitoring(docs)

    def test_dex_rejects_an_unregistered_redirect_without_printing_its_config(self):
        clients = [{"id": key, "redirectURIs": sorted(urls)} for key, urls in integrations.CALLBACKS.items()]
        clients[0]["redirectURIs"].append("https://unexpected.example.org")
        config = json.dumps({"issuer": integrations.DEX, "staticClients": clients}).encode()
        with self.assertRaisesRegex(SystemExit, "callbacks") as error:
            integrations.dex({"Secret dex/dex": {"data": {"config.yaml": base64.b64encode(config)}}})
        self.assertNotIn("unexpected.example.org", str(error.exception))

    def test_mod_scope_covers_changes_additions_and_removals(self):
        before = [{"id": "one", "version": "1"}, {"id": "old"}]
        after = [{"id": "one", "version": "2"}, {"id": "new"}]
        agent = {"head": {"ref": "codex/upgrade"}}
        for body in ("", "Expected mods: one, new"):
            with self.assertRaisesRegex(SystemExit, "mod"):
                integrations.mod_changes(before, after, {**agent, "body": body})
        integrations.mod_changes(before, after, {**agent, "body": "Expected mods: new, old, one"})
        with self.assertRaisesRegex(SystemExit, "duplicate"):
            integrations.mod_changes(before, after + [after[0]], agent)
