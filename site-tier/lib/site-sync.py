#!/usr/bin/env python3
"""Site tier: pull alert rules, SMS routing and dashboards from Grafana Cloud, load them
into the site's own LGTM stack through each component's API.

Runs on each site VM from a systemd timer (every 30 s, and at boot). Read-only against Cloud.
  1. Metric alert rules -> site Mimir ruler     POST /prometheus/config/v1/rules/<namespace>
  2. Log alert rules    -> site Loki ruler      POST /loki/api/v1/rules/<namespace>
     SOURCE=grafana (default; new Cloud stacks): Grafana-managed rules from two Cloud folders.
     ALL_FOLDER ("All sites"): rules written once. One comes to this site when its `sites` label
     is `all` or names this site (`sites: site-a`, or a comma list). No `sites` label: the rule
     stays in Cloud. Label `threshold_<site>: <number>` replaces the threshold box for that site
     only (a hyphen in the site name is an underscore in the label name).
     SITE_FOLDER (this site's own folder): every rule in it runs here, and only here. No label
     needed: the folder sets the site. A rule there with the same `rule_key` label as an All
     sites rule replaces it on this site.
     Neither set: every folder the token can read, by label only.
     GET /api/ruler/grafana/api/v1/rules, converted to Prometheus format, one namespace per
     folder. SOURCE=datasource: data source-managed rules, GET
     /api/ruler/<ds uid>/api/v1/rules, taken as they are (stacks created before 09-04-2026 only).
  3. SMS routing -> site Alertmanager (inside Mimir)  POST /api/v1/alerts
     The notification policy branch matching site=<SITE> and tier=site, with its contact points,
     from GET /api/alertmanager/grafana/config/api/v1/alerts.
  4. Dashboards -> site Grafana   every dashboard in SITE_FOLDER, plus every dashboard tagged
     `sites-all` (or `site-<SITE>`) in any folder the token can read,
     GET /api/dashboards/uid/<uid>, written to /var/lib/grafana/dashboards/cloud/, which Grafana
     loads into the "From Cloud" folder. They stay Cloud-owned: one edited on site is put back to
     the Cloud version on the next pull. The "Local" folder is the site admin's own and is never
     read or written here.
Each part is checked before anything changes: every rule query is run once against the site's own
Mimir or Loki (a query that does not parse refuses the whole part), Mimir refuses an Alertmanager
config it cannot load, a dashboard that uses a data source the site does not have is refused. If
Cloud is unreachable or a part is refused, the site keeps running on what it has. Cloud wins on
every successful sync: anything changed on site is put back to the Cloud version.

Config (/etc/site-sync/env): GRAFANA_URL, SITE, ALL_FOLDER and SITE_FOLDER (folder uids), PROM_DS,
LOKI_DS. NAMESPACES for SOURCE=datasource.
Token: /etc/site-sync/token, a Grafana service account token, read-only (rules, notifications,
dashboards). Its folder scope is the limit of what a site can read.
Python 3 standard library plus PyYAML (Debian: python3-yaml)."""
import json, os, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
import yaml

ENV = os.environ
GRAFANA = ENV["GRAFANA_URL"].rstrip("/")
SITE = ENV["SITE"]
SOURCE = ENV.get("SOURCE", "grafana")
NAMESPACES = [n.strip() for n in ENV.get("NAMESPACES", "").split(",") if n.strip()]
ALL_FOLDER, SITE_FOLDER = ENV.get("ALL_FOLDER", "").strip(), ENV.get("SITE_FOLDER", "").strip()
PROM_DS, LOKI_DS = ENV.get("PROM_DS", "grafanacloud-prom"), ENV.get("LOKI_DS", "grafanacloud-logs")
SITE_DS = {PROM_DS, LOKI_DS, ENV.get("TEMPO_DS", "grafanacloud-traces"), "site-alertmanager",
           "-- Grafana --", "grafana", "-- Mixed --", "-- Dashboard --"}
TOKEN = open(ENV.get("TOKEN_FILE", "/etc/site-sync/token")).read().strip()
MIMIR = ENV.get("MIMIR_URL", "http://127.0.0.1:9009")
LOKI = ENV.get("LOKI_URL", "http://127.0.0.1:3100")
DASH_DIR = ENV.get("DASH_DIR", "/var/lib/grafana/dashboards/cloud")
LOCAL_GRAFANA = ENV.get("LOCAL_GRAFANA", "http://127.0.0.1:3000")
STATUS = ENV.get("STATUS_DIR", "/var/lib/site-sync")
DASH_TAGS = ["sites-all", "site-" + SITE]
OWN = "threshold_" + SITE.replace("-", "_")   # this site's own number, a label on the rule
SITE_LABELS = {"site": SITE, "tier": "site"}


def http(url, method="GET", body=None, headers=None, ok404=False):
    h = dict(headers or {})
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else body.encode()
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404 and ok404:
            return None
        raise ValueError("%s %s: HTTP %d %s" % (method, url.split("?")[0], e.code, e.read()[:300].decode("utf-8", "replace")))


def cloud(path):
    out = http(GRAFANA + path, headers={"Authorization": "Bearer " + TOKEN}, ok404=True)
    return json.loads(out or b"{}")   # the ruler answers 404 when a data source has no rules


OPS = {"gt": ">", "lt": "<", "gte": ">=", "lte": "<=", "eq": "==", "ne": "!="}
REDUCERS = {"last", "max", "min", "mean", "sum"}   # a no-op on an instant query, so safe to drop


def convert(rule):
    """One Grafana-managed rule -> (data source uid, Prometheus-format rule). Raises on shapes the
    site cannot evaluate the same way, so a rule is never half-converted."""
    ga = rule["grafana_alert"]
    nodes = {d["refId"]: d for d in ga["data"]}
    queries = [d for d in ga["data"] if d["datasourceUid"] != "__expr__"]
    if len(queries) != 1:
        raise ValueError("%s: needs exactly one query" % ga["title"])
    q = queries[0]
    expr = q["model"]["expr"]
    if q["model"].get("range") and not q["model"].get("instant") and q["datasourceUid"] == PROM_DS:
        raise ValueError("%s: use an instant query" % ga["title"])
    cond = nodes[ga["condition"]]["model"]
    kind = cond.get("type")
    own = (rule.get("labels") or {}).get(OWN)

    def is_import(m):   # rules brought in by the Prometheus import: the query itself is the condition
        return m.get("type") == "math" and m.get("expression", "").startswith("is_number($%s)" % q["refId"])

    if is_import(cond) or (kind == "threshold" and is_import(nodes[cond["expression"]]["model"])):
        if own is not None:
            raise ValueError("%s: %s needs a rule with a threshold box" % (ga["title"], OWN))
    elif kind == "threshold":
        src = cond["expression"]
        if src != q["refId"]:
            red = nodes[src]["model"]
            if red.get("type") != "reduce" or red.get("reducer") not in REDUCERS or red.get("expression") != q["refId"]:
                raise ValueError("%s: only query -> reduce -> threshold runs on site" % ga["title"])
        ev = cond["conditions"][0]["evaluator"]
        if ev["type"] not in OPS:
            raise ValueError("%s: threshold type %s not supported" % (ga["title"], ev["type"]))
        value = ev["params"][0]
        if own is not None:
            try:
                value = float(own)
            except ValueError:
                raise ValueError("%s: label %s is not a number: %r" % (ga["title"], OWN, own))
        expr = "(%s) %s %g" % (expr, OPS[ev["type"]], value)
    else:
        raise ValueError("%s: condition type %s not supported" % (ga["title"], kind))
    labels = {k: v for k, v in (rule.get("labels") or {}).items()
              if not k.startswith("__") and k not in ("sites", "rule_key") and not k.startswith("threshold_")}
    out = {"alert": ga["title"], "expr": expr, "labels": labels, "annotations": rule.get("annotations") or {}}
    if rule.get("for") and rule["for"] != "0s":
        out["for"] = rule["for"]
    return q["datasourceUid"], out


_cache = {}


def targets(rule):
    """The sites a rule is for, from its `sites` label: {"all"}, {"site-a", ...}, or empty (Cloud only)."""
    return {x.strip().lower() for x in ((rule.get("labels") or {}).get("sites") or "").split(",") if x.strip()}


def own(folder, rule):
    """True if the rule is this site's own: it sits in the site's folder, or its label names the site."""
    return bool(SITE_FOLDER and folder == SITE_FOLDER) or SITE in targets(rule)


def for_this_site(pairs):
    """From [(folder uid, rule)]: every rule in this site's folder, plus the rules elsewhere whose
    `sites` label is all or names this site. Where several share a `rule_key`, the site's own
    replace the `sites: all` one."""
    def key(r):
        return (r.get("labels") or {}).get("rule_key")
    mine = [(f, r) for f, r in pairs if (own(f, r) or "all" in targets(r)) and not r["grafana_alert"].get("is_paused")]
    named = {key(r) for f, r in mine if own(f, r)} - {None, ""}
    return [r for f, r in mine if own(f, r) or key(r) not in named]


def cloud_groups():
    """[(folder uid, group)] for the Grafana-managed rule groups in the All sites folder and this
    site's folder; with neither set, every group the token can read."""
    out = []
    for groups in cloud("/api/ruler/grafana/api/v1/rules").values():
        for g in groups:
            if g.get("rules"):
                uid = g["rules"][0]["grafana_alert"]["namespace_uid"]
                if not (ALL_FOLDER or SITE_FOLDER) or uid in (ALL_FOLDER, SITE_FOLDER):
                    out.append((uid, g))
    return out


def wanted_rules(ds):
    """{namespace: [groups]} that Cloud says this site's ruler for ds should hold."""
    if SOURCE == "datasource":
        every = cloud("/api/ruler/%s/api/v1/rules" % ds)
        return {ns: every.get(ns, []) for ns in NAMESPACES}
    if not _cache:
        every = cloud_groups()
        keep = {id(r) for r in for_this_site([(uid, r) for uid, g in every for r in g["rules"]])}
        for uid, g in every:
            for r in g["rules"]:
                if id(r) not in keep:
                    continue
                dsu, pr = convert(r)
                grp = _cache.setdefault(dsu, {}).setdefault(uid, [])
                if not grp or grp[-1]["name"] != g["name"]:
                    grp.append({"name": g["name"], "interval": g.get("interval", "1m"), "rules": []})
                grp[-1]["rules"].append(pr)
        _cache["done"] = True
    return dict(_cache.get(ds, {}))


def norm_group(g):
    """A rule group the way the site ruler stores it, so Cloud and site compare like for like."""
    out = {"name": g["name"], "interval": g.get("interval") or "1m", "rules": []}
    for r in g.get("rules") or []:
        labels = dict(SITE_LABELS)
        labels.update(r.get("labels") or {})
        nr = {"alert": r["alert"], "expr": r["expr"], "labels": labels}
        if r.get("annotations"):
            nr["annotations"] = r["annotations"]
        if r.get("for") and r["for"] not in ("0s", "0"):
            nr["for"] = r["for"]
        out["rules"].append(nr)
    return out


def sync_ruler(base, query, ds):
    """Make the site ruler at base hold exactly Cloud's rules for ds. Returns True if it changed."""
    want = {ns: [norm_group(g) for g in groups] for ns, groups in wanted_rules(ds).items()}
    # check first: every query must parse on the site's own store, or nothing is changed
    for ns, groups in want.items():
        for g in groups:
            for r in g["rules"]:
                try:
                    http(query + "?" + urllib.parse.urlencode({"query": r["expr"]}))
                except ValueError as e:
                    raise ValueError("refused, nothing changed: rule %r: %s" % (r["alert"], e))
    have_raw = http(base + "/rules", ok404=True)
    have = yaml.safe_load(have_raw) if have_raw else {}
    have = {ns: [norm_group(g) for g in gs] for ns, gs in (have or {}).items()}
    changed = False
    for ns, groups in want.items():
        for g in groups:
            cur = next((x for x in have.get(ns, []) if x["name"] == g["name"]), None)
            if cur != g:
                http(base + "/rules/" + urllib.parse.quote(ns, safe=""), "POST", yaml.safe_dump(g, sort_keys=True),
                     {"Content-Type": "application/yaml"})
                changed = True
    for ns, groups in have.items():   # anything on site that Cloud does not have goes
        names = {g["name"] for g in want.get(ns, [])}
        for g in groups:
            if g["name"] not in names:
                http(base + "/rules/%s/%s" % (urllib.parse.quote(ns, safe=""), urllib.parse.quote(g["name"], safe="")), "DELETE")
                changed = True
    return changed


def am_config(cfg):
    """Turn the site's branch of the Cloud notification policy tree into an Alertmanager config."""
    amc = cfg["alertmanager_config"]

    def find(route):
        m = {(k, v) for k, op, v in route.get("object_matchers") or [] if op == "="}
        if ("site", SITE) in m and ("tier", "site") in m:
            return route
        for r in route.get("routes") or []:
            hit = find(r)
            if hit:
                return hit

    branch = find(amc["route"])
    if not branch:
        raise ValueError("no policy for site=%s tier=site" % SITE)
    used = set()

    def conv(r, root=False):
        out = {k: r[k] for k in ("group_by", "group_wait", "group_interval", "repeat_interval", "continue") if k in r}
        if r.get("receiver"):
            out["receiver"] = r["receiver"]
            used.add(r["receiver"])
        if not root:
            out["matchers"] = ['%s%s"%s"' % (k, op, v) for k, op, v in r.get("object_matchers") or []]
        if r.get("routes"):
            out["routes"] = [conv(c) for c in r["routes"]]
        return out

    route = conv(branch, root=True)
    route.setdefault("group_by", ["alertname", "site"])
    receivers = []
    for rc in amc["receivers"]:
        if rc["name"] not in used:
            continue
        hooks = []
        for g in rc.get("grafana_managed_receiver_configs") or []:
            if g["type"] != "webhook":
                raise ValueError("contact point %s: only webhook integrations run on site" % rc["name"])
            s = g.get("settings") or {}
            hooks.append({"url": s["url"], "send_resolved": not g.get("disableResolveMessage", False),
                          "max_alerts": int(s.get("maxAlerts") or 0)})
        receivers.append({"name": rc["name"], "webhook_configs": hooks})
    return {"route": route, "receivers": receivers}


def sync_alertmanager():
    want = am_config(cloud("/api/alertmanager/grafana/config/api/v1/alerts"))
    have_raw = http(MIMIR + "/api/v1/alerts", ok404=True)
    have = yaml.safe_load(yaml.safe_load(have_raw).get("alertmanager_config") or "{}") if have_raw else None
    if have == want:
        return False
    body = {"alertmanager_config": yaml.safe_dump(want, sort_keys=True), "template_files": {}}
    http(MIMIR + "/api/v1/alerts", "POST", yaml.safe_dump(body), {"Content-Type": "application/yaml"})  # Mimir refuses a bad config
    return True


def ds_uids(node, out):
    if isinstance(node, dict):
        ds = node.get("datasource")
        if isinstance(ds, dict) and ds.get("uid"):
            out.add(ds["uid"])
        elif isinstance(ds, str):
            out.add(ds)
        for v in node.values():
            ds_uids(v, out)
    elif isinstance(node, list):
        for v in node:
            ds_uids(v, out)
    return out


def edited_on_site(uid, want):
    """True if the site Grafana's copy of a From Cloud dashboard differs from the Cloud version
    (the site admin saved a change). Read as the anonymous viewer, no credentials."""
    try:
        out = http(LOCAL_GRAFANA + "/api/dashboards/uid/" + uid, ok404=True)
    except (ValueError, OSError):
        return False   # site Grafana down or starting: nothing to compare yet
    if not out:
        return False
    plain = lambda d: {k: v for k, v in d.items() if k not in ("id", "version")}
    return plain(json.loads(out).get("dashboard") or {}) != plain(want)


def sync_dashboards():
    os.makedirs(DASH_DIR, exist_ok=True)
    found = {}
    # one search per tag (several tags in one search mean "all of them"), one for the site's folder
    searches = [[("tag", tag)] for tag in DASH_TAGS] + ([[("folderUIDs", SITE_FOLDER)]] if SITE_FOLDER else [])
    for s in searches:
        got = cloud("/api/search?" + urllib.parse.urlencode([("type", "dash-db"), ("limit", 500)] + s))
        if not isinstance(got, list):
            raise ValueError("dashboard search %s failed" % s[0][1])
        found.update({h["uid"]: h for h in got})
    hits = list(found.values())
    changed, keep, refused = False, set(), []
    for h in hits:
        d = cloud("/api/dashboards/uid/" + h["uid"]).get("dashboard")
        name = h["uid"] + ".json"
        keep.add(name)
        bad = {u for u in ds_uids(d, set()) if u not in SITE_DS and not u.startswith("$")}
        if not d or bad:
            refused.append("%s (data sources not on site: %s)" % (h.get("title"), ", ".join(sorted(bad))))
            continue   # the site keeps the last good copy of this one
        d.pop("id", None)
        d["editable"] = False
        body = json.dumps(d, indent=1, sort_keys=True)
        path = os.path.join(DASH_DIR, name)
        old = open(path).read() if os.path.exists(path) else None
        if old is not None and old.rstrip("\n") == body and edited_on_site(h["uid"], d):
            # Grafana reloads a provisioned dashboard only when its file changes: flip the trailing newline
            body = body if old.endswith("\n") else body + "\n"
            print("dashboard %s edited on site: put back to the Cloud version" % h["uid"], flush=True)
            old = None
        if old is None or old.rstrip("\n") != body.rstrip("\n"):
            with open(path + ".tmp", "w") as f:
                f.write(body)
            os.replace(path + ".tmp", path)
            changed = True
    for n in set(os.listdir(DASH_DIR)) - keep:
        if n.endswith(".json"):
            os.remove(os.path.join(DASH_DIR, n))
            changed = True
    if refused:
        raise ValueError("refused: " + "; ".join(refused))
    return changed


def main():
    os.makedirs(STATUS, exist_ok=True)
    result, ok = {}, True
    parts = [
        ("mimir_rules", lambda: sync_ruler(MIMIR + "/prometheus/config/v1", MIMIR + "/prometheus/api/v1/query", PROM_DS)),
        ("loki_rules", lambda: sync_ruler(LOKI + "/loki/api/v1", LOKI + "/loki/api/v1/query", LOKI_DS)),
        ("alertmanager", sync_alertmanager),
        ("dashboards", sync_dashboards),
    ]
    for name, run in parts:
        t0 = time.time()
        try:
            result[name] = {"ok": True, "changed": run(), "ms": int((time.time() - t0) * 1000)}
        except Exception as e:   # keep what the site has; Cloud unreachable lands here
            ok = False
            result[name] = {"ok": False, "error": str(e)[:300]}
    result["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(json.dumps(result), flush=True)
    with open(os.path.join(STATUS, "status.json"), "w") as f:
        json.dump(result, f)
    # textfile metrics, read by Alloy's node exporter and sent to the site Mimir and to Cloud
    lines = ['site_sync_ok{part="%s"} %d' % (n, 1 if result[n]["ok"] else 0) for n, _ in parts]
    if ok:
        lines.append("site_sync_last_success_timestamp_seconds %d" % time.time())
    else:
        try:
            lines += [l.strip() for l in open(os.path.join(STATUS, "site_sync.prom")) if l.startswith("site_sync_last_success")]
        except OSError:
            pass
    with open(os.path.join(STATUS, "site_sync.prom.tmp"), "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(os.path.join(STATUS, "site_sync.prom.tmp"), os.path.join(STATUS, "site_sync.prom"))
    if ok and os.path.exists("/run/alloy-offline/active"):   # WAN is back: Alloy returns to Fleet Management
        subprocess.run(["systemctl", "restart", "alloy"])
        print("alloy restarted into Fleet Management mode", flush=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
