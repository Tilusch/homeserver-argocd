GET https://tilheini.ch/healthz
HTTP 200
[Asserts]
body == "ok\n"

GET https://tilheini.ch/
HTTP 200
[Asserts]
header "Content-Type" startsWith "text/html"
xpath "string(//title)" contains "Til Heini"
