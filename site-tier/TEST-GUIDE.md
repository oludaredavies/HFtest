# Site tier test kit: test guide

Three steps, about 30 minutes. Your own VM, your own Grafana Cloud stack. Timings below are from our run.

## What runs where

- **Managed from Grafana Cloud:** alert rules and thresholds, SMS routing, the site's dashboards
  (folder "From Cloud"), and the site Alloy's collection pipeline (Fleet Management). Change them in
  Cloud; the site pulls them every 30 s and keeps the last good copy when the WAN is down.
- **Folders, and write once.** One parent folder in Cloud, "Site tier". In it, `All sites` holds the
  rules written once: a rule goes to the sites its `sites` label names (`all`, or a list), and one
  site's own number is a label on the same rule, `threshold_<site>`. Each site also has its own
  folder: what you save there runs on that site only, no label. Dashboards: the site's folder, plus
  any tagged `sites-all`. [README.md](README.md) has the tables, an example and the limits.
- **Managed on site:** the site Grafana's one local admin (set in step 1), the "Local" folder,
  silences. site-sync never touches Local.
- **Every Alloy is Fleet Managed.** The VM's Alloy has only a bootstrap file (`config/config.alloy`).
  Fleet Management sends its pipeline (`config/pipeline.alloy`). With no WAN at boot it starts from the
  last pipeline Fleet sent.

## You need

- One VM: Debian 12, amd64, 2 vCPU, 8 GB RAM, 30 GB disk. SSH and sudo.
- From the VM: outbound HTTPS (443) to your stack's `*.grafana.net` endpoints. Nothing inbound from the internet.
- From your desk to the VM: ports 3000 (site Grafana) and 18000 (SMS inbox).
- No SMSEagle yet: fine. The kit runs a stand-in with an inbox page.

## Before step 1: one admin token

In Grafana Cloud: **Administration > Users and access > Cloud access policies > Create access policy**.

- Realm: your stack.
- Scopes: `stacks: Read`, `accesspolicies: Read, Write, Delete`, `stack-service-accounts: Write`, `fleet-management: Read, Write`. Not listed? Use **Add scope**.
- Create, then **Add token**, expiry 1 day. Copy it.

The kit makes its own narrow tokens from it. Delete this policy after the test.

## Offline bundle

The VM needs no internet beyond Grafana Cloud if you build `bundle/` first. On one machine with
internet and Docker (or a Debian 12 box): `./make-bundle.sh`. It downloads every binary and package,
pinned, into `bundle/`: 1.4 GB, 2 min 43 s. Skip it if the VM has internet: `install.sh` downloads instead.

## Step 1: Cloud side (once, any Mac or Linux with python3 and access to grafana.com)

```
./setup-cloud.sh
```

Asks: stack URL, the token (hidden), site name (default `test-site`), SMS number, the site Grafana
admin username (default `admin`) and password (hidden, 12 characters or more; press Enter and it
generates one and prints it once). 6 s; a rerun 4 s, everything kept. Creates in your stack:

Once, shared by every site:

- Folder `Site tier`, and in it folder `All sites`.
- In `All sites`: rules `Site VM disk used above threshold` (90%) and `Site cannot reach Grafana Cloud`,
  both labelled `sites: all`, and dashboard `Site tier: overview`, tagged `sites-all`.
- One Fleet Management pipeline `site_tier`.

For this site:

- Its own folder, `Site tier / Test-site`, empty. Rules and dashboards you save there run on this site only.
- Contact point `Site tier: test-site SMS` and a notification policy branch `site = test-site`, `tier = site`.
- A read-only role (`All sites` and this site's folder), a service account and token, an Alloy access policy and token.

Writes `site.env` (no secrets) and `site.secrets` (tokens and the admin login, chmod 600). Safe to rerun.
Cloud also runs the two rules and sends them to your default notification policy.

A second site: `./setup-cloud.sh --site site-b` (add `--threshold 80` to give it its own disk number).
It adds only that site's folder, role, SMS routing and tokens: no rules, dashboards or pipelines. Each run writes
`site.env` and `site.secrets` for that site: copy the folder to that site's VM before the next run.

Copy the folder to the VM, bundle included: `scp -r <this folder> <vm>:`. Then delete `site.secrets` on the laptop.

## Step 2: install (on the VM)

```
cd <this folder> && sudo ./install.sh
```

No questions, no internet. 91 s. Shreds `site.secrets` when done; the admin password is not kept on the VM.
Then open `http://<vm>:3000` (site Grafana: no login gives view only; **Sign in** as the admin to edit)
and `http://<vm>:18000/inbox` (SMS).
Real SMSEagle: `sudo SMS=smseagle SMSEAGLE_URL=https://<device> ./install.sh` (asks for its API token).

## Step 3: test (on the VM)

```
sudo ./test.sh
```

Asks for the site admin password (hidden). First checks the services, the config pull, and that the
VM's Alloy is healthy in Fleet Management with its pipeline applied.

| Test | You do | You see | Ours |
|---|---|---|---|
| Folders | Nothing. It lists every Cloud rule and dashboard the site can read, and what the site runs | Each rule with its folder, `sites` label and this site's threshold; `ok` on every line | 3 rules and 2 dashboards, all ok |
| A | When asked: in Cloud, edit the disk rule, threshold 90 to 1, Save. Then back to 90 | FIRING then RESOLVED SMS in the inbox | On site +17 s, SMS +77 s |
| D | Nothing. As the admin it makes a folder and a dashboard in Local, a silence, and edits a From Cloud dashboard | Local work saved; the From Cloud edit put back | 5 of 5; edit put back 8 s after the save |
| B | Nothing. It blocks all traffic leaving the VM except the local network | SMS "Site cannot reach Grafana Cloud"; site Grafana still live; Local dashboard still there | SMS +82 s; newest metric 10 s old |
| C | Nothing. It restores the network | Site pulls config; Cloud fills the gap; Local dashboard still there | Pull +32 s; Cloud has 10 of 10 samples and 68 of 68 log lines +103 s |

Ends `ALL PASS` or names what failed. Ours: ALL PASS, 21 of 21, 432 s. By hand: `sudo ./test.sh --wan-cut`, `sudo ./test.sh --restore`.

### Folders and labels, by hand

`sudo ./test.sh --folders` at any time lists what this site took from Cloud. Try, in Cloud:

1. **A rule for one site.** New alert rule, folder `Site tier / <Site>`, no `sites` label, Save. Only
   that site runs it. The other sites cannot read that folder.
2. **A rule for every site.** New alert rule, folder `Site tier / All sites`, label `sites` = `all`.
   `sites` = `site-a`: only site-a. No `sites` label: it stays in Cloud.
3. **One site different.** Disk rule > Edit > add label `threshold_<site>` = `80` (hyphens in the
   site name become underscores) > Save. That site runs 80; every other site keeps the box value.
   Remove the label to go back.
4. **Replace a shared rule on one site.** Give the disk rule the label `rule_key` = `disk`. Save a
   rule in the site's folder with the same label. That site runs its own rule only.
5. **A dashboard.** Save it in the site's folder, or tag it `sites-all` in `All sites`. It appears in
   the site's "From Cloud" folder.

Ours, two sites: site A ran the 2 shared rules plus a rule and a dashboard saved in its own folder; site B ran the 2
shared rules only, the disk rule at its own 80, and was refused site A's folder (403). The rule in site
A's folder fired there alone: on site +8 s, SMS +90 s; site B, same query, no rule and no SMS. A rule in
site A's folder with the disk rule's `rule_key` replaced it there in 13 s; site B kept the shared rule.

Two more, any time after step 3:

- **Reboot:** `sudo reboot`, then `sudo ./test.sh --after-reboot`. Services, config pull, Alloy in
  Fleet, the Local dashboard and the silence. Ours: ALL PASS (01-12-2026). Timed on 30-11-2026: Grafana up 20 s after boot, first pull 32 s; with no WAN at boot, Alloy ran from its cached pipeline 10 s after boot.
- **Fleet pipeline edit:** `sudo ./test.sh --fleet`, then in Cloud: **Connections > Collector >
  Fleet Management > Remote configuration > site_tier > Edit**, change `scrape_interval`
  from `"15s"` to `"30s"`, Save. It times the edit until the VM's Alloy runs it. Ours: running on the VM 57 s after the save (Alloy asks Fleet every 60 s).
  Set it back the same way, or rerun `./setup-cloud.sh`.

## Remove

- VM: `sudo ./uninstall.sh` (38 s).
- Cloud: `./setup-cloud.sh --remove` (10 to 49 s, asks for the admin token). It removes this site. Its folder goes only
  if it is empty; otherwise the script keeps it and says what it holds. `All sites`, its rules and dashboard, the
  parent folder and the pipeline go with the last site. Then delete the admin access policy.
