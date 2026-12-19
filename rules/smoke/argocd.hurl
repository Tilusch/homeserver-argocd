GET https://argocd.tilheini.ch/healthz
HTTP 200
[Asserts]
body == "ok\n"
