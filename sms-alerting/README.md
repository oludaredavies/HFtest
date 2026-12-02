# SMS alerting lab: site Alertmanager to an SMSEagle, through a WAN cut

A Docker Compose lab on one laptop. It proves a site keeps sending SMS when its link to
Grafana Cloud is down, and sends to Grafana Cloud IRM again when the link is back.

| Container | Stands in for |
|---|---|
| `sms-lab-prom` | The site's rule engine (the site tier's Mimir ruler). Three rules: a path test, WAN down, UPS on battery. |
| `sms-lab-am` | The site Alertmanager. Three SMS routes (a real site uses one) plus Grafana Cloud IRM. |
| `sms-lab-native` | Route 1: SMSEagle's own Alertmanager adapter, built from github.com/smseagle/alertmanager-sms-calls at a pinned commit. |
| `sms-lab-adapter` | Route 2: `adapter.py`, 44 lines of stdlib Python. |
| `sms-lab-mailpit` | Route 3: SMSEagle's email-to-SMS (an SMTP sink here). |
| `sms-lab-gateway` | An SMSEagle device: API v2 shape, logs every SMS. |
| `sms-lab-wangw` | Something only reachable over the WAN. |

Networks: `sms-lab-site` is internal (the factory LAN, no route out); `sms-lab-wan` is the only way out.

## Why there is no Alloy here

This lab tests the alert path only: rule, Alertmanager, SMS. Nothing in it collects telemetry,
so it has no Alloy. On a real site the collector is the site tier's Alloy, which is Fleet
Managed (see `../site-tier/`); every Alloy in this repo is.

## Run it

Needs Docker with Compose v2, `python3` and `openssl`. Ports used: 127.0.0.1:29090 and 29093 only.

```
./test.sh
```

Starts the lab (`up.sh` writes random lab tokens to `.env`, mode 600, never committed), then:

1. Alert to the gateway on all three routes, LAN only.
2. WAN cut (`wan-cut.sh`): the WAN-down alert still reaches the gateway over the LAN.
3. WAN restore (`wan-restore.sh`): resolved SMS.
4. UPS on battery (a local metric): SMS.

Prints PASS or FAIL per step with timings, ends `ALL PASS`. `./down.sh` removes it all.

By hand: `./up.sh`, then `docker logs -f sms-lab-gateway` shows each SMS as JSON.
UPS event: `echo 1 > state/ups` (back: `echo 0 > state/ups`).

## Add Grafana Cloud IRM

In IRM, create an **Alertmanager** integration and copy its URL. Put `IRM_URL=<url>` in `.env`,
then `./up.sh`. Alertmanager reads the URL from a file and logs it as `<redacted>`. After a WAN
cut, still-firing alerts reach IRM on Alertmanager's next retry.

## On a real site

- Route 1 or 2: point `SMSEAGLE_URL` at the device and use an API v2 token from its web UI
  (API v2 needs SMSEagle software 5.0 or later).
- Route 3: set `smtp_smarthost` to the device and `to:` to `<number>@<device ip>`.
- Not proven here: a real SMSEagle device, its email-to-SMS, and alerts that start and end
  inside a WAN cut reaching IRM.
