#!/usr/bin/env python3
"""Load the two rollout pipelines into Grafana Cloud Fleet Management. Python 3 stdlib only.

  python3 fleet-pipelines.py up        create or update <ORG>_windows_hosts and <ORG>_linux_hosts
  python3 fleet-pipelines.py status    the pipelines, and every collector with org=<ORG>; exit 1 unless
                                       every one is healthy with its pipeline applied
  python3 fleet-pipelines.py down      delete both pipelines (add --collectors to also remove
                                       every org=<ORG> collector from the inventory)

Environment (nothing is read from or written to a file):
  FM_URL      Fleet Management URL, e.g. https://fleet-management-prod-<NNN>.grafana.net
  STACK_ID    stack id (same page as FM_URL: Connections > Collector > Fleet Management > API)
  FM_TOKEN    access policy token with fleet-management:read and fleet-management:write
  ORG         the value you put in config.alloy for "org"
  PROM_URL, PROM_USER, LOKI_URL, LOKI_USER
              Prometheus remote write and Loki push details (grafana.com > your stack)
"""
import base64, json, os, re, sys, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PIPES = {"windows_hosts": "windows", "linux_hosts": "linux"}


def env(name):
    v = os.environ.get(name, "").strip()
    if not v:
        sys.exit("set %s (see the top of this file)" % name)
    return v


def call(method, body):
    url = env("FM_URL").rstrip("/") + method
    auth = base64.b64encode(("%s:%s" % (env("STACK_ID"), env("FM_TOKEN"))).encode()).decode()
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Authorization": "Basic " + auth, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            t = r.read()
            return json.loads(t) if t else {}
    except urllib.error.HTTPError as e:
        sys.exit("%s: HTTP %s %s" % (method, e.code, e.read().decode("utf-8", "replace")[:300]))


def pname(file):   # pipeline names must be Alloy identifiers; the ORG prefix keeps them apart on a shared stack
    return re.sub(r"[^A-Za-z0-9_]", "_", env("ORG")) + "_" + file


def pipelines():
    want = {pname(f) for f in PIPES}
    return {p["name"]: p for p in call("/pipeline.v1.PipelineService/ListPipelines", {}).get("pipelines", [])
            if p["name"] in want}


def mine():
    org = env("ORG")
    cs = call("/collector.v1.CollectorService/ListCollectors", {}).get("collectors", [])
    return [c for c in cs if (c.get("localAttributes") or {}).get("org") == org]


def contents(name):
    text = open(os.path.join(HERE, "pipelines", name + ".alloy")).read()
    for ph, var in (("<PROMETHEUS_REMOTE_WRITE_URL>", "PROM_URL"), ("<PROMETHEUS_USER_ID>", "PROM_USER"),
                    ("<LOKI_PUSH_URL>", "LOKI_URL"), ("<LOKI_USER_ID>", "LOKI_USER")):
        text = text.replace(ph, env(var))
    return text


def up():
    have = pipelines()
    for file, os_name in PIPES.items():
        name = pname(file)
        body = {"name": name, "contents": contents(file), "enabled": True,
                "matchers": ['os="%s"' % os_name, 'org="%s"' % env("ORG")]}
        if name in have:
            call("/pipeline.v1.PipelineService/UpdatePipeline", {"pipeline": dict(have[name], **body)})
            print("updated", name)
        else:
            r = call("/pipeline.v1.PipelineService/CreatePipeline", {"pipeline": body})
            print("created", name, r.get("id", ""))


def status():
    for name, p in pipelines().items():
        print("pipeline ", name, "enabled" if p.get("enabled") else "disabled", " ".join(p.get("matchers", [])))
    state = call("/state.v1.StateService/GetState", {}).get("collectors") or {}
    good = 0
    cs = mine()
    for c in cs:
        la = c.get("localAttributes") or {}
        s = state.get(c["id"]) or {}
        applied = (s.get("remoteConfigStatus") or {}).get("status", "").replace("RemoteConfigStatuses_", "")
        good += s.get("status") == "healthy" and applied == "APPLIED"
        print("collector", c["id"], "os=%s site=%s" % (la.get("os"), la.get("site")),
              s.get("status", "unknown"), "pipeline " + (applied or "unknown"), "last seen " + s.get("lastSeen", "never"))
    print("%d of %d collectors healthy with the pipeline applied" % (good, len(cs)))
    if not cs or good < len(cs):
        sys.exit(1)


def down(collectors):
    for name, p in pipelines().items():
        call("/pipeline.v1.PipelineService/DeletePipeline", {"id": p["id"]})
        print("deleted pipeline", name)
    if collectors:
        for c in mine():
            call("/collector.v1.CollectorService/DeleteCollector", {"id": c["id"]})
            print("deleted collector", c["id"])


if __name__ == "__main__":
    verb = sys.argv[1] if len(sys.argv) > 1 else "status"
    if verb == "up":
        up()
    elif verb == "down":
        down("--collectors" in sys.argv)
    elif verb == "status":
        status()
    else:
        sys.exit(__doc__)
