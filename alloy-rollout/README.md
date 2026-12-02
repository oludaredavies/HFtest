# Alloy rollout: Windows and Linux servers, all Fleet Managed

Every server gets the same small bootstrap (`config.alloy`). It only registers Alloy with
Grafana Cloud Fleet Management. Fleet Management sends the real collection config
(`pipelines/`), matched on the `os`, `org` and `site` attributes. Change a pipeline once in
Fleet Management; every matching server applies it on its next poll (60 s).

| File | What it does |
|---|---|
| `config.alloy` | Bootstrap for every server. Three placeholders to fill in. |
| `fleet-pipelines.py` | Loads `pipelines/*.alloy` into Fleet Management; `status` checks every server. Python 3 stdlib. |
| `install-alloy.ps1` | Windows: installs on many servers from one box over WinRM. No deployment tool. |
| `hosts.txt.example` | Host list for `install-alloy.ps1`. |
| `gpo-startup.ps1` | Windows: the same install as a Group Policy computer startup script. |
| `install-alloy-linux.sh` | Linux: one Debian or Ubuntu server, from apt.grafana.com. |
| `ansible/` | Linux: many servers with the `grafana.grafana` collection's `alloy` role. |

## 1. Grafana Cloud: two access policies

**Administration > Users and access > Cloud access policies**, realm: your stack.

- `alloy-collectors`: `metrics:write`, `logs:write`, `fleet-management:read`. One token; it goes on every server.
- `alloy-fleet-admin`: `fleet-management:read`, `fleet-management:write`. For `fleet-pipelines.py` only.

From your stack's page on grafana.com note: Fleet Management URL and stack id (**Connections >
Collector > Fleet Management > API**), Prometheus remote write URL and user id, Loki URL and user id.

## 2. Fill in config.alloy

Replace `<FLEET_MANAGEMENT_URL>`, `<STACK_ID>` and `<ORG>` (a short name for your estate, e.g.
`acme`). Nothing secret goes in this file.

## 3. Load the pipelines

```
export FM_URL=https://fleet-management-prod-<NNN>.grafana.net STACK_ID=<stack id> ORG=<ORG>
export PROM_URL=https://prometheus-prod-<NN>-<region>.grafana.net/api/prom/push PROM_USER=<id>
export LOKI_URL=https://logs-prod-<NNN>.grafana.net/loki/api/v1/push LOKI_USER=<id>
read -rsp 'alloy-fleet-admin token: ' FM_TOKEN && export FM_TOKEN
python3 fleet-pipelines.py up
```

Creates `<ORG>_windows_hosts` (matches `os="windows", org="<ORG>"`) and `<ORG>_linux_hosts`.
Rerun after any edit to `pipelines/`; it updates in place.

## 4a. Windows, from one admin box (WinRM)

On a Windows box that can reach the servers on TCP 5985 (WinRM is on by default on Windows Server):

1. Put `alloy-installer-windows-amd64.exe` beside the script: from
   https://github.com/grafana/alloy/releases (tested: v1.22.0, `alloy-installer-windows-amd64.exe.zip`, unzip it).
2. Copy `hosts.txt.example` to `hosts.txt`. One server per line, `name` or `name,site`.
3. In PowerShell as an admin:

```
.\install-alloy.ps1 -HostsFile .\hosts.txt -Site site-a
```

It asks for the `alloy-collectors` token (hidden). The token goes into the Alloy service's
registry environment, readable by Administrators and SYSTEM only; never on a command line or
in a file. Workgroup servers: add `-Credential (Get-Credential)`, a bare local account name is
used as `<host>\<name>` on each host. Ends with one row per host and `N hosts, N OK`.

## 4b. Windows, by Group Policy

`gpo-startup.ps1` as a computer startup script. Share layout and GPO path are in the script
header. The site is the computer's AD site unless `-Site` is given.

## 4c. Linux, one server

```
read -rsp 'alloy-collectors token: ' GCLOUD_RW_API_KEY && export GCLOUD_RW_API_KEY
sudo --preserve-env=GCLOUD_RW_API_KEY ALLOY_SITE=site-a sh install-alloy-linux.sh
```

## 4d. Linux, many servers (Ansible)

```
ansible-galaxy collection install grafana.grafana
cp ansible/inventory.ini.example ansible/inventory.ini    # your hosts, alloy_site per host or group
read -rsp 'alloy-collectors token: ' GCLOUD_RW_API_KEY && export GCLOUD_RW_API_KEY
ansible-playbook -i ansible/inventory.ini ansible/alloy.yml
```

## 5. Check

```
python3 fleet-pipelines.py status
```

One line per server: healthy or not, pipeline applied or not. Exit 0 only when every server
with `org=<ORG>` is healthy with its pipeline applied. Data lands under
`job="integrations/windows_exporter"` and `job="integrations/node_exporter"`, label `site`.

## Remove

- A Windows server: `"C:\Program Files\GrafanaLabs\Alloy\uninstall.exe" /S`.
- A Linux server: `sudo apt-get remove -y alloy`.
- Cloud: `python3 fleet-pipelines.py down --collectors` (both pipelines and every `org=<ORG>`
  collector), then delete the two access policies.

Tested and untested: see `../TESTING.md`.
