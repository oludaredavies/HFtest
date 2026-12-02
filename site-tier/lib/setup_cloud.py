#!/usr/bin/env python3
"""Grafana Cloud side of the site tier test kit. Run by setup-cloud.sh.

  setup-cloud.sh                      ask for stack URL, token, site name, SMS number, site admin; create everything
  setup-cloud.sh --site b --threshold 80   the same for another site, with its own number on the shared disk rule
  setup-cloud.sh --remove             delete what this script created for the site in site.env

Folders, and write once. One parent folder ("Site tier") holds:
  All sites     created once: the rules every site runs (label `sites: all`), the shared dashboard
                (tag `sites-all`).
  <Site>        one folder per site, created empty when the site is added. Every rule and dashboard
                put in it runs on that site only; no label needed.
Also created once: one Fleet Management pipeline. Per site: a contact point and a notification policy
branch (the SMS numbers), a read-only role scoped to All sites and the site's own folder, a service
account and token, an Alloy access policy and token. A second site adds no rules, dashboards or
pipelines. --remove deletes the site's folder only if it is empty; otherwise it says what is in it.

Needs ONE Grafana Cloud access policy token (TEST-GUIDE.md lists the scopes), read from the
SITE_KIT_TOKEN environment variable or asked for, hidden. Everything is created idempotently with fixed
names and uids, so a rerun changes nothing that already exists. Writes site.env and site.secrets
(chmod 600) next to setup-cloud.sh. Python 3.8+ standard library only."""
import argparse, base64, datetime, getpass, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_FILE, SECRETS_FILE = os.path.join(KIT, "site.env"), os.path.join(KIT, "site.secrets")
GCOM = "https://grafana.com/api"
PROM_DS, LOKI_DS = "grafanacloud-prom", "grafanacloud-logs"
NOPROV = {"X-Disable-Provenance": "true"}   # so every object stays editable in the Cloud UI
TOKEN_DAYS = int(os.environ.get("TOKEN_DAYS", "30"))
SETUP_SA = "site-tier-setup"
PARENT, PARENT_TITLE = "site-tier", "Site tier"
ALL, ALL_TITLE = "site-tier-all", "All sites"
PIPELINE = "site_tier"
GROUP = "site-tier-kit"   # the attribute every kit collector carries (config/config.alloy)
RULE_GROUP = "site-tier"
WAN_RULE, DISK_RULE, BOARD = "st-wan-down", "st-disk", "st-overview"
WAN_TITLE, DISK_TITLE, BOARD_TITLE = "Site cannot reach Grafana Cloud", "Site VM disk used above threshold", "Site tier: overview"


def say(msg):
    print(msg, flush=True)


class Api:
    def __init__(self, base, auth):
        self.base, self.auth = base.rstrip("/"), auth

    def __call__(self, method, path, body=None, headers=None, ok404=False):
        h = {"Authorization": self.auth, "Content-Type": "application/json", "Accept": "application/json"}
        h.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(4):
            req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    t = r.read()
                    return json.loads(t) if t.strip() else {}
            except urllib.error.HTTPError as e:
                text = e.read()[:400].decode("utf-8", "replace")
                if e.code == 404 and ok404:
                    return None
                if e.code >= 500 and attempt < 3:
                    time.sleep(2 + 2 * attempt)
                    continue
                raise SystemExit("%s %s failed: HTTP %d %s" % (method, path.split("?")[0], e.code, text))
            except urllib.error.URLError as e:
                if attempt < 3:
                    time.sleep(2 + 2 * attempt)
                    continue
                raise SystemExit("%s %s failed: %s" % (method, self.base + path.split("?")[0], e.reason))


def read_env(path):
    out = {}
    if os.path.exists(path):
        for line in open(path):
            if "=" in line and not line.startswith("#"):
                k, v = line.rstrip("\n").split("=", 1)
                out[k] = v
    return out


def ask(prompt, default=None, secret=False):
    if not sys.stdin.isatty():
        if default is not None:
            return default
        raise SystemExit("%s: not given and no terminal to ask on" % prompt)
    q = "%s%s: " % (prompt, " [%s]" % default if default else "")
    v = (getpass.getpass(q) if secret else input(q)).strip()
    return v or default


class Setup:
    def __init__(self, stack_url, token, site):
        self.site = site
        self.slug = urllib.parse.urlparse(stack_url if "://" in stack_url else "https://" + stack_url).hostname.split(".")[0]
        self.gcom = Api(GCOM, "Bearer " + token)
        self.token = token
        s = self.gcom("GET", "/instances/" + self.slug)
        self.stack = s
        self.region = s["regionSlug"]
        self.fm = Api(s["agentManagementInstanceUrl"],
                      "Basic " + base64.b64encode(("%s:%s" % (s["agentManagementInstanceId"], token)).encode()).decode())
        self.g = None
        self.setup_sa = None
        self.own = "threshold_" + site.replace("-", "_")   # label names take no hyphen
        self.uid = {"cp": "st-%s-sms" % site, "folder": "st-site-" + site, "role": "st-sync-" + site}
        self.names = {"cp": "Site tier: %s SMS" % site, "sa": "site-tier-sync-" + site, "policy": "site-tier-alloy-" + site,
                      "folder": site[0].upper() + site[1:]}

    # -- a short-lived Admin service account in the stack, for the Grafana side ---------------------
    def open_stack(self):
        base = "/instances/%s/api/serviceaccounts" % self.slug
        hit = self.gcom("GET", base + "/search?query=" + SETUP_SA).get("serviceAccounts", [])
        sa = next((x for x in hit if x["name"] == SETUP_SA), None) or self.gcom("POST", base, {"name": SETUP_SA, "role": "Admin"})
        tok = self.gcom("POST", "%s/%d/tokens" % (base, sa["id"]), {"name": "setup-%d" % time.time(), "secondsToLive": 3600})
        self.setup_sa = sa["id"]
        self.g = Api(self.stack["url"], "Bearer " + tok["key"])

    def close_stack(self):
        if self.setup_sa:
            self.gcom("DELETE", "/instances/%s/api/serviceaccounts/%d" % (self.slug, self.setup_sa), ok404=True)
            self.setup_sa = None

    # -- Grafana objects -------------------------------------------------------------------------
    def folder(self, uid, title, parent=None):
        if self.g("GET", "/api/folders/" + uid, ok404=True):
            return "kept"
        body = {"uid": uid, "title": title}
        if parent:
            body["parentUid"] = parent
        self.g("POST", "/api/folders", body)
        return "created"

    def holds(self, uid):
        """What a folder holds: (rule uids, dashboard uids, subfolder titles)."""
        rules = [r["uid"] for r in self.g("GET", "/api/v1/provisioning/alert-rules") if r.get("folderUID") == uid]
        boards = [h["uid"] for h in self.g("GET", "/api/search?type=dash-db&limit=1000&folderUIDs=" + uid)]
        subs = [f["title"] for f in self.g("GET", "/api/folders?limit=1000&parentUid=" + uid)]
        return rules, boards, subs

    def drop_folder(self, uid, title, own_rules=(), own_boards=()):
        """Delete the folder if it holds nothing but what this kit put there. Otherwise keep it and say
        why. Returns False when it was kept."""
        if not self.g("GET", "/api/folders/" + uid, ok404=True):
            return True
        rules, boards, subs = self.holds(uid)
        extra_r, extra_b = [r for r in rules if r not in own_rules], [b for b in boards if b not in own_boards]
        if extra_r or extra_b or subs:
            what = ", ".join(x for x in ("%d rule(s)" % len(extra_r) if extra_r else "", "%d dashboard(s)" % len(extra_b) if extra_b else "",
                                         "%d folder(s)" % len(subs) if subs else "") if x)
            say("  kept folder %s: not empty, it holds %s. Move or delete them in Grafana Cloud, then rerun --remove" % (title, what))
            return False
        self.g("DELETE", "/api/folders/%s?forceDeleteRules=true" % uid)
        say("  deleted folder %s%s" % (title, " (it was empty)" if not rules and not boards else " with the kit's rules and dashboard"))
        return True

    def rule(self, uid, title, expr, op, value, summary, for_="30s"):
        """One rule for every site, in All sites: `sites: all`. Each site runs it on its own data."""
        folder, group = ALL, RULE_GROUP
        if self.g("GET", "/api/v1/provisioning/alert-rules/" + uid, ok404=True):
            return "kept"
        body = {"uid": uid, "title": title, "ruleGroup": group, "folderUID": folder, "condition": "C", "for": for_,
                "noDataState": "OK", "execErrState": "Error", "labels": {"severity": "critical", "sites": "all"},
                "annotations": {"summary": summary},
                "data": [
                    {"refId": "A", "datasourceUid": PROM_DS, "relativeTimeRange": {"from": 600, "to": 0},
                     "model": {"refId": "A", "expr": expr, "instant": True, "range": False}},
                    {"refId": "B", "datasourceUid": "__expr__",
                     "model": {"refId": "B", "type": "reduce", "expression": "A", "reducer": "last"}},
                    {"refId": "C", "datasourceUid": "__expr__",
                     "model": {"refId": "C", "type": "threshold", "expression": "B",
                               "conditions": [{"evaluator": {"type": op, "params": [value]}}]}}]}
        self.g("POST", "/api/v1/provisioning/alert-rules", body, NOPROV)
        path = "/api/v1/provisioning/folder/%s/rule-groups/%s" % (folder, urllib.parse.quote(group))
        grp = self.g("GET", path)
        if grp.get("interval") != 30:
            grp["interval"] = 30
            self.g("PUT", path, grp, NOPROV)
        return "created"

    def own_threshold(self, value):
        """This site's own number on the shared disk rule: label threshold_<site>. None removes it."""
        r = self.g("GET", "/api/v1/provisioning/alert-rules/" + DISK_RULE, ok404=True)
        if not r:
            return "no rule"
        labels = dict(r.get("labels") or {})
        want = None if value is None else "%g" % value
        if labels.get(self.own) == want:
            return "kept"
        if want is None:
            labels.pop(self.own)
        else:
            labels[self.own] = want
        r["labels"] = labels
        self.g("PUT", "/api/v1/provisioning/alert-rules/" + DISK_RULE, r, NOPROV)
        return "removed" if want is None else "set to %s" % want

    def contact_point(self, numbers):
        url = "http://127.0.0.1:9095/alert?to=" + urllib.parse.quote(",".join(numbers), safe=",")
        body = {"uid": self.uid["cp"], "name": self.names["cp"], "type": "webhook",
                "settings": {"url": url, "httpMethod": "POST"}, "disableResolveMessage": False}
        have = {c["uid"]: c for c in self.g("GET", "/api/v1/provisioning/contact-points")}
        if self.uid["cp"] not in have:
            self.g("POST", "/api/v1/provisioning/contact-points", body, NOPROV)
            return "created"
        if have[self.uid["cp"]].get("settings", {}).get("url") != url:
            self.g("PUT", "/api/v1/provisioning/contact-points/" + self.uid["cp"], body, NOPROV)
            return "updated"
        return "kept"

    def match(self):
        return [["site", "=", self.site], ["tier", "=", "site"]]

    def policy_branch(self, remove=False):
        tree = self.g("GET", "/api/v1/provisioning/policies")
        routes = tree.get("routes") or []
        keep = [r for r in routes if r.get("object_matchers") != self.match()]
        if not remove:
            keep.insert(0, {"object_matchers": self.match(), "receiver": self.names["cp"], "group_by": ["alertname", "site"],
                            "group_wait": "10s", "group_interval": "1m", "repeat_interval": "4h"})
        if keep == routes:
            return "kept"
        tree["routes"] = keep
        self.g("PUT", "/api/v1/provisioning/policies", tree, NOPROV)
        return "removed" if remove else ("updated" if len(keep) == len(routes) else "created")

    def dashboard(self):
        if self.g("GET", "/api/dashboards/uid/" + BOARD, ok404=True):
            return "kept"
        self.g("POST", "/api/dashboards/db", {"dashboard": board(), "folderUid": ALL,
                                              "overwrite": False, "message": "site tier test kit"})
        return "created"

    def sync_account(self):
        """Read-only service account for this site's site-sync. Its role reads two folders, All sites
        and the site's own (rules and dashboards), the notification config, and queries the two Cloud
        data sources (test.sh uses those to check Cloud caught up). Another site's folder: no access.
        Returns (status, id)."""
        role = self.uid["role"]
        perms = [{"action": "alert.notifications:read"}, {"action": "alert.notifications.config-history:read"},
                 {"action": "datasources:query", "scope": "datasources:uid:" + PROM_DS},
                 {"action": "datasources:query", "scope": "datasources:uid:" + LOKI_DS}]
        for f in (ALL, self.uid["folder"]):
            perms += [{"action": a, "scope": "folders:uid:" + f} for a in ("alert.rules:read", "folders:read", "dashboards:read")]
        hit = self.g("GET", "/api/serviceaccounts/search?query=" + self.names["sa"]).get("serviceAccounts", [])
        sa = next((x for x in hit if x["name"] == self.names["sa"]), None)
        status = "kept" if sa else "created"
        role_ok = True
        try:
            if not self.g("GET", "/api/access-control/roles/" + role, ok404=True):
                self.g("POST", "/api/access-control/roles", {"uid": role, "name": "custom:site-tier-sync-" + self.site,
                       "displayName": "Site tier sync, %s (read only)" % self.site, "version": 1, "permissions": perms})
        except SystemExit as e:
            role_ok = False
            say("  custom roles not available on this stack (%s): site-sync gets the Viewer role instead" % str(e)[:120])
        if not sa:
            sa = self.g("POST", "/api/serviceaccounts", {"name": self.names["sa"], "role": "None" if role_ok else "Viewer"})
        if role_ok:
            self.g("POST", "/api/access-control/users/%d/roles" % sa["id"], {"roleUid": role, "global": False})
        return status, sa["id"]

    def other_sites(self):
        """Other sites still set up on this stack, from their sync service accounts."""
        hit = self.g("GET", "/api/serviceaccounts/search?perpage=1000&query=site-tier-sync-").get("serviceAccounts", [])
        return sorted(x["name"][len("site-tier-sync-"):] for x in hit
                      if x["name"].startswith("site-tier-sync-") and x["name"] != self.names["sa"])

    def sync_token(self, sa_id):
        t = self.g("POST", "/api/serviceaccounts/%d/tokens" % sa_id,
                   {"name": "site-%s" % time.strftime("%Y%m%d-%H%M%S"), "secondsToLive": TOKEN_DAYS * 86400})
        return t["key"]

    # -- Cloud access policy for Alloy --------------------------------------------------------------
    def alloy_policy(self):
        q = "/v1/accesspolicies?region=%s&name=%s" % (self.region, self.names["policy"])
        items = self.gcom("GET", q).get("items", [])
        if items:
            return "kept", items[0]["id"]
        p = self.gcom("POST", "/v1/accesspolicies?region=" + self.region, {
            "name": self.names["policy"], "displayName": "Site tier Alloy, %s" % self.site,
            "scopes": ["metrics:write", "logs:write", "traces:write", "fleet-management:read"],
            "realms": [{"type": "stack", "identifier": str(self.stack["id"]), "labelPolicies": []}]})
        return "created", p["id"]

    def alloy_token(self, pid):
        exp = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=TOKEN_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t = self.gcom("POST", "/v1/tokens?region=" + self.region,
                      {"accessPolicyId": pid, "name": "%s-%s" % (self.names["policy"], time.strftime("%Y%m%d-%H%M%S")), "expiresAt": exp})
        return t["token"], exp

    # -- Fleet Management pipeline --------------------------------------------------------------------
    def pipeline(self):
        """One pipeline for every site tier VM; the site label comes from each collector's own attribute."""
        have = {p["name"]: p for p in self.fm("POST", "/pipeline.v1.PipelineService/ListPipelines", {}).get("pipelines", [])}
        body = {"name": PIPELINE, "contents": open(os.path.join(KIT, "config", "pipeline.alloy")).read(),
                "matchers": ['group="%s"' % GROUP, 'role="site-tier"'], "enabled": True}
        cur = have.get(PIPELINE)
        same = lambda a, b: "".join(a.split()) == "".join(b.split())   # Fleet reformats the text
        if cur and same(cur.get("contents", ""), body["contents"]) and sorted(cur.get("matchers") or []) == body["matchers"]:
            return "kept"
        if cur:
            self.fm("POST", "/pipeline.v1.PipelineService/UpdatePipeline", {"pipeline": dict(cur, **body)})
            return "updated"
        self.fm("POST", "/pipeline.v1.PipelineService/CreatePipeline", {"pipeline": body})
        return "created"


def board():
    """Sample dashboard, one for every site (tag sites-all). No site in the queries: a site Grafana shows
    its own site, Cloud shows every site side by side. Uses the Cloud data source uids; the site Grafana
    has its own Mimir and Loki under the same uids, so it runs there unchanged."""
    P, L = {"type": "prometheus", "uid": PROM_DS}, {"type": "loki", "uid": LOKI_DS}
    big = {"text": {"valueSize": 40, "titleSize": 16}, "colorMode": "background", "graphMode": "none", "textMode": "value_and_name",
           "reduceOptions": {"calcs": ["lastNotNull"]}}
    vm = 'role="site-tier"'

    def stat(i, x, title, expr, unit=None, mappings=None, steps=None):
        d = {"unit": unit or "none"}
        if mappings:
            d["mappings"] = mappings
        if steps:
            d["thresholds"] = {"mode": "absolute", "steps": steps}
        return {"id": i, "type": "stat", "title": title, "datasource": P, "gridPos": {"x": x, "y": 0, "w": 6, "h": 5},
                "targets": [{"refId": "A", "datasource": P, "expr": expr, "instant": True, "legendFormat": "{{site}}"}],
                "fieldConfig": {"defaults": d, "overrides": []}, "options": big}

    return {"uid": BOARD, "title": BOARD_TITLE, "tags": ["site-tier", "sites-all"], "refresh": "10s",
            "time": {"from": "now-30m", "to": "now"}, "schemaVersion": 39, "panels": [
        stat(1, 0, "Link to Grafana Cloud", "max by (site) (site_sync_ok)",
             mappings=[{"type": "value", "options": {"0": {"text": "DOWN", "color": "red"}, "1": {"text": "UP", "color": "green"}}}]),
        stat(2, 6, "Last config pull from Cloud", "time() - max by (site) (site_sync_last_success_timestamp_seconds)", unit="s",
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": 300}, {"color": "red", "value": 1800}]),
        stat(3, 12, "Disk used", 'max by (site) (100 * (1 - node_filesystem_avail_bytes{%s, mountpoint="/"} / node_filesystem_size_bytes{%s, mountpoint="/"}))' % (vm, vm),
             unit="percent", steps=[{"color": "green", "value": None}, {"color": "orange", "value": 80}, {"color": "red", "value": 90}]),
        stat(4, 18, "Memory used", "max by (site) (100 * (1 - node_memory_MemAvailable_bytes{%s} / node_memory_MemTotal_bytes{%s}))" % (vm, vm),
             unit="percent", steps=[{"color": "green", "value": None}, {"color": "orange", "value": 80}, {"color": "red", "value": 90}]),
        {"id": 5, "type": "timeseries", "title": "CPU busy", "datasource": P, "gridPos": {"x": 0, "y": 5, "w": 24, "h": 7},
         "targets": [{"refId": "A", "datasource": P, "legendFormat": "{{site}} {{instance}}",
                      "expr": '100 * (1 - avg by (site, instance) (rate(node_cpu_seconds_total{%s, mode="idle"}[1m])))' % vm}],
         "fieldConfig": {"defaults": {"unit": "percent", "min": 0, "max": 100}, "overrides": []},
         "options": {"legend": {"displayMode": "list", "placement": "bottom", "fontSize": 14}}},
        {"id": 6, "type": "logs", "title": "Site VM log (systemd journal)", "datasource": L, "gridPos": {"x": 0, "y": 12, "w": 24, "h": 10},
         "targets": [{"refId": "A", "datasource": L, "expr": '{job="site/journal"}'}]}]}


def write_files(env, secrets):
    with open(ENV_FILE, "w") as f:
        f.write("# Written by setup-cloud.sh %s. No secrets here; tokens are in site.secrets.\n" % time.strftime("%d-%m-%Y %H:%M"))
        for k, v in env.items():
            f.write("%s=%s\n" % (k, v))
    if secrets:
        fd = os.open(SECRETS_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            for k, v in secrets.items():
                f.write("%s=%s\n" % (k, v))
        os.chmod(SECRETS_FILE, 0o600)


def site_admin(a):
    """The site Grafana's one local admin. Username and password go in site.secrets only; a generated
    password is printed once, here."""
    user = a.admin_user or os.environ.get("GRAFANA_ADMIN_USER") or ask("Site Grafana admin username", "admin")
    if not re.match(r"^[A-Za-z0-9._-]{1,40}$", user):
        raise SystemExit("admin username: letters, digits, . _ - only")
    pw = os.environ.get("GRAFANA_ADMIN_PASSWORD") or ask("Site Grafana admin password (hidden, Enter to generate one)", "", secret=True)
    if not pw:
        pw = base64.b32encode(os.urandom(15)).decode().lower()
        say("  site Grafana admin: %s, generated password %s  (shown once: store it now)" % (user, pw))
    elif len(pw) < 12:
        raise SystemExit("admin password: 12 characters or more")
    else:
        say("  site Grafana admin: %s, your password" % user)
    return {"GRAFANA_ADMIN_USER": user, "GRAFANA_ADMIN_PASSWORD": pw}


def up(a, token):
    t0 = time.time()
    s = Setup(a.stack, token, a.site)
    st = s.stack
    say("Stack %s (id %s, region %s)" % (st["url"], st["id"], s.region))
    s.open_stack()
    try:
        for ds in (PROM_DS, LOKI_DS):
            if not s.g("GET", "/api/datasources/uid/" + ds, ok404=True):
                raise SystemExit("data source %s not found: is this a Grafana Cloud stack URL?" % ds)
        say("  folder %-34s %s  (parent)" % (PARENT_TITLE, s.folder(PARENT, PARENT_TITLE)))
        say("  folder %-34s %s  (rules and dashboards written once, for every site)" % (PARENT_TITLE + " / " + ALL_TITLE, s.folder(ALL, ALL_TITLE, PARENT)))
        say("  folder %-34s %s  (this site only: whatever you put in it)" % (PARENT_TITLE + " / " + s.names["folder"], s.folder(s.uid["folder"], s.names["folder"], PARENT)))
        say("  rule   %-34s %s  (sites: all)" % (WAN_TITLE, s.rule(
            WAN_RULE, WAN_TITLE, "max by (site) (site_sync_ok)", "lt", 1,
            "Site {{ $labels.site }} has had no link to Grafana Cloud for 30 s or more. Site alerting continues.")))
        say("  rule   %-34s %s  (sites: all)" % (DISK_TITLE, s.rule(
            DISK_RULE, DISK_TITLE,
            'max by (site, instance) (100 * (1 - node_filesystem_avail_bytes{role="site-tier", mountpoint="/"} '
            '/ node_filesystem_size_bytes{role="site-tier", mountpoint="/"}))', "gt", 90,
            "Root disk on {{ $labels.instance }} at {{ $labels.site }} is above the threshold set in Grafana Cloud.")))
        if a.threshold is not None:
            say("  label  %-34s %s  (this site's own number on the disk rule)" % (s.own, s.own_threshold(a.threshold)))
        say("  contact point %-27s %s" % (s.names["cp"], s.contact_point(a.sms)))
        say("  notification policy site=%s %s" % (a.site, s.policy_branch()))
        say("  dashboard %-31s %s  (tag sites-all)" % (BOARD_TITLE, s.dashboard()))
        status, sa_id = s.sync_account()
        say("  service account %-25s %s (read only)" % (s.names["sa"], status))
        pst, pid = s.alloy_policy()
        say("  access policy %-27s %s (metrics, logs, traces write; Fleet read)" % (s.names["policy"], pst))
        say("  Fleet Management pipeline %-15s %s  (every site tier VM)" % (PIPELINE, s.pipeline()))
        secrets = None
        old = read_env(SECRETS_FILE)
        if old.get("SITE") == a.site:
            say("  tokens: site.secrets already here, kept")
            if not old.get("GRAFANA_ADMIN_PASSWORD"):
                secrets = dict(old, **site_admin(a))
        else:
            alloy, exp = s.alloy_token(pid)
            secrets = dict({"SITE": a.site, "ALLOY_TOKEN": alloy, "SYNC_TOKEN": s.sync_token(sa_id)}, **site_admin(a))
            say("  tokens: 2 new, expire %s (TOKEN_DAYS=%d)" % (exp[:10], TOKEN_DAYS))
    finally:
        s.close_stack()
    env = {"SITE": a.site, "GRAFANA_URL": st["url"], "STACK_ID": st["id"], "REGION": s.region,
           "ALL_FOLDER": ALL, "SITE_FOLDER": s.uid["folder"], "SITE_FOLDER_TITLE": s.names["folder"], "THRESHOLD_RULE": DISK_RULE, "WAN_RULE": WAN_RULE, "PIPELINE": PIPELINE,
           "FM_URL": st["agentManagementInstanceUrl"], "FM_USER": st["agentManagementInstanceId"],
           "PROM_URL": st["hmInstancePromUrl"] + "/api/prom/push", "PROM_USER": st["hmInstancePromId"],
           "LOKI_URL": st["hlInstanceUrl"] + "/loki/api/v1/push", "LOKI_USER": st["hlInstanceId"],
           "OTLP_URL": "https://otlp-gateway-%s.grafana.net/otlp" % s.region, "OTLP_USER": st["id"],
           "SMS_TO": ",".join(a.sms)}
    write_files(env, secrets)
    say("Done in %d s. Wrote site.env and site.secrets (chmod 600). Next: copy this folder to the VM, run sudo ./install.sh"
        % (time.time() - t0))


def remove(a, token):
    t0 = time.time()
    s = Setup(a.stack, token, a.site)
    say("Removing site %s from %s" % (a.site, s.stack["url"]))
    for c in s.fm("POST", "/collector.v1.CollectorService/ListCollectors", {}).get("collectors", []):
        attrs = dict(c.get("remoteAttributes") or {}, **(c.get("localAttributes") or {}))
        if attrs.get("role") == "site-tier" and attrs.get("group") == GROUP and attrs.get("site") == a.site:
            s.fm("POST", "/collector.v1.CollectorService/DeleteCollector", {"id": c["id"]})
            say("  deleted Fleet collector " + c["id"])
    for p in s.gcom("GET", "/v1/accesspolicies?region=%s&name=%s" % (s.region, s.names["policy"])).get("items", []):
        for t in s.gcom("GET", "/v1/tokens?region=%s&accessPolicyId=%s" % (s.region, p["id"])).get("items", []):
            s.gcom("DELETE", "/v1/tokens/%s?region=%s" % (t["id"], s.region))
        s.gcom("DELETE", "/v1/accesspolicies/%s?region=%s" % (p["id"], s.region))
        say("  deleted access policy %s and its tokens" % s.names["policy"])
    s.open_stack()
    try:
        for x in s.g("GET", "/api/serviceaccounts/search?query=" + s.names["sa"]).get("serviceAccounts", []):
            if x["name"] == s.names["sa"]:
                s.g("DELETE", "/api/serviceaccounts/%d" % x["id"])
                say("  deleted service account %s and its tokens" % x["name"])
        say("  notification policy site=%s %s" % (a.site, s.policy_branch(remove=True)))
        if s.g("GET", "/api/v1/provisioning/contact-points?name=" + urllib.parse.quote(s.names["cp"])):
            s.g("DELETE", "/api/v1/provisioning/contact-points/" + s.uid["cp"], ok404=True)
            say("  deleted contact point " + s.names["cp"])
        if s.own_threshold(None) == "removed":
            say("  removed label %s from the disk rule" % s.own)
        if s.g("GET", "/api/access-control/roles/" + s.uid["role"], ok404=True):
            s.g("DELETE", "/api/access-control/roles/%s?force=true" % s.uid["role"])
            say("  deleted role " + s.uid["role"])
        gone = s.drop_folder(s.uid["folder"], PARENT_TITLE + " / " + s.names["folder"])
        others = s.other_sites()
        if others:
            say("  kept All sites (rules, dashboard) and the Fleet pipeline: still used by %s" % ", ".join(others))
        else:
            gone = s.drop_folder(ALL, PARENT_TITLE + " / " + ALL_TITLE, own_rules=(WAN_RULE, DISK_RULE), own_boards=(BOARD,)) and gone
            gone = s.drop_folder(PARENT, PARENT_TITLE) and gone
            for p in s.fm("POST", "/pipeline.v1.PipelineService/ListPipelines", {}).get("pipelines", []):
                if p["name"] == PIPELINE:
                    s.fm("POST", "/pipeline.v1.PipelineService/DeletePipeline", {"id": p["id"]})
                    say("  deleted Fleet pipeline " + p["name"])
    finally:
        s.close_stack()
    for f in (ENV_FILE, SECRETS_FILE) if gone else (SECRETS_FILE,):   # a kept folder: site.env stays, so a plain rerun finishes the job
        if os.path.exists(f):
            os.remove(f)
    say("Removed in %d s. site.env and site.secrets deleted here." % (time.time() - t0) if gone
        else "Removed in %d s, except the folder(s) kept above. site.secrets deleted here; site.env kept for the rerun." % (time.time() - t0))


def main():
    ap = argparse.ArgumentParser(description="Grafana Cloud side of the site tier test kit")
    ap.add_argument("--remove", action="store_true", help="delete what this script created for the site")
    ap.add_argument("--stack", help="stack URL, e.g. https://yourstack.grafana.net")
    ap.add_argument("--site", help="site name, lower case (default test-site)")
    ap.add_argument("--sms", help="SMS number(s) for this site's alerts, comma separated")
    ap.add_argument("--threshold", type=float, help="this site's own disk threshold: label threshold_<site> on the shared rule")
    ap.add_argument("--admin-user", help="the site Grafana's local admin username (default admin)")
    a = ap.parse_args()
    env = read_env(ENV_FILE)
    a.stack = a.stack or os.environ.get("STACK_URL") or env.get("GRAFANA_URL") or ask("Grafana Cloud stack URL (https://<name>.grafana.net)")
    a.site = (a.site or os.environ.get("SITE") or env.get("SITE") or ask("Site name", "test-site")).lower()
    if not re.match(r"^[a-z][a-z0-9-]{1,19}$", a.site):
        raise SystemExit("site name: lower case letters, digits and hyphens, 2-20 characters")
    if not a.remove:
        sms = a.sms or os.environ.get("SMS_TO") or env.get("SMS_TO") or ask("SMS number(s) for test alerts, comma separated", "+447700900123")
        a.sms = ["".join(n.split()) for n in sms.split(",") if n.strip()]
    token = os.environ.get("SITE_KIT_TOKEN") or ask("Access policy token (hidden)", secret=True)
    if not token:
        raise SystemExit("no token")
    (remove if a.remove else up)(a, token)


if __name__ == "__main__":
    main()
