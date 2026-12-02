# Stand-in for an SMSEagle device until yours is on site (install.sh SMS=mock, the default).
# Same API as SMSEagle v2: POST /api/v2/messages/sms with the access-token header.
# GET /inbox: every SMS received, newest first, refreshes every 5 s. /inbox.json for scripts.
# Kept on disk (/var/lib/site-sms-mock/inbox.json), so a reboot keeps the history. Python 3 stdlib only.
import html, json, os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = os.environ.get("MOCK_TOKEN", "")
STORE = os.environ.get("STORE", "/var/lib/site-sms-mock/inbox.json")
try:
    inbox = json.load(open(STORE))
except (OSError, ValueError):
    inbox = []


def save():
    with open(STORE + ".tmp", "w") as f:
        json.dump(inbox, f)
    os.replace(STORE + ".tmp", STORE)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/inbox.json":
            return self._send(200, inbox)
        if self.path in ("/", "/inbox"):
            rows = "".join("<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (html.escape(m["at"]), html.escape(", ".join(m["to"])),
                           html.escape(m["text"])) for m in inbox)
            page = ("<!doctype html><meta http-equiv=refresh content=5><title>Site SMS inbox (mock SMSEagle)</title>"
                    "<style>body{font:16px sans-serif;margin:24px}td,th{padding:6px 12px;border-bottom:1px solid #ddd;text-align:left}</style>"
                    "<h2>Site SMS inbox (mock SMSEagle)</h2><p>%d SMS, newest first, refreshes every 5 s. Times UTC.</p>"
                    "<table><tr><th>Received</th><th>To</th><th>Text</th></tr>%s</table>") % (len(inbox), rows)
            return self._send(200, page, "text/html")
        self._send(404, {"message": "not found"})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path != "/api/v2/messages/sms":
            return self._send(404, {"message": "not found"})
        if not TOKEN or self.headers.get("access-token", "") != TOKEN:
            return self._send(401, {"message": "Unauthorized"})
        try:
            req = json.loads(body)
        except ValueError:
            return self._send(400, {"message": "bad json"})
        to = req.get("to") or []
        if not to or not req.get("text"):
            return self._send(400, {"message": {"recipients": "One of parameters: to, contacts, groups is required."}})
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        inbox.insert(0, {"at": at, "ts": time.time(), "to": [str(n) for n in to], "text": str(req["text"])})
        del inbox[500:]
        save()
        print("SMS", at, to, req["text"], flush=True)
        self._send(200, [{"status": "queued", "message": "OK", "number": n, "id": int(time.time() * 1000) % 10 ** 9} for n in to])


ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1] if len(sys.argv) > 1 else 18000)), H).serve_forever()
