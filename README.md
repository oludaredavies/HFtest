# Site observability kits for Grafana Cloud

Three kits for running Grafana Cloud across many sites: a local tier that keeps each site alerting
when its WAN is down, Alloy on every Windows and Linux server, and SMS alerting from the site LAN.
Each one is tested end to end; see [TESTING.md](TESTING.md).

| Kit | What it is | Runs on |
|---|---|---|
| [`site-tier/`](site-tier/) | One VM per site: Mimir, Loki, Tempo, Grafana, Alloy, SMS adapter. Configured from Grafana Cloud; keeps alerting by SMS with no WAN. | Debian 12 VM |
| [`alloy-rollout/`](alloy-rollout/) | Grafana Alloy on many Windows and Linux servers, all Fleet Managed. WinRM script, GPO startup script, Linux script, Ansible. | Windows Server, Debian/Ubuntu |
| [`sms-alerting/`](sms-alerting/) | A laptop lab: site Alertmanager to an SMSEagle (three routes) and Grafana Cloud IRM, through a WAN cut. | Docker |

## Quick start

**site-tier** (about 30 minutes, your VM and your stack):

```
cd site-tier
./make-bundle.sh            # once, on a machine with internet and Docker: bundle/ for an offline VM
./setup-cloud.sh            # Cloud side: asks for stack, admin token, site, SMS number, site admin
scp -r ../site-tier <vm>:   # then on the VM:
sudo ./install.sh && sudo ./test.sh
```

**alloy-rollout**: fill in `config.alloy`, `python3 fleet-pipelines.py up`, then on Windows
`.\install-alloy.ps1 -HostsFile .\hosts.txt -Site <site>`, on Linux `install-alloy-linux.sh` or the
Ansible playbook, then `python3 fleet-pipelines.py status`.

**sms-alerting**: `cd sms-alerting && ./test.sh`.

Each kit's README has the full steps.

## Managed from Grafana Cloud, and what is not

| Managed in Grafana Cloud | Managed on site |
|---|---|
| Alert rules and thresholds: written once in the `All sites` folder, or in a site's own folder | The site Grafana's one local admin (set at setup) |
| SMS routing: one contact point and one notification policy branch per site | The site Grafana's "Local" folder: the admin's own dashboards and folders |
| Site dashboards: the site's folder, and those tagged `sites-all` (the site Grafana's "From Cloud" folder; edits on site are put back) | Silences on the site Alertmanager |
| Every Alloy's collection pipeline (Fleet Management): site VMs, Windows and Linux servers | The SMSEagle device and its API token (never in Cloud) |
| Tokens: one read-only sync token and one Alloy token per site | The bootstrap `config.alloy` on each server (registers with Fleet Management, nothing else) |

Every Alloy in this repository is Fleet Managed. The `sms-alerting` lab has no Alloy: it tests the
alert path only and collects nothing.

## Folders and labels (site-tier)

One parent folder in Grafana Cloud holds `All sites` and one folder per site. A site runs its own
folder, plus the `All sites` rules whose `sites` label names it.

| Rule | Folder | Labels | Runs on |
|---|---|---|---|
| Site cannot reach Grafana Cloud | All sites | `sites: all` | Every site |
| Site VM disk used above threshold (90) | All sites | `sites: all`, `threshold_site_b: 80` | Every site at 90, site-b at 80 |
| Freezer door open | Site-a | none | site-a only |

`setup-cloud.sh` creates `All sites` once and a folder for each site it adds. A new site adds its
folder, SMS routing and tokens; rules, dashboards and pipelines: none. Removing a site deletes its
folder only if it is empty. The full table and the limits are in
[site-tier/README.md](site-tier/README.md).

## Tested, and not tested

Tested from a fresh clone of this repository, following each README, against a Grafana Cloud stack:
site-tier on 01-12-2026 (two sites, Debian 12, no internet beyond Grafana Cloud), alloy-rollout and
sms-alerting on 30-11-2026 (Debian 12, Windows Server 2022 with PowerShell 5.1 and 7.7, Docker on
macOS). Timings and results: [TESTING.md](TESTING.md).

Not tested: an Active Directory domain and the Group Policy itself, a push from NinjaOne, Windows
Event Forwarding, a real SMSEagle device and its email-to-SMS, more than two Windows servers at once,
more than two sites, the Grafana Cloud UI screens (the tests made the same saves through the API), a
stack without custom roles.

## Not in this repository

- `site-tier/bundle/` (1.4 GB of pinned binaries and packages). Build it with `make-bundle.sh`.
- Tokens, `site.env`, `site.secrets`, `.env`: written at run time, ignored by `.gitignore`.

## Licence

Apache-2.0. See [LICENSE](LICENSE).
