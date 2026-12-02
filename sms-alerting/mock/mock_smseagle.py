# Lab stand-in for an SMSEagle device (API v2 shape, spec https://www.smseagle.eu/docs/apiv2/openapi.yaml).
# POST /api/v2/messages/sms: checks the access-token header, logs the body, answers SMSResponse.
# GET /metrics: site_ups_on_battery from /state/ups (role "site"), wan_gateway_up 1 (role "wan").
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = os.environ.get("MOCK_TOKEN", "")
ROLE = os.environ.get("ROLE", "site")
seq = [1000]


def log(rec):
    rec["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print("SMSEAGLE-MOCK " + json.dumps(rec), flush=True)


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
        if self.path == "/metrics":
            if ROLE == "wan":
                return self._send(200, "wan_gateway_up 1\n", "text/plain")
            try:
                v = open("/state/ups").read().strip() or "0"
            except OSError:
                v = "0"
            return self._send(200, "site_ups_on_battery %s\n" % v, "text/plain")
        self._send(404, {"message": "not found"})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        tok = self.headers.get("access-token", "")
        if self.path != "/api/v2/messages/sms":
            log({"path": self.path, "result": 404})
            return self._send(404, {"message": "not found"})
        if not TOKEN or tok != TOKEN:
            log({"path": self.path, "result": 401, "token_present": bool(tok)})
            return self._send(401, {"message": "Unauthorized"})
        try:
            req = json.loads(body)
        except ValueError:
            return self._send(400, {"message": "bad json"})
        to = req.get("to") or []
        if not (to or req.get("contacts") or req.get("groups")) or not req.get("text"):
            log({"path": self.path, "result": 400, "body": req})
            return self._send(400, {"message": {"recipients": "One of parameters: to, contacts, groups is required."}})
        out = []
        for n in to:
            seq[0] += 1
            out.append({"status": "queued", "message": "OK", "number": n, "id": seq[0]})
        log({"path": self.path, "result": 200, "access_token_ok": True, "body": req,
             "client": self.client_address[0]})
        self._send(200, out)


ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1] if len(sys.argv) > 1 else 8000)), H).serve_forever()
