# Start here

Test kit for one site VM, against your own Grafana Cloud stack. About 30 minutes.
Open `site-tier/TEST-GUIDE.md`. Three steps:

1. Set up Cloud: `./setup-cloud.sh` (any Mac or Linux with python3).
2. Install on one Debian 12 VM (2 vCPU, 8 GB RAM, 30 GB disk): `sudo ./install.sh`.
3. Test: `sudo ./test.sh`.

VM with no internet? Build `bundle/` once, on a machine with internet and Docker:
`./make-bundle.sh` (1.4 GB, not in this repo). Do it before you copy the folder to the VM.

`alloy-rollout/` and `sms-alerting/` are separate kits. This test does not need them.
