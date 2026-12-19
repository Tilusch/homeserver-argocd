GET https://dex.tilheini.ch/.well-known/openid-configuration
HTTP 200
[Asserts]
jsonpath "$.issuer" == "https://dex.tilheini.ch"
jsonpath "$.authorization_endpoint" == "https://dex.tilheini.ch/auth"
jsonpath "$.token_endpoint" == "https://dex.tilheini.ch/token"
