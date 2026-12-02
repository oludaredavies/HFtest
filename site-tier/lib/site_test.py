#!/usr/bin/env python3
"""Step 3: the site tier tests, run as root on the site VM by test.sh. Prints PASS/FAIL with timings.

  (folders) every Cloud rule this site's token can read, where it sits (the All sites folder, with its
      `sites` label, or this site's own folder), this site's threshold (the rule's box, or its own
      threshold_<site> label), and what the site ruler really runs; every dashboard in the site's
      folder or tagged sites-all is in "From Cloud"
  (a) change the sample threshold in Grafana Cloud: the site loads it and sends the SMS
  (b) cut the WAN (firewall: block all traffic leaving the VM except to the local network): the site
      keeps alerting by SMS and the site Grafana stays live
  (c) restore the WAN: the site pulls config again and Grafana Cloud fills in the gap
  (d) the site admin: signs in, makes a dashboard and a folder in "Local", a silence; an edit to a
      "From Cloud" dashboard is put back. The Local dashboard is checked again after (b) and (c).

  test.sh                    all of them (asks for the site Grafana admin password; or SITE_ADMIN_PASSWORD)
  test.sh --folders          folders and labels only (--labels is the same)
  test.sh --skip-threshold   everything but (a)
  test.sh --after-reboot     after `sudo reboot`: services, the Local dashboard and silence, Alloy in Fleet
  test.sh --fleet            time a pipeline edit in Fleet Management until this VM's Alloy runs it
  test.sh --hold 300         keep the WAN cut for 300 s (default 180)
  test.sh --wan-cut          cut the WAN by hand and leave it cut
  test.sh --restore          restore the WAN by hand
Python 3 standard library plus PyYAML."""
import argparse, base64, datetime, getpass, glob, json, os, socket, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
import yaml

ENV = {}
for line in open("/etc/site-tier/site.env"):
    if "=" in line and not line.startswith("#"):
        k, v = line.rstrip("\n").split("=", 1)
        ENV[k] = v
SITE, GRAFANA = ENV["SITE"], ENV["GRAFANA_URL"].rstrip("/")
OWN = "threshold_" + SITE.replace("-", "_")   # this site's own number: a label on the rule
ALL_FOLDER, SITE_FOLDER = ENV.get("ALL_FOLDER", ""), ENV.get("SITE_FOLDER", "")
SITE_TITLE = ENV.get("SITE_FOLDER_TITLE", SITE)
MIMIR, LOKI, LOCAL_GRAFANA = "http://127.0.0.1:9009", "http://127.0.0.1:3100", "http://127.0.0.1:3000"
WAN_TITLE = "Site cannot reach Grafana Cloud"
CHAIN = "SITEKIT_WANCUT"
RESULTS = []
STATE = "/var/lib/site-tier/test-state.json"   # what test (d) made, for --after-reboot
ALLOY = {}
for line in open("/etc/default/alloy"):
    if "=" in line:
        k, v = line.rstrip("\n").split("=", 1)
        ALLOY[k] = v
ADMIN = {"user": None, "pw": None}


def now():
    return time.time()


def hms(t):
    return time.strftime("%H:%M:%S", time.gmtime(t))


def say(msg):
    print(msg, flush=True)


def result(name, ok, detail):
    RESULTS.append((name, ok, detail))
    say("  %s  %s: %s" % ("PASS" if ok else "FAIL", name, detail))


def http(url, body=None, headers=None, timeout=10):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def cloud(path, body=None):
    tok = open("/etc/site-sync/token").read().strip()
    return json.loads(http(GRAFANA + path, body, {"Authorization": "Bearer " + tok}, timeout=15) or b"{}")


def prom(expr, base=MIMIR + "/prometheus"):
    out = json.loads(http(base + "/api/v1/query?" + urllib.parse.urlencode({"query": expr})))
    return [float(r["value"][1]) for r in out["data"]["result"]]


def wait(what, fn, timeout, every=2):
    """Poll fn until it returns something truthy; return (value, time) or (None, None)."""
    end = now() + timeout
    while now() < end:
        try:
            v = fn()
            if v:
                return v, now()
        except Exception:
            pass
        time.sleep(every)
    return None, None


def sms_since(t0):
    """SMS the adapter sent since t0, from its journal: [(time, text)]. Works for mock and real SMSEagle."""
    p = subprocess.run(["journalctl", "-u", "smsadapter", "-o", "json", "--since", "@%d" % int(t0), "--no-pager"],
                       capture_output=True, text=True)
    out = []
    for line in p.stdout.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        msg = e.get("MESSAGE")
        if isinstance(msg, str) and msg.startswith("sent 2"):
            out.append((int(e["__REALTIME_TIMESTAMP"]) / 1e6, msg))
    return [x for x in out if x[0] >= t0]


def sms_match(t0, status, title):
    hit = [t for t, m in sms_since(t0) if ("[%s] %s" % (status, title)) in m]
    return min(hit) if hit else None


def cloud_pairs():
    """[(folder uid, rule)] for every Grafana-managed rule the site's read-only token can see in the
    All sites folder and the site's own folder."""
    out = []
    for groups in cloud("/api/ruler/grafana/api/v1/rules").values():
        for g in groups:
            for r in g["rules"]:
                uid = r["grafana_alert"]["namespace_uid"]
                if not (ALL_FOLDER or SITE_FOLDER) or uid in (ALL_FOLDER, SITE_FOLDER):
                    out.append((uid, r))
    return out


def cloud_rule(uid):
    for _, r in cloud_pairs():
        if r["grafana_alert"]["uid"] == uid:
            return r
    raise SystemExit("rule %s not found in Grafana Cloud: rerun setup-cloud.sh" % uid)


def box(r):
    """The number in the rule's threshold box, or None for a rule without one."""
    data = r["grafana_alert"]["data"]
    if any(d["model"].get("type") == "math" and d["model"].get("expression", "").startswith("is_number(") for d in data):
        return None   # brought in by the Prometheus import: the query itself is the condition
    for d in data:
        if d["model"].get("type") == "threshold":
            return d["model"]["conditions"][0]["evaluator"]["params"][0]


def threshold(r):
    """The threshold this site runs: its own threshold_<site> label if the rule has one, else the box."""
    own = (r.get("labels") or {}).get(OWN)
    try:
        return float(own) if own is not None else box(r)
    except ValueError:
        return box(r)


def targets(r):
    return {x.strip().lower() for x in ((r.get("labels") or {}).get("sites") or "").split(",") if x.strip()}


def own(folder, rule):
    return bool(SITE_FOLDER and folder == SITE_FOLDER) or SITE in targets(rule)


def for_this_site(pairs):
    """The same choice site-sync makes: every rule in this site's folder, plus the rules whose `sites`
    label is all or names this site; the site's own replace a `sites: all` rule with the same rule_key."""
    def key(r):
        return (r.get("labels") or {}).get("rule_key")
    mine = [(f, r) for f, r in pairs if (own(f, r) or "all" in targets(r)) and not r["grafana_alert"].get("is_paused")]
    named = {key(r) for f, r in mine if own(f, r)} - {None, ""}
    return [r for f, r in mine if own(f, r) or key(r) not in named]


def iso(s):
    return datetime.datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc).timestamp()


def site_rules():
    return http(MIMIR + "/prometheus/config/v1/rules").decode()


def site_exprs():
    """{alert name: expression} for every rule the site runs, Mimir and Loki rulers."""
    out = {}
    for url in (MIMIR + "/prometheus/config/v1/rules", LOKI + "/loki/api/v1/rules"):
        try:
            loaded = yaml.safe_load(http(url)) or {}
        except (urllib.error.HTTPError, ValueError):   # Loki answers 404 with no rule groups
            continue
        for groups in loaded.values():
            for g in groups:
                for r in g.get("rules") or []:
                    if r.get("alert"):
                        out[r["alert"]] = r["expr"].strip()
    return out


def site_expr(title):
    return site_exprs().get(title, "")


def label_view():
    """(rows, wrong) comparing Cloud's folders and labels with what this site runs."""
    pairs = cloud_pairs()
    rules = [r for _, r in pairs]
    mine = {id(r) for r in for_this_site(pairs)}
    on_site = site_exprs()
    rows, wrong = [], 0
    for f, r in sorted(pairs, key=lambda p: (p[0] != SITE_FOLDER, p[1]["grafana_alert"]["title"])):
        title, sites = r["grafana_alert"]["title"], (r.get("labels") or {}).get("sites")
        expr = on_site.get(title)
        local_rule = bool(SITE_FOLDER) and f == SITE_FOLDER
        where = "folder %s" % SITE_TITLE if local_rule else "All sites, sites: %s" % sites
        if id(r) not in mine:
            ok = expr is None or any(id(o) in mine and o["grafana_alert"]["title"] == title for o in rules)
            key = (r.get("labels") or {}).get("rule_key")
            why = "paused" if r["grafana_alert"].get("is_paused") else "All sites, no sites label: stays in Cloud" if not sites \
                else "All sites, replaced here by the site's rule with rule_key %s" % key if targets(r) & {"all", SITE} \
                else "All sites, sites: %s, not this site" % sites
            rows.append((ok, "%-44s %s; %s" % (title, why, "not on site" if ok else "ON SITE, should not be")))
        else:
            t = threshold(r)
            ok = expr is not None and (t is None or expr.endswith(" %g" % t))
            src = "own label %s" % OWN if (r.get("labels") or {}).get(OWN) is not None else "the rule's box"
            rows.append((ok, "%-44s %s; threshold %s (%s); %s" % (
                title, where, "none" if t is None else "%g" % t, src,
                "on site" if ok else ("on site with another threshold: %s" % expr[-40:] if expr else "NOT on site"))))
        wrong += 0 if ok else 1
    want = {}
    for q in [{"tag": "sites-all"}, {"tag": "site-" + SITE}] + ([{"folderUIDs": SITE_FOLDER}] if SITE_FOLDER else []):
        want.update({h["uid"]: h["title"] for h in cloud("/api/search?" + urllib.parse.urlencode(dict({"type": "dash-db", "limit": 500}, **q)))})
    code, hits = local("GET", "/api/search?type=dash-db&folderUIDs=from-cloud", admin=False)
    have = {h["uid"] for h in hits} if code == 200 else set()
    for uid, title in sorted(want.items(), key=lambda kv: kv[1]):
        ok = uid in have
        rows.append((ok, "%-44s dashboard for this site (its folder, or tag sites-all); %s" % (title, "in From Cloud" if ok else "NOT on site")))
        wrong += 0 if ok else 1
    extra = have - set(want)
    if extra:
        rows.append((False, "%d dashboard(s) in From Cloud that Cloud does not hold for this site: %s" % (len(extra), ", ".join(sorted(extra)))))
        wrong += 1
    return rows, wrong, len(mine), len(want)


def test_labels():
    say("\nFolders and labels: this site runs its own folder, plus the All sites rules that name it")
    say("  Folder \"%s\": every rule and dashboard in it, no label. Folder \"All sites\": rule label sites = all or a list;" % SITE_TITLE)
    say("  %s = this site's own number; dashboard tag sites-all." % OWN)
    end = now() + 120   # an edit made seconds ago needs one pull
    while True:
        rows, wrong, n_rules, n_boards = label_view()
        if not wrong or now() > end:
            break
        time.sleep(5)
    for ok, line in rows:
        say("  %s %s" % ("ok  " if ok else "DIFF", line))
    return result("folders and labels", not wrong, "%d rule(s) and %d dashboard(s) for site %s, all as set in Cloud" % (n_rules, n_boards, SITE)
                  if not wrong else "%d line(s) differ from Cloud after 2 min" % wrong)


def disk_used():
    v = prom('max(100 * (1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"}))')
    return v[0] if v else None


def cloud_reachable():
    host = urllib.parse.urlparse(GRAFANA).hostname
    try:
        socket.create_connection((host, 443), timeout=5).close()
        return True
    except OSError:
        return False


def sync_status():
    try:
        return json.load(open("/var/lib/site-sync/status.json"))
    except (OSError, ValueError):
        return {}


def sync_ok_after(t):
    s = sync_status()
    ok = s and all(v.get("ok") for k, v in s.items() if isinstance(v, dict))
    return ok and iso(s["at"]) >= t


# -- Fleet Management (C2): read with this VM's own Alloy token (fleet-management:read) ------------------
def fm(method, body=None):
    auth = base64.b64encode(("%s:%s" % (ALLOY["FM_USER"], ALLOY["GCLOUD_RW_API_KEY"])).encode()).decode()
    return json.loads(http(ALLOY["FM_URL"].rstrip("/") + method, body or {}, {"Authorization": "Basic " + auth}, timeout=15) or b"{}")


def fleet_state():
    """(status, pipeline status) of this VM's collector in Fleet Management."""
    st = (fm("/state.v1.StateService/GetState").get("collectors") or {}).get(socket.gethostname()) or {}
    return st.get("status", "not registered"), (st.get("remoteConfigStatus") or {}).get("status", "").replace("RemoteConfigStatuses_", "")


def fleet_check():
    try:
        h, p = fleet_state()
        ok = h == "healthy" and p == "APPLIED"
        result("Alloy in Fleet Management", ok, "%s: %s, pipeline %s" % (socket.gethostname(), h, p or "unknown"))
        return ok
    except Exception as e:
        return result("Alloy in Fleet Management", False, "Fleet Management API: %s" % e)


def remotecfg_mtime():
    files = [f for f in glob.glob("/var/lib/alloy/remotecfg/*") if os.path.isfile(f)]
    return max(os.path.getmtime(f) for f in files) if files else 0


# -- the site Grafana's local admin (C1) ---------------------------------------------------------------
def admin_password():
    if ADMIN["pw"] is None:
        ADMIN["user"] = next((l.split("=", 1)[1].strip() for l in open("/etc/grafana/grafana.ini") if l.startswith("admin_user")), "admin")
        ADMIN["pw"] = os.environ.get("SITE_ADMIN_PASSWORD") or (getpass.getpass("  Site Grafana password for %s (hidden): " % ADMIN["user"])
                                                                 if sys.stdin.isatty() else "")
    return ADMIN["pw"]


def local(method, path, body=None, admin=True):
    """Call the site Grafana API as the admin, or as the anonymous viewer. Returns (HTTP code, JSON)."""
    h = {"Content-Type": "application/json"}
    if admin:
        h["Authorization"] = "Basic " + base64.b64encode(("%s:%s" % (ADMIN["user"], admin_password())).encode()).decode()
    req = urllib.request.Request(LOCAL_GRAFANA + path, method=method, headers=h,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}
    except OSError:   # not listening yet (just booted) or down
        return 0, {}


def from_cloud_board():
    code, hits = local("GET", "/api/search?type=dash-db&folderUIDs=from-cloud", admin=False)
    return hits[0]["uid"] if code == 200 and hits else None


# -- WAN cut: host firewall, egress only ---------------------------------------------------------------
def ipt(*args, v6=False, check=True):
    return subprocess.run(["ip6tables" if v6 else "iptables"] + list(args), capture_output=True, text=True, check=check)


def v6_ok():
    try:
        return ipt("-L", "OUTPUT", "-n", v6=True, check=False).returncode == 0
    except OSError:
        return False


def wan_is_cut():
    return ipt("-C", "OUTPUT", "-j", CHAIN, check=False).returncode == 0


def wan_cut():
    keep = {False: ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"], True: ["fe80::/10", "fc00::/7"]}
    for v6 in (False, True) if v6_ok() else (False,):
        if ipt("-N", CHAIN, v6=v6, check=False).returncode:
            ipt("-F", CHAIN, v6=v6)
        ipt("-A", CHAIN, "-o", "lo", "-j", "RETURN", v6=v6)
        ipt("-A", CHAIN, "-m", "conntrack", "--ctdir", "REPLY", "-j", "RETURN", v6=v6)   # keeps your SSH session
        for net in keep[v6]:
            ipt("-A", CHAIN, "-d", net, "-j", "RETURN", v6=v6)
        ipt("-A", CHAIN, "-j", "REJECT", v6=v6)
        if ipt("-C", "OUTPUT", "-j", CHAIN, v6=v6, check=False).returncode:
            ipt("-I", "OUTPUT", "-j", CHAIN, v6=v6)
    t = now()
    say("WAN cut at %s UTC: everything leaving this VM is blocked except the local network (10/8, 172.16/12, 192.168/16)" % hms(t))
    return t


def wan_restore():
    for v6 in (False, True):
        ipt("-D", "OUTPUT", "-j", CHAIN, v6=v6, check=False)
        ipt("-F", CHAIN, v6=v6, check=False)
        ipt("-X", CHAIN, v6=v6, check=False)
    t = now()
    say("WAN restored at %s UTC" % hms(t))
    return t


# -- the tests ----------------------------------------------------------------------------------------
def preflight():
    say("\nChecks")
    units = ["mimir", "loki", "tempo", "grafana-server", "alloy", "smsadapter", "site-sync.timer"]
    mode = open("/etc/smsadapter/env").read()
    if "SMS=mock" in mode:
        units.append("site-sms-mock")
    down = [u for u in units if subprocess.run(["systemctl", "is-active", "-q", u]).returncode]
    result("services", not down, "all %d active" % len(units) if not down else "not active: " + ", ".join(down))
    if wan_is_cut():
        say("  WAN is cut from an earlier run: restoring")
        wan_restore()
    v, _ = wait("sync", lambda: sync_ok_after(now() - 150), 150)
    s = sync_status()
    result("config pulled from Grafana Cloud", bool(v), "last pull %s UTC" % s.get("at", "never")[11:19] if v
           else "site-sync not succeeding: %s" % json.dumps({k: x.get("error") for k, x in s.items() if isinstance(x, dict) and not x.get("ok")})[:300])
    try:
        n = site_rules().count("alert:")
        result("rules on site", n >= 2, "%d rules in the site Mimir ruler" % n)
    except Exception as e:
        n = 0
        result("rules on site", False, "site Mimir ruler: %s" % e)
    try:
        am = "127.0.0.1:9095" in http(MIMIR + "/api/v1/alerts").decode()
        result("SMS routing on site", am, "site Alertmanager has the SMS contact point from Cloud" if am else "no SMS route yet")
    except Exception as e:
        am = False
        result("SMS routing on site", False, "site Alertmanager: %s" % e)
    try:
        age = prom('time() - max(timestamp(node_time_seconds{site="%s"}))' % SITE)
    except Exception:
        age = []
    fresh = bool(age) and age[0] < 60
    result("site data", fresh, "newest site sample %.0f s old" % age[0] if age else "no data in site Mimir yet")
    fleet = fleet_check()
    return bool(not down and v and n >= 2 and am and fresh and fleet)


def test_threshold():
    uid = ENV["THRESHOLD_RULE"]
    r = cloud_rule(uid)
    title, old = r["grafana_alert"]["title"], threshold(r)
    used = disk_used()
    say("\nTest A: change the threshold in Grafana Cloud, the site sends the SMS")
    say("  Disk used on this VM now: %.1f%%. Threshold in Cloud now: %g." % (used or 0, old))
    say("  In Grafana Cloud: Alerting > Alert rules > folder \"Site tier / All sites\" > \"%s\" > Edit." % title)
    say("  Direct link: %s/alerting/grafana/%s/view" % (GRAFANA, uid))
    target = 1 if old != 1 else 2
    if (r.get("labels") or {}).get(OWN) is not None:
        say("  This site has its own number. Change label %s from %g to %g, then Save. Waiting up to 15 min ..." % (OWN, old, target))
    else:
        say("  Every site: change the threshold from %g to %g. This site only: add label %s = %g. Then Save." % (old, target, OWN, target))
        say("  Waiting up to 15 min ...")
    changed, _ = wait("edit", lambda: (lambda x: x if threshold(x) != old else None)(cloud_rule(uid)), 900, every=3)
    if not changed:
        return result("A threshold change", False, "no change seen in Cloud within 15 min")
    new = threshold(changed)
    t_save = iso(changed["grafana_alert"]["updated"])
    say("  Saved in Cloud %s UTC: threshold %g" % (hms(t_save), new))
    if used is not None and new >= used:
        say("  Note: %g is above the disk use (%.1f%%), so no SMS will fire. Set a lower value." % (new, used))
    _, t_site = wait("site", lambda: site_expr(title).endswith(" %g" % new), 300)
    t_sms = wait("sms", lambda: sms_match(t_save - 5, "FIRING", title), 360)[1] if t_site else None
    if t_site:
        say("  On site %s UTC (+%d s)" % (hms(t_site), t_site - t_save))
    ok = bool(t_site and t_sms)
    result("A threshold change", ok, "site +%d s, SMS +%d s after the save" % (t_site - t_save, t_sms - t_save) if ok
           else "on site: %s, SMS: %s" % ("yes" if t_site else "no", "yes" if t_sms else "no"))
    if ok:
        say("  Now set it back to %g and Save (a RESOLVED SMS follows). Waiting up to 10 min ..." % old)
        back, _ = wait("revert", lambda: (lambda x: x if threshold(x) != new else None)(cloud_rule(uid)), 600, every=3)
        if back:
            t_back = iso(back["grafana_alert"]["updated"])
            t_res = wait("resolved", lambda: sms_match(t_back - 5, "RESOLVED", title), 300)[1]
            say("  RESOLVED SMS %s" % ("+%d s after the save" % (t_res - t_back) if t_res else "not seen within 5 min"))
        else:
            say("  Not set back: the rule keeps firing. Set it back later.")
    return ok


def grafana_live():
    """Site Grafana as site staff see it (anonymous viewer): newest metric and log line through its data sources."""
    q = lambda ds, expr, extra=None: json.loads(http(LOCAL_GRAFANA + "/api/ds/query", dict({
        "queries": [dict({"refId": "A", "datasource": {"uid": ds}, "expr": expr}, **(extra or {}))],
        "from": "now-5m", "to": "now"})))
    m = q("grafanacloud-prom", 'time() - max(timestamp(node_time_seconds{site="%s"}))' % SITE, {"instant": True})
    age = m["results"]["A"]["frames"][0]["data"]["values"][1][0]
    lg = q("grafanacloud-logs", 'sum(count_over_time({site="%s"}[2m]))' % SITE, {"queryType": "instant"})
    lines = lg["results"]["A"]["frames"][0]["data"]["values"][1][0]
    boards = json.loads(http(LOCAL_GRAFANA + "/api/search?type=dash-db"))
    return age, lines, len(boards)


def test_wan(hold):
    say("\nTest B: WAN cut, the site keeps alerting by SMS and its Grafana stays live")
    t_cut = wan_cut()
    if cloud_reachable():
        wan_restore()
        return result("B WAN cut", False, "Grafana Cloud still reachable with the cut on (a proxy on the local network?)"), None
    say("  Grafana Cloud unreachable from this VM: confirmed. Waiting for the \"%s\" SMS (up to 6 min) ..." % WAN_TITLE)
    t_sms = wait("sms", lambda: sms_match(t_cut, "FIRING", WAN_TITLE), 360)[1]
    try:
        age, lines, boards = grafana_live()
        live = age < 60 and lines > 0 and boards > 0
        gdetail = "newest metric %.0f s old, %d log lines in 2 min, %d dashboard(s) from Cloud" % (age, lines, boards)
    except Exception as e:
        live, gdetail = False, "site Grafana query failed: %s" % e
    result("B SMS with WAN cut", bool(t_sms), "\"%s\" SMS +%d s after the cut" % (WAN_TITLE, t_sms - t_cut) if t_sms
           else "no SMS within 6 min")
    result("B site Grafana live with WAN cut", live, gdetail)
    left = t_cut + hold - now()
    if left > 0:
        say("  Holding the cut for %d s more (total %d s) so Grafana Cloud has a gap to fill ..." % (left, hold))
        time.sleep(left)
    return bool(t_sms) and live, t_cut


def test_restore(t_cut):
    say("\nTest C: WAN restored, the site pulls config again, Grafana Cloud fills the gap")
    t_res = wan_restore()
    _, t_sync = wait("sync", lambda: sync_ok_after(t_res), 180)
    t_clear = wait("resolved", lambda: sms_match(t_res, "RESOLVED", WAN_TITLE), 300)[1] if t_sync else None
    # Cloud: every 15 s sample from inside the cut, and the site's log lines from inside it
    win = int(t_res - t_cut) - 20
    t_end = int(t_res) - 5
    want = win // 15
    sel = 'node_time_seconds{site="%s"}' % SITE
    site_lines = json.loads(http(LOKI + "/loki/api/v1/query?" + urllib.parse.urlencode(
        {"query": 'sum(count_over_time({site="%s"}[%ds]))' % (SITE, win), "time": str(t_end)})))
    site_n = int(float(site_lines["data"]["result"][0]["value"][1])) if site_lines["data"]["result"] else 0

    def cloud_has():
        body = {"queries": [{"refId": "M", "datasource": {"uid": "grafanacloud-prom"}, "expr": "count_over_time(%s[%ds])" % (sel, win), "instant": True},
                            {"refId": "L", "datasource": {"uid": "grafanacloud-logs"}, "queryType": "instant",
                             "expr": 'sum(count_over_time({site="%s"}[%ds]))' % (SITE, win)}],
                "from": str(t_end * 1000), "to": str(t_end * 1000)}
        r = cloud("/api/ds/query", body)["results"]
        got = lambda k: (r[k].get("frames") or [{}])[0].get("data", {}).get("values", [[], [0]])[1][0] if r[k].get("frames") else 0
        m, l = got("M"), got("L")
        cloud_has.last = (m, l)
        return m >= want * 0.9 and l >= site_n * 0.95
    cloud_has.last = (0, 0)
    _, t_catch = wait("catch-up", cloud_has, 300, every=5)
    m, l = cloud_has.last
    result("C config pull after restore", bool(t_sync), "+%d s after restore" % (t_sync - t_res) if t_sync else "no successful pull within 3 min")
    if t_clear:
        say("  RESOLVED SMS for \"%s\" +%d s after restore" % (WAN_TITLE, t_clear - t_res))
    result("C Grafana Cloud caught up", bool(t_catch),
           "+%d s after restore: %d of %d metric samples, %d of %d log lines from the %d s cut" % (t_catch - t_res, m, want, l, site_n, win)
           if t_catch else "after 5 min Cloud has %d of %d samples, %d of %d log lines" % (m, want, l, site_n))
    return bool(t_sync and t_catch)


def test_admin():
    say("\nTest D: the site admin edits on site; Cloud-owned dashboards stay Cloud-owned")
    if not admin_password():
        return result("D site admin", False, "no password: set SITE_ADMIN_PASSWORD or run in a terminal")
    code, me = local("GET", "/api/user")
    result("D admin signs in", code == 200, "%s, server admin %s" % (me.get("login"), me.get("isGrafanaAdmin")) if code == 200
           else "HTTP %d (5 wrong passwords lock the user for 5 min)" % code)
    if code != 200:
        return False
    stamp = time.strftime("%H%M%S", time.gmtime())
    code, _ = local("POST", "/api/dashboards/db", {"dashboard": {"title": "anonymous write"}, "folderUid": "local"}, admin=False)
    result("D anonymous viewer cannot edit", code in (401, 403), "HTTP %d" % code)
    # a folder and a dashboard in Local, edited once
    fcode, f = local("POST", "/api/folders", {"title": "Site test folder %s" % stamp, "parentUid": "local"})
    if fcode != 200:
        fcode, f = local("POST", "/api/folders", {"title": "Site test folder %s" % stamp})
    board = {"title": "Site test %s" % stamp, "tags": ["site-test"], "panels": [{"id": 1, "type": "text", "title": "Made on site",
             "gridPos": {"x": 0, "y": 0, "w": 12, "h": 4}, "options": {"mode": "markdown", "content": "Made by the site admin."}}]}
    c1, d1 = local("POST", "/api/dashboards/db", {"dashboard": board, "folderUid": "local"})
    uid = d1.get("uid")
    c2, d2 = 0, {}
    if c1 == 200:
        board.update({"uid": uid, "version": d1.get("version"), "description": "edited"})
        c2, d2 = local("POST", "/api/dashboards/db", {"dashboard": board, "folderUid": "local"})
    ok = fcode == 200 and c1 == 200 and c2 == 200
    result("D admin makes a folder and a dashboard in Local", ok,
           "folder %s, dashboard %s saved twice" % (f.get("title"), uid) if ok else "folder HTTP %d, dashboard HTTP %d/%d" % (fcode, c1, c2))
    # a silence on the site Alertmanager
    t = datetime.datetime.now(datetime.timezone.utc)
    sil = {"matchers": [{"name": "alertname", "value": "SiteKitTestSilence", "isRegex": False, "isEqual": True}],
           "startsAt": t.isoformat(), "endsAt": (t + datetime.timedelta(hours=24)).isoformat(),
           "createdBy": ADMIN["user"], "comment": "site tier test %s" % stamp}
    sc, sres = local("POST", "/api/alertmanager/site-alertmanager/api/v2/silences", sil)
    sid = sres.get("silenceID") or sres.get("id")
    result("D admin silences an alert on the site Alertmanager", sc in (200, 202) and bool(sid), "silence %s" % sid if sid else "HTTP %d" % sc)
    json.dump({"dashboard": uid, "version": d2.get("version") if c2 == 200 else None, "silence": sid, "folder": f.get("uid")},
              open(STATE, "w"))
    # an edit to a From Cloud dashboard is put back by site-sync
    cu = from_cloud_board()
    if not cu:
        return result("D From Cloud edit put back", False, "no dashboard in the From Cloud folder")
    code, cur = local("GET", "/api/dashboards/uid/" + cu)
    orig = cur["dashboard"]["title"]
    edit = dict(cur["dashboard"], title=orig + " (edited on site)")
    code, _ = local("POST", "/api/dashboards/db", {"dashboard": edit, "folderUid": "from-cloud", "overwrite": True})
    t_edit = now()
    if code != 200:
        return result("D From Cloud edit put back", False, "admin save HTTP %d" % code)
    back = wait("revert", lambda: local("GET", "/api/dashboards/uid/" + cu, admin=False)[1].get("dashboard", {}).get("title") == orig, 180)[1]
    result("D From Cloud edit put back", bool(back) and back - t_edit <= 60,
           "\"%s\" back to the Cloud version %d s after the save" % (orig, back - t_edit) if back else "still edited after 3 min")
    return True


def local_kept(label):
    """The dashboard and silence test (d) made are still there and unchanged."""
    try:
        st = json.load(open(STATE))
    except (OSError, ValueError):
        return result("%s: Local dashboard kept" % label, False, "no record of test D: run sudo ./test.sh first")
    admin_password()
    code, d = local("GET", "/api/dashboards/uid/%s" % st["dashboard"])
    same = code == 200 and d["meta"].get("folderUid") == "local" and (st["version"] is None or d["dashboard"].get("version") == st["version"])
    result("%s: Local dashboard kept" % label, same, "%s in Local, version %s" % (d["dashboard"]["title"], d["dashboard"].get("version"))
           if code == 200 else "HTTP %d" % code)
    code, sils = local("GET", "/api/alertmanager/site-alertmanager/api/v2/silences")
    live = [x for x in sils if x.get("id") == st["silence"] and x.get("status", {}).get("state") == "active"] if code == 200 else []
    result("%s: silence kept" % label, bool(live), "silence %s active" % st["silence"] if live else "silence %s not active (HTTP %d)" % (st["silence"], code))
    return same


def after_reboot():
    boot = now() - float(open("/proc/uptime").read().split()[0])
    say("Site tier after reboot, site %s, %s UTC (booted %s UTC)" % (SITE, time.strftime("%d-%m-%Y %H:%M:%S", time.gmtime()), hms(boot)))
    up = wait("grafana", lambda: local("GET", "/api/health", admin=False)[0] == 200, 180)[1]
    result("site Grafana up after boot", bool(up), "+%d s after boot" % (up - boot) if up else "not answering 3 min after boot")
    _, t_sync = wait("sync", lambda: sync_ok_after(boot), 180)
    result("first config pull after boot", bool(t_sync), "+%d s after boot" % (t_sync - boot) if t_sync else "none within 3 min")
    preflight()
    local_kept("after reboot")


def fleet_edit():
    say("Fleet Management: a pipeline edit reaches this VM's Alloy")
    name = ENV.get("PIPELINE", "site_tier")
    get = lambda: next((p for p in fm("/pipeline.v1.PipelineService/ListPipelines").get("pipelines", []) if p["name"] == name), None)
    p0 = get()
    if not p0:
        return result("Fleet pipeline edit", False, "pipeline %s not found" % name)
    fleet_check()
    say("  In Grafana Cloud: Connections > Collector > Fleet Management > Remote configuration > %s > Edit." % name)
    say("  Change something small (scrape_interval = \"15s\" to \"30s\"), then Save. Waiting up to 15 min ...")
    changed, t_saved = wait("edit", lambda: (lambda p: p if p and p.get("contents") != p0.get("contents") else None)(get()), 900, every=2)
    if not changed:
        return result("Fleet pipeline edit", False, "no change to %s seen within 15 min" % name)
    _, t_run = wait("apply", lambda: remotecfg_mtime() >= t_saved - 1, 180, every=1)
    h, ps = fleet_state()
    ok = bool(t_run) and t_run - t_saved <= 60 and ps == "APPLIED"
    result("Fleet pipeline edit", ok, "running on this VM %d s after the save; Fleet says %s, pipeline %s" % (t_run - t_saved, h, ps)
           if t_run else "not received within 3 min")
    say("  Set it back the same way (or rerun ./setup-cloud.sh, which restores the kit's pipeline).")


def main():
    if os.geteuid():
        raise SystemExit("Run as root: sudo ./test.sh")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wan-cut", action="store_true")
    ap.add_argument("--restore", action="store_true")
    ap.add_argument("--skip-threshold", action="store_true")
    ap.add_argument("--hold", type=int, default=180)
    ap.add_argument("--after-reboot", action="store_true")
    ap.add_argument("--fleet", action="store_true")
    ap.add_argument("--labels", "--folders", dest="labels", action="store_true")
    a = ap.parse_args()
    if a.after_reboot or a.fleet or a.labels:
        if a.labels:
            say("Site tier folders and labels, site %s, %s UTC" % (SITE, time.strftime("%d-%m-%Y %H:%M:%S", time.gmtime())))
            test_labels()
        else:
            after_reboot() if a.after_reboot else fleet_edit()
        bad = [r for r in RESULTS if not r[1]]
        say("\n%s" % ("ALL PASS" if not bad else "%d FAILED" % len(bad)))
        sys.exit(1 if bad else 0)
    if a.wan_cut:
        wan_cut()
        return say("Cloud reachable: %s. Undo with: sudo ./test.sh --restore" % ("YES, cut not effective" if cloud_reachable() else "no"))
    if a.restore:
        return wan_restore()
    t0 = now()
    say("Site tier tests, site %s, %s UTC" % (SITE, time.strftime("%d-%m-%Y %H:%M:%S", time.gmtime())))
    if not preflight():
        say("\nFix the checks above first (journalctl -u site-sync -n 20).")
        sys.exit(1)
    try:
        test_labels()
        if not a.skip_threshold:
            test_threshold()
        test_admin()
        _, t_cut = test_wan(a.hold)
        if t_cut:
            local_kept("D after WAN cut")
            test_restore(t_cut)
            local_kept("D after restore and sync")
    finally:
        if wan_is_cut():
            wan_restore()
    bad = [r for r in RESULTS if not r[1]]
    say("\nSummary (%d s)" % (now() - t0))
    for name, ok, detail in RESULTS:
        say("  %s  %s: %s" % ("PASS" if ok else "FAIL", name, detail))
    say("\n%s" % ("ALL PASS" if not bad else "%d FAILED" % len(bad)))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
