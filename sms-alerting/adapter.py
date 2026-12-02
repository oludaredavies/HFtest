# Alertmanager webhook -> SMSEagle API v2 send SMS. Python 3 stdlib only.
# Env: SMSEAGLE_URL (http(s)://<device>), SMSEAGLE_TOKEN (API v2 access token),
#      SMS_TO (comma-separated numbers), PORT (default 9095).
import json, os, ssl, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

URL = os.environ["SMSEAGLE_URL"].rstrip("/") + "/api/v2/messages/sms"
TOKEN = os.environ["SMSEAGLE_TOKEN"]
TO = [n.strip() for n in os.environ["SMS_TO"].split(",") if n.strip()]
CTX = ssl._create_unverified_context()  # device ships a self-signed cert; load your CA in production


def sms_text(alert):
    l = alert.get("labels", {})
    s = alert.get("annotations", {}).get("summary", "")
    text = "[%s] %s site=%s %s" % (alert.get("status", "").upper(), l.get("alertname", "?"),
                                   l.get("site", "?"), s)
    return text.strip()[:160]


def send(text):
    req = urllib.request.Request(URL, data=json.dumps({"to": TO, "text": text}).encode(),
                                 headers={"access-token": TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10, context=CTX) as r:
        return r.status


class Hook(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            for a in payload.get("alerts", []):
                print("sent", send(sms_text(a)), sms_text(a), flush=True)
            self.send_response(200)
        except Exception as e:  # non-2xx makes Alertmanager retry
            print("error", e, flush=True)
            self.send_response(502)
        self.end_headers()

    def log_message(self, *a):
        pass


HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "9095"))), Hook).serve_forever()
