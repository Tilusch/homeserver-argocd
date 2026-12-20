"""Check the two ends of each integration against the same pinned expectations."""
import base64
import configparser
import json
import os
import re
import sys
from pathlib import Path

import yaml
from render_diff import agent_pr, objects, pull_request

# Repository suffix, chart path. Each repo also verifies that its own chart exists.
CHARTS = {
    "argocd": ("argocd", "argocd"),
    "cert-manager": ("cert-manager", "."),
    "dex": ("dex", "."),
    "monitoring": ("monitoring", "."),
    "website": ("cv", "chart"),
}
ISSUERS = {"letsencrypt-prod": "acme-v02", "letsencrypt-staging": "acme-staging-v02"}
DEX = "https://dex.tilheini.ch"
ARGO = "https://argocd.tilheini.ch"
GRAFANA = "https://grafana.tilheini.ch"
CALLBACKS = {
    "argocd": {ARGO + "/auth/callback", "http://localhost:8085/auth/callback"},
    "grafana": {GRAFANA + "/login/generic_oauth"},
}


def require(ok, message):
    if not ok:
        raise SystemExit("Integration check failed: " + message)


def applications(docs):
    apps = {**CHARTS, "root": ("argocd", "apps")}
    expected_apps = {f"Application argocd/{name}" for name in apps} | {"ApplicationSet argocd/games"}
    require({name for name in docs if name.startswith(("Application ", "ApplicationSet "))} == expected_apps,
            "check the list of Argo CD applications and their sources in integrations.py")
    for app, (repo, path) in apps.items():
        source = docs[f"Application argocd/{app}"]["spec"]["source"]
        expected = f"https://github.com/Tilusch/homeserver-{repo}.git"
        require((source["repoURL"], source["targetRevision"], source["path"]) == (expected, "main", path),
                f"{app} must read {expected} at main, path {path}")
    games = docs["ApplicationSet argocd/games"]["spec"]
    git = games["generators"][0]["git"]
    source = games["template"]["spec"]["source"]
    require(git["repoURL"] == source["repoURL"] == "https://github.com/Tilusch/homeserver-games.git"
            and git["revision"] == source["targetRevision"] == "main"
            and git["directories"] == [{"path": "games/*"}]
            and source["path"] == "charts/{{.path.basename}}"
            and source["helm"]["valueFiles"] == ["../../games/{{.path.basename}}/values.yaml"],
            "games must pair each games/<name>/values.yaml with charts/<name> on main")


def dex(docs):
    config = yaml.safe_load(base64.b64decode(docs["Secret dex/dex"]["data"]["config.yaml"]))
    require(config["issuer"] == DEX, "Dex issuer differs from the consumer URLs")
    clients = config["staticClients"]
    require(len(clients) == len(CALLBACKS) and {c["id"]: set(c["redirectURIs"]) for c in clients} == CALLBACKS,
            "Dex clients and callbacks must match Argo CD, its CLI and Grafana")
    require(any(c["type"] == "github" and c["config"]["redirectURI"] == DEX + "/callback"
                for c in config["connectors"]), "GitHub sign-in must return to the Dex callback")


def monitoring(docs):
    data = docs["ConfigMap monitoring/grafana"]["data"]
    sources = yaml.safe_load(data["datasources.yaml"])["datasources"]
    urls = set()
    for obj in docs.values():
        if obj["kind"] != "Service":
            continue
        name, namespace = obj["metadata"]["name"], obj["metadata"].get("namespace", "monitoring")
        target = obj["spec"].get("selector", {}).get("operator.prometheus.io/name")
        if f"Prometheus {namespace}/{target}" in docs:
            for port in obj["spec"]["ports"]:
                if port.get("name") == "http-web" and port.get("protocol", "TCP") == "TCP":
                    urls.add(f"http://{name}.{namespace}.svc:{port['port']}")
    require(any(s["type"] == "prometheus" and s.get("isDefault") is True and s["url"] in urls
                and s.get("access", "proxy") == "proxy" for s in sources),
            "Grafana's default datasource must use the rendered Prometheus Service and its HTTP port")
    ini = configparser.ConfigParser(interpolation=None)
    ini.read_string(data["grafana.ini"])
    auth = ini["auth.generic_oauth"]
    require(ini["server"]["root_url"] == GRAFANA and auth.getboolean("enabled") and auth["client_id"] == "grafana"
            and auth["auth_url"] == DEX + "/auth" and auth["token_url"] == DEX + "/token"
            and auth["api_url"] == DEX + "/userinfo", "Grafana OAuth must match the Dex client and endpoints")


def mods(docs):
    return json.loads(docs["ConfigMap -/vintage-story-config"]["data"]["mods.json"])


def mod_changes(before, after, request):
    old = {pin["id"]: pin for pin in before}
    new = {pin["id"]: pin for pin in after}
    require(len(new) == len(after), "duplicate Vintage Story mod ID")
    changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    if changed:
        print("Changed Vintage Story mods: " + ", ".join(sorted(changed)))
    if request is None:
        expected = os.environ.get("EXPECTED_MODS")
    else:
        lines = re.findall(r"(?im)^Expected mods:[ \t]*(.*)$", request.get("body") or "")
        require(len(lines) <= 1, "use at most one Expected mods line")
        expected = lines[0] if lines else None
        if changed and agent_pr(request):
            require(expected, "declare the requested mod IDs with Expected mods: first, second")
    if expected is not None:
        require({item.strip() for item in expected.split(",")} == changed, "unexpected set of Vintage Story mod IDs")


def check(repo, docs, base):
    if repo == "games":
        require(Path("games").is_dir(), "missing games directory for the ApplicationSet")
        for game in Path("games").glob("*/"):
            require((game / "values.yaml").is_file() and Path("charts", game.name, "Chart.yaml").is_file(),
                    f"missing values or chart for {game}")
        pins = mods(docs)
        require(pins == yaml.safe_load(Path("games/vintage-story/values.yaml").read_text()).get("mods", []),
                "vintage-story-config must contain exactly the requested mods")
        mod_changes(mods(objects(base.read_text())) if base.is_file() else pins, pins, pull_request())
        return
    paths = [path for slug, path in CHARTS.values() if slug == repo]
    require(len(paths) == 1 and Path(paths[0], "Chart.yaml").is_file(), f"check the Argo CD chart path for {repo}")
    if repo == "cert-manager":
        for issuer, server in ISSUERS.items():
            url = docs[f"ClusterIssuer -/{issuer}"]["spec"]["acme"]["server"]
            require(url == f"https://{server}.api.letsencrypt.org/directory", f"wrong ACME server for {issuer}")
        return
    host = {"argocd": ARGO, "dex": DEX, "monitoring": GRAFANA, "cv": "https://tilheini.ch"}[repo]
    ingresses = [obj for obj in docs.values() if obj["kind"] == "Ingress"]
    production = False
    for obj in ingresses:
        issuer = obj["metadata"].get("annotations", {}).get("cert-manager.io/cluster-issuer")
        require(issuer is None or issuer in ISSUERS, "Ingress references an unknown ClusterIssuer")
        if any("https://" + rule.get("host", "") == host for rule in obj["spec"].get("rules", [])):
            require(issuer == "letsencrypt-prod", f"{host} must reference ClusterIssuer letsencrypt-prod")
            production = True
    require(production, f"missing Ingress for {host}")
    if repo == "argocd":
        applications(docs)
        cm = docs["ConfigMap argocd/argocd-cm"]["data"]
        oidc = yaml.safe_load(cm["oidc.config"])
        require(cm["url"] == ARGO and oidc["clientID"] == "argocd" and oidc["issuer"] == DEX,
                "Argo CD sign-in must match the Dex issuer and client")
    elif repo == "monitoring":
        monitoring(docs)
    elif repo == "dex":
        dex(docs)


if __name__ == "__main__":
    repo = sys.argv[1].rstrip("/").split("/")[-1].removesuffix(".git").removeprefix("homeserver-")
    try:
        head = Path(sys.argv[2])
        check(repo, objects(head.read_text()), head.with_name("base.yaml"))
    except KeyError as error:
        sys.exit(f"Integration check failed in {repo}: missing {error}")
    except (ValueError, TypeError, AttributeError, IndexError, yaml.YAMLError, configparser.Error):
        sys.exit(f"Integration check failed in {repo}: invalid rendered configuration")
    print(f"Integration checks passed for {repo}.")
