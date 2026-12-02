# Alertmanager webhook -> SMSEagle API v2 send SMS. Python 3 stdlib only.
# Recipients come from the webhook URL, ?to=+44...,+44..., so they are set in the Grafana Cloud
# contact point and reach the site with the rest of the routing. SMS_TO is the fallback.
# Env: SMSEAGLE_URL (http(s)://<device>), SMSEAGLE_TOKEN (API v2 access token), SMS_TO, PORT (9095).
import json, os, ssl, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

URL = os.environ["SMSEAGLE_URL"].rstrip("/") + "/api/v2/messages/sms"
TOKEN = os.environ["SMSEAGLE_TOKEN"]
DEFAULT_TO = os.environ.get("SMS_TO", "")
CTX = ssl._create_unverified_context()  # device ships a self-signed cert; load your CA in production


def sms_text(alert):
    l = alert.get("labels", {})
    s = alert.get("annotations", {}).get("summary", "")
    return ("[%s] %s %s" % (alert.get("status", "").upper(), l.get("alertname", "?"), s)).strip()[:160]


def send(to, text):
    req = urllib.request.Request(URL, data=json.dumps({"to": to, "text": text}).encode(),
                                 headers={"access-token": TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10, context=CTX) as r:
        return r.status


class Hook(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query.replace("+", "%2B"))
            to = [n.strip() for n in (q.get("to", [DEFAULT_TO])[0]).split(",") if n.strip()]
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            for a in payload.get("alerts", []):
                print("sent", send(to, sms_text(a)), to, sms_text(a), flush=True)
            self.send_response(200)
        except Exception as e:  # non-2xx makes Alertmanager retry
            print("error", e, flush=True)
            self.send_response(502)
        self.end_headers()

    def log_message(self, *a):
        pass


HTTPServer(("127.0.0.1", int(os.environ.get("PORT", "9095"))), Hook).serve_forever()
