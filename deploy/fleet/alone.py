"""Monitoring on one server: what deploy/install.sh sets up when asked (MONITORING=1 the first time, or MONITORING=grafana
for Grafana too; afterwards whenever /etc/texloom/monitoring.toml is there, which says what). The same numbers, alert
rules and dashboard as a cluster's (fleet/monitoring.py), for this machine alone: Prometheus watching the machine
(node_exporter), its relay and, if it's here, its PostgreSQL; Alertmanager emailing alerts, if given an address; and
Grafana with TeXLoom's dashboard, if asked for (about 250 MB of memory, against 60 MB at first for Prometheus and the
exporters: scripts/rehearse_deploy.py --monitoring). Each listens on 127.0.0.1 only: an SSH tunnel reaches it
(INSTALL.md, "Monitoring").

Run on the server as root, from deploy/ (install.sh does):  DATABASE=postgresql|sqlite|external python3 -m fleet.alone
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

from .common import EXPORTER_PORTS, HERE
from .machines import File, put_script
from .monitoring import PG_RENAMED, TEXTFILES, UNITS_WATCHED, alertmanager_conf, grafana_files, grafana_script

CONF = Path("/etc/texloom/monitoring.toml")
GRAFANA_PASSWORD = Path("/etc/texloom/grafana-admin")

TEMPLATE = """# Monitoring on this server (INSTALL.md, "Monitoring"): change it here, then run deploy/install.sh again.

# How long Prometheus keeps its numbers, and at most how much disk they may take
retention = "30d"
retention_size = "2GB"

# Grafana, with TeXLoom's dashboard (about 250 MB of memory). Without it, Prometheus's own page draws any number.
grafana = @GRAFANA@

# Alerts by email (Alertmanager), e.g.:
# email_to = "you@example.org"
# smtp = "smtp.example.org:587"
# smtp_user = "alerts@example.org"
# smtp_password_file = "/etc/texloom/smtp-password"   # (root's alone: chmod 600)
# email_from = "texloom-alerts@example.org"
"""

# what only a cluster has: a panel showing nothing else is left out of one server's dashboard
CLUSTER_ONLY = ("patroni_", "etcd_", "redis_", 'device="texloom"')

APT = ("DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "
       "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold")


def relay_address() -> str:
    """Where this server's relay listens (its settings' host and port), for Prometheus to read its /metrics."""
    try:
        conf = tomllib.loads(Path("/etc/texloom/texloom.toml").read_text())
    except (OSError, tomllib.TOMLDecodeError):
        conf = {}
    return f"{conf.get('host', '127.0.0.1')}:{conf.get('port', 8787)}"


def dashboard(pg: bool) -> str:
    """The cluster's dashboard, without the panels that only a cluster fills (and PostgreSQL's, without one here), the
    rest laid out again without gaps."""
    d = json.loads((HERE / "monitoring" / "dashboard.json").read_text())

    def keep(p: dict) -> bool:
        exprs = [t.get("expr", "") for t in p.get("targets", [])]
        return not exprs or not all(any(x in e for x in CLUSTER_ONLY) or (not pg and "pg_" in e) for e in exprs)
    panels = [p for p in d["panels"] if keep(p)]
    panels = [p for i, p in enumerate(panels)  # (a row left with nothing under it goes too)
              if p["type"] != "row" or (i + 1 < len(panels) and panels[i + 1]["type"] != "row")]
    for p in panels:  # (the summary's six, one line)
        if p["type"] == "stat":
            p["gridPos"]["w"] = 4
    x = y = line = 0
    for p in panels:
        g = p["gridPos"]
        if p["type"] == "row":
            y += line
            g.update(x=0, y=y)
            if p["title"] == "PostgreSQL, etcd, Valkey":
                p["title"] = "PostgreSQL"
            x, y, line = 0, y + 1, 0
            continue
        if x + g["w"] > 24:
            x, y, line = 0, y + line, 0
        g.update(x=x, y=y)
        x, line = x + g["w"], max(line, g["h"])
    d["panels"] = panels
    return json.dumps(d, indent=1) + "\n"


def main() -> int:
    database = os.environ.get("DATABASE", "sqlite")
    if not CONF.exists():
        CONF.write_text(TEMPLATE.replace("@GRAFANA@", "true" if os.environ.get("MONITORING") == "grafana" else "false"))
        CONF.chmod(0o600)
    mo = tomllib.loads(CONF.read_text())
    pg = database == "postgresql"  # (a PostgreSQL on this machine; a hosted one is its host's to watch)
    email = bool(mo.get("email_to"))
    grafana = bool(mo.get("grafana"))
    host = socket.gethostname().split(".")[0]

    def job(name: str, address: str) -> str:
        return (f"  - job_name: {name}\n    static_configs:\n      - targets: ['{address}']\n        labels: {{machine: {host}}}\n"
                + (PG_RENAMED if name == "postgresql" else ""))
    node = (f"--web.listen-address=127.0.0.1:{EXPORTER_PORTS['prometheus-node-exporter']} --collector.systemd "
            f"--collector.systemd.unit-include='{UNITS_WATCHED}' --collector.textfile.directory={TEXTFILES}")
    plain = [  # (written before the packages are installed, which then keep them: nothing listens beyond the machine)
        File("/etc/default/prometheus", "# Written by deploy/install.sh (/etc/texloom/monitoring.toml)\n"
             f'ARGS="--web.listen-address=127.0.0.1:9090 --storage.tsdb.retention.time={mo.get("retention", "30d")} '
             f'--storage.tsdb.retention.size={mo.get("retention_size", "2GB")}"\n'),
        File("/etc/default/prometheus-node-exporter", f'# Written by deploy/install.sh\nARGS="{node}"\n'),
        File("/etc/prometheus/texloom-alerts.yml", (HERE / "monitoring" / "alerts.yml").read_text()),
        File("/etc/prometheus/prometheus.yml", "# Written by deploy/install.sh (/etc/texloom/monitoring.toml): what Prometheus "
             "watches. Changes here are replaced.\nglobal:\n  scrape_interval: 15s\n  evaluation_interval: 15s\n"
             "rule_files:\n  - /etc/prometheus/texloom-alerts.yml\n"
             + ("alerting:\n  alertmanagers:\n    - static_configs:\n        - targets: ['127.0.0.1:9093']\n" if email else "")
             + "scrape_configs:\n" + job("node", f"127.0.0.1:{EXPORTER_PORTS['prometheus-node-exporter']}")
             + job("relay", relay_address())
             + (job("postgresql", f"127.0.0.1:{EXPORTER_PORTS['prometheus-postgres-exporter']}") if pg else ""))]
    packages = ["prometheus", "prometheus-node-exporter"]
    units = ["prometheus-node-exporter", "prometheus"]
    after = ""
    if pg:  # (the exporter as the system's prometheus user, through the socket: a role of that name, no password)
        plain.append(File("/etc/default/prometheus-postgres-exporter", "# Written by deploy/install.sh\n"
                          "DATA_SOURCE_NAME='postgresql:///postgres?host=/var/run/postgresql'\n"
                          f'ARGS="--web.listen-address=127.0.0.1:{EXPORTER_PORTS["prometheus-postgres-exporter"]}"\n'))
        packages.append("prometheus-postgres-exporter")
        units.append("prometheus-postgres-exporter")
        after += ("cd /tmp && [ \"$(runuser -u postgres -- psql -tAc \"SELECT 1 FROM pg_roles WHERE rolname='prometheus'\")\" = 1 ] "
                  "|| runuser -u postgres -- psql -qc 'CREATE ROLE prometheus LOGIN IN ROLE pg_monitor'\n")
    secret: list[File] = []
    if email:
        plain.append(File("/etc/default/prometheus-alertmanager", "# Written by deploy/install.sh\n"
                          'ARGS="--web.listen-address=127.0.0.1:9093 --cluster.listen-address="\n'))
        secret.append(alertmanager_conf(SimpleNamespace(monitoring=mo, path=CONF, name=os.environ.get("DOMAIN", host))))
        packages.append("prometheus-alertmanager")
        units.append("prometheus-alertmanager")
    script = "set -euo pipefail\n" + put_script(plain) + f"{APT} {' '.join(packages)} >/dev/null\n" + after + put_script(secret)
    if grafana:
        if not GRAFANA_PASSWORD.exists():
            GRAFANA_PASSWORD.write_text(secrets.token_urlsafe(18) + "\n")
            GRAFANA_PASSWORD.chmod(0o600)
        script += grafana_script() + put_script(grafana_files(GRAFANA_PASSWORD.read_text().strip(), dashboard(pg)))
        units.append("grafana-server")
    gone = [u for u in ("prometheus-alertmanager", "grafana-server") if u not in units]  # (asked for once, not now)
    script += ("systemctl daemon-reload\n" + "".join(f"systemctl enable -q {u}\nsystemctl restart {u}\n" for u in units)
               + "".join(f"if systemctl is-enabled -q {u} 2>/dev/null; then systemctl disable -q --now {u}; fi\n" for u in gone)
               + "for i in $(seq 60); do curl -sf http://127.0.0.1:9090/-/ready >/dev/null && exit 0; sleep 1; done\n"
                 "echo \"Prometheus isn't ready: journalctl -u prometheus\" >&2; exit 1\n")
    done = subprocess.run(["bash", "-c", script])
    if done.returncode == 0:
        print("    monitoring: Prometheus" + (", Alertmanager (alerts to " + mo["email_to"] + ")" if email else "")
              + (", Grafana (admin's password in " + str(GRAFANA_PASSWORD) + ")" if grafana else "")
              + f"; on 127.0.0.1 only ({CONF})")
    return done.returncode


if __name__ == "__main__":
    sys.exit(main())
