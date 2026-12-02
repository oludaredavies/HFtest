# Testing

From a fresh `git clone` of this repository; only the clone was copied to the test machines. Each kit
was run by following its README. Stand-in Grafana Cloud stack; test VMs in one cloud subnet with no
public IPs. site-tier: 01-12-2026, on the folder model. alloy-rollout and sms-alerting: 30-11-2026,
unchanged since.

## site-tier

Two sites, `site-a` and `site-b`, one VM each: Debian 12, 2 vCPU, 8 GB, 30 GB disk. On both VMs
github.com, dl.grafana.com and deb.debian.org were blocked for the whole run.

| Test | Result | Time |
|---|---|---|
| `make-bundle.sh` on a separate machine (macOS, Docker) | PASS: 1.4 GB, 102 packages | 2 min 43 s |
| `setup-cloud.sh`, site-a: parent folder, `All sites`, site folder, 2 rules, dashboard, routing, role, tokens, pipeline | PASS | 6 s (rerun 4 s: everything kept) |
| `setup-cloud.sh --site site-b --threshold 80`: site folder, routing, role, tokens, label on the disk rule | PASS: no new rules, dashboards or pipelines | 4 s |
| `install.sh` from `bundle/`, download hosts blocked | PASS on both | 91 s, 98 s |
| test.sh checks: services, Cloud pull, rules, SMS route, site data, Alloy healthy in Fleet Management with its pipeline applied | PASS 6/6 on both | |
| Folders: an `All sites` rule (`sites: all`) runs on both sites | PASS: 2 shared rules on each | |
| Folders: a rule and a dashboard saved in site-a's folder | PASS: on site-a +8 s; site-b never gets them | |
| That rule fires | PASS: SMS on site-a +90 s, RESOLVED +58 s; site-b: no rule, no SMS | |
| A site's token on the other site's folder | PASS: refused (403); own folder and `All sites` read | |
| Per-site threshold label: `threshold_site_b` = 80 on the shared disk rule | PASS: site-b runs 80, site-a 90 | |
| A rule in site-a's folder with the disk rule's `rule_key` | PASS: replaced there +13 s, back +26 s; site-b kept the shared rule | |
| A: threshold changed in Cloud (box on site-a, label on site-b) | PASS: on site +17 s and +25 s, SMS +77 s on both | |
| D: site admin signs in; anonymous viewer cannot write; folder and dashboard in Local; silence; edit to a From Cloud dashboard | PASS 5/5 on both: edit put back 8 s and 16 s after the save | |
| B: WAN cut | PASS on both: SMS +82 s and +74 s; site Grafana live; Local work kept | 180 s cut |
| C: WAN restored | PASS on both: pull +32 s; Cloud has every sample and log line from the cut +103 s and +105 s; Local work kept | |
| Whole `test.sh` | ALL PASS 21/21 on both | 432 s, 443 s |
| `test.sh --fleet`: pipeline edit in Fleet Management | PASS: running on the VM 57 s after the save | |
| `sudo reboot`, `test.sh --after-reboot` | PASS 10/10: services, pull, Fleet, Local dashboard and silence kept. Boot timings not taken this run | |
| `uninstall.sh` | PASS on both: no units, binaries, configs, data, users, firewall chain or listeners left | 36 s, 38 s |
| `setup-cloud.sh --remove`, site folder not empty | PASS: folder kept, says what it holds; `site.env` kept; rerun after emptying it deletes the folder | 10 to 49 s |
| `setup-cloud.sh --remove`, last site | PASS: every Cloud object gone, checked one by one | 25 s |

Cloud edits were saved through the API, the same saves the rule editor makes.
Not run on 01-12-2026: a reboot with no WAN (passed 30-11-2026: Alloy ran from its cached Fleet
pipeline 10 s after boot), boot timings (30-11-2026: Grafana up 20 s after boot, first pull 32 s).
Found and fixed during the run: `--remove` deleted `site.env` even when it kept a folder, so the
rerun needed `--stack` and `--site`; retested after the fix.

## alloy-rollout

2 Windows Server 2022 (workgroup), 2 Debian 12.

| Test | Result | Time |
|---|---|---|
| `fleet-pipelines.py up` | PASS: 2 pipelines | 0.6 s |
| `install-alloy-linux.sh`, one server | PASS | 18 s |
| Ansible playbook, one server, grafana.grafana from Galaxy, ansible-core 2.17 | PASS: failed=0, env file 0640 root:alloy | 50 s |
| `install-alloy.ps1`, 2 servers from one, Windows PowerShell 5.1 | PASS: 2 hosts, 2 OK | 81 s; rerun 98 s |
| Same, PowerShell 7.7, over the installed Alloy | PASS: 2 hosts, 2 OK | 99 s; rerun 78 s |
| `fleet-pipelines.py status` | PASS: 4 of 4 healthy, pipeline applied | |
| Data in Grafana Cloud | PASS: metrics and logs from all 4, with `site` | |
| Pipeline edit in Fleet Management reaches every server | PASS 4/4 | 5, 6, 14 and 21 s |
| Remove: Windows `uninstall.exe /S`, Linux `apt-get remove`, `fleet-pipelines.py down --collectors` | PASS: no service, no registry key, no collectors or pipelines | |

Not tested: AD domain and the GPO itself (`gpo-startup.ps1`), NinjaOne, Windows Event Forwarding,
more than 2 Windows servers.

## sms-alerting

macOS, Docker Desktop.

| Test | Result | Time |
|---|---|---|
| `./test.sh`: alert to the gateway on both webhook adapters and email-to-SMS | PASS | 81 s first SMS (includes image build) |
| WAN cut: WAN-down SMS over the LAN | PASS | 24 s after the cut |
| WAN restore: resolved SMS | PASS | 59 s after the restore |
| UPS on battery SMS | PASS | 31 s |
| `./down.sh` | PASS: no containers or networks left | |

Not tested here: the IRM route (needs an IRM integration URL in `.env`), a real SMSEagle device.

## Lints

Same checks as `.github/workflows/ci.yml`.

| Tool | Files | Result |
|---|---|---|
| shellcheck | every `*.sh` | clean (after fixes) |
| PSScriptAnalyzer 1.25.0 | `alloy-rollout/*.ps1` | clean (after typing `$Credential` as `[pscredential]`; Windows retested) |
| ansible-lint | `alloy-rollout/ansible/alloy.yml` | clean, production profile |
| `alloy fmt` v1.22.0 | every `*.alloy` | clean (after `alloy fmt -w`) |
| amtool check-config | `sms-alerting/alertmanager.yml` | SUCCESS |
| promtool | `sms-alerting/prometheus/*.yml`; site-tier rules as loaded on the VM | SUCCESS |
| mimirtool rules check, lint | site-tier rules as loaded on the VM | SUCCESS |
| python3 -m py_compile | every `*.py` | clean |
| docker compose config | `sms-alerting/docker-compose.yml` | valid |

`.github/workflows/ci.yml` was run locally with act 0.2.99 (ubuntu-latest image, amd64 emulation on
Apple silicon): `shell-python`, `ansible` and `alloy-prometheus` jobs succeeded. The `powershell` job
could not run there (the emulated filesystem fails to unpack PowerShell); PSScriptAnalyzer itself ran
on Windows, above.

01-12-2026: shellcheck, python syntax, `alloy fmt` v1.22.0, amtool, promtool, docker compose config and
ansible-lint re-run locally on the fresh clone: clean. PSScriptAnalyzer was not re-run locally (the
`.ps1` files did not change); it runs in the workflow on GitHub.
