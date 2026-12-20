GET https://grafana.tilheini.ch/api/health
HTTP 200
[Asserts]
jsonpath "$.database" == "ok"
