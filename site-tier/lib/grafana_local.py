#!/usr/bin/env python3
"""Run by install.sh once the site Grafana is up: make the one local admin's login match site.secrets
and create the "Local" folder, the site's own space that site-sync never touches.
Env (set by install.sh for this process only): GF_ADMIN_USER, GF_ADMIN_PASSWORD. The password is
already set on Grafana's user 1 by `grafana cli admin reset-admin-password`. Python 3 stdlib only."""
import base64, json, os, sys, urllib.error, urllib.request

URL = "http://127.0.0.1:3000"
USER, PW = os.environ["GF_ADMIN_USER"], os.environ["GF_ADMIN_PASSWORD"]


def call(method, path, body=None, login=USER):
    auth = base64.b64encode(("%s:%s" % (login, PW)).encode()).decode()
    req = urllib.request.Request(URL + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Basic " + auth, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}


code, me = call("GET", "/api/user")
if code == 401:
    # admin username changed since the first install: user 1 keeps its email, so sign in with that and rename it
    code, me = call("GET", "/api/users/1", login="admin@localhost")
    if code != 200:
        sys.exit("site Grafana admin: cannot sign in as %s (HTTP %d)" % (USER, code))
    call("PUT", "/api/users/1", {"login": USER, "email": me.get("email", "admin@localhost"), "name": USER}, login="admin@localhost")
    code, me = call("GET", "/api/user")
if code != 200:
    sys.exit("site Grafana admin: sign-in check failed (HTTP %d)" % code)
print("site Grafana admin: %s" % me.get("login"))

code, _ = call("GET", "/api/folders/local")
if code == 404:
    code, _ = call("POST", "/api/folders", {"uid": "local", "title": "Local"})
    print("folder Local: created" if code == 200 else "folder Local: HTTP %d" % code)
else:
    print("folder Local: kept")
