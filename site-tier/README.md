# Site tier: a site that keeps alerting with no WAN, configured from Grafana Cloud

One Debian 12 VM per site runs Mimir, Loki, Tempo, Grafana, Alloy and an SMS adapter. Alert rules,
SMS routing, dashboards and the Alloy pipeline are managed in Grafana Cloud and pulled every 30 s.
With the WAN down the site keeps evaluating its rules and sending SMS; when it returns, Cloud fills the gap.

Follow **[TEST-GUIDE.md](TEST-GUIDE.md)**: three steps on your own VM and your own stack.

## Folders and labels

One parent folder in Grafana Cloud, "Site tier". Inside it:

| Folder | You put in it | Runs on |
|---|---|---|
| `All sites` | Rules written once, with a `sites` label. Dashboards tagged `sites-all` | The sites the label names |
| One folder per site, named after the site | That site's own rules and dashboards. No label | That site only |

A site runs its own folder, plus the All sites rules that name it. Example:

| Rule | Folder | Labels | Runs on |
|---|---|---|---|
| Site cannot reach Grafana Cloud | All sites | `sites: all` | Every site |
| Site VM disk used above threshold (90) | All sites | `sites: all`, `threshold_site_b: 80` | Every site at 90, site-b at 80 |
| Freezer door open | Site-a | none | site-a only |

In `All sites`:

| You set | Result |
|---|---|
| Rule label `sites` = `all` | Every site runs the rule on its own data |
| Rule label `sites` = `site-a` (or `site-a,site-b`) | Only those sites run it |
| No `sites` label | The rule stays in Cloud |
| Rule label `threshold_<site>` = a number | That site uses the number. Every other site uses the rule's threshold box |
| Dashboard tag `sites-all` | Every site Grafana shows it, in "From Cloud" |

In a site's folder: save the rule or dashboard there. Nothing else to set.

- A hyphen in a site name is an underscore in the label name: site `site-a`, label `threshold_site_a`.
- Replace an All sites rule on one site: put a rule in the site's folder and give both the label
  `rule_key` = the same word. That site runs its own rule only.
- Write the query with no site in it. On site it runs on that site's data only.
- `setup-cloud.sh` creates `All sites` once and a folder for each site it adds. `--remove` deletes a
  site's folder only if it is empty; otherwise it keeps it and says what is in it.

## Managed from Grafana Cloud, and what is not

| Managed in Grafana Cloud | Managed on site |
|---|---|
| Alert rules and thresholds: written once in `All sites`, or in the site's own folder | The site Grafana's one local admin (set at setup; password never stored in Cloud or on disk) |
| SMS routing: one contact point and one notification policy branch per site | The "Local" folder: the admin's own dashboards and folders. site-sync never touches it |
| Dashboards: the site's folder and those tagged `sites-all` (site folder "From Cloud"; an edit on site is put back on the next pull) | Silences on the site Alertmanager |
| The Alloy pipeline: one Fleet Management pipeline for every site tier VM | The bootstrap `config.alloy` (registers with Fleet Management, nothing else) |
| Tokens: one read-only sync token and one Alloy token per site, revoked per site | The SMSEagle device and its API token (never in Cloud) |
| | Stored metrics, logs and traces on the VM, and the alerts it sends |

Limits:

- A site's sync token reads two folders, `All sites` and its own, and the whole notification policy
  tree with every contact point. Read only. Another site's folder is refused. It can also query the
  stack's two Cloud data sources (the test uses that). Nothing else.
- Cloud also evaluates each rule. In `All sites` it uses the box value for every site and does not
  apply `threshold_<site>`. A rule in a site's folder it runs on every site's data, unless the query
  names the site. So Cloud's alert state can differ from the site's. Only the site sends SMS;
  Cloud's copy goes to your default notification policy.
- A typo in `sites` keeps the rule off the site, with no error. `sudo ./test.sh --folders` lists what
  the site took. A `threshold_<site>` that is not a number stops that site's rule updates; it keeps
  its last good rules.
- Only rules saved directly in the two folders count. A subfolder is not read.
- SMS routing stays per site: the numbers differ per site.
- A rule must be one query, then reduce, then threshold (what the rule editor saves by default).

## Files

| File | What it does |
|---|---|
| `setup-cloud.sh` | Step 1, Cloud side. First site: the parent folder, `All sites` with its rules and dashboard, the Fleet pipeline. Every site: its folder, sync role, SMS routing and tokens. `--threshold <n>` sets the site's own number. `--remove` deletes the site; the last site removed takes the shared objects with it. |
| `make-bundle.sh` | Builds `bundle/`: every binary and Debian package, pinned, for a VM with no internet. |
| `install.sh` | Step 2, on the VM, as root. |
| `test.sh` | Step 3: folders and labels, threshold change, site admin, WAN cut, restore; `--folders`, `--after-reboot`, `--fleet`. |
| `uninstall.sh` | Leaves the VM as it was. |
| `config/`, `lib/` | Configs and the Python helpers (standard library plus PyYAML). |

## The offline bundle

`bundle/` (1.4 GB: Mimir, Loki, Tempo, Alloy, Grafana and 100 or so Debian packages) is not in this
repository. Build it with `./make-bundle.sh` on any machine with internet and Docker.
Versions are pinned in `lib/versions.sh`.
