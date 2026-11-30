"""Optional monitoring: exporters on every machine, Prometheus, Alertmanager and Grafana on one."""

from __future__ import annotations

import json

from .common import EXPORTER_PORTS, HERE, Problem, say
from .doors import CERT_EXPIRY
from .machines import File, Remote, put_script
from .settings import Cluster, Machine

UNITS_WATCHED = r"(texloom.*|etcd|nginx|wg-quick@texloom|prometheus.*|grafana-server)\.service"

TEXTFILES = "/var/lib/prometheus/node-exporter"  # numbers node_exporter passes on from files (a door's certificate)

CERT_METRIC = "#!/bin/sh\n# Written by deploy/cluster.py: this door's certificate's expiry, for Prometheus (node_exporter's " \
    "textfile collector)\n" + CERT_EXPIRY + f"""[ -n "$end" ] || exit 0
printf '# HELP texloom_certificate_expiry_seconds when the door'"'"'s certificate expires\\n# TYPE texloom_certificate_expiry_seconds gauge\\ntexloom_certificate_expiry_seconds %s\\n' "$end" > {TEXTFILES}/texloom-cert.prom.new
mv {TEXTFILES}/texloom-cert.prom.new {TEXTFILES}/texloom-cert.prom
"""

CERT_TIMER = """[Unit]
Description=The door's certificate's expiry, for Prometheus (deploy/cluster.py)

[Timer]
OnBootSec=5min
OnUnitActiveSec=6h

[Install]
WantedBy=timers.target
"""

CERT_SERVICE = """[Unit]
Description=The door's certificate's expiry, for Prometheus (deploy/cluster.py)

[Service]
Type=oneshot
ExecStart=/usr/local/lib/texloom/cert-metric
"""

AFTER_WG = """# Written by deploy/cluster.py: it listens on the WireGuard address, so it starts after WireGuard (and tries again)
[Unit]
After=wg-quick@texloom.service
Wants=wg-quick@texloom.service

[Service]
Restart=always
RestartSec=5
"""


def step_exporters(c: Cluster, r: Remote) -> None:
    """Each part's numbers for Prometheus, on this machine's WireGuard address: node_exporter (the machine, and whether
    each of the cluster's services is running), PostgreSQL's and Valkey's exporters. Patroni, etcd and the relays
    have their own /metrics."""
    m, s = r.m, c.secrets
    node = f"--web.listen-address={m.wg}:{EXPORTER_PORTS['prometheus-node-exporter']} --collector.systemd --collector.systemd.unit-include='{UNITS_WATCHED}' " \
           f"--collector.textfile.directory={TEXTFILES}"
    files = [File("/etc/default/prometheus-node-exporter", f'# Written by deploy/cluster.py\nARGS="{node}"\n')]
    units = ["prometheus-node-exporter"]
    if m.has("postgresql"):
        files.append(File("/etc/default/prometheus-postgres-exporter", "# Written by deploy/cluster.py\n"
                          f"DATA_SOURCE_NAME='postgresql://metrics:{s['pg-metrics']}@127.0.0.1:5432/postgres?sslmode=disable'\n"
                          f'ARGS="--web.listen-address={m.wg}:{EXPORTER_PORTS["prometheus-postgres-exporter"]}"\n', "640", "root:prometheus"))
        units.append("prometheus-postgres-exporter")
    if m.has("valkey"):
        files.append(File("/etc/default/prometheus-redis-exporter", "# Written by deploy/cluster.py\n"
                          f"REDIS_ADDR=redis://127.0.0.1:6379\nREDIS_USER=metrics\nREDIS_PASSWORD={s['valkey-metrics']}\n"
                          f'ARGS="--web.listen-address={m.wg}:{EXPORTER_PORTS["prometheus-redis-exporter"]}"\n', "640", "root:prometheus"))
        units.append("prometheus-redis-exporter")
    files += [File(f"/etc/systemd/system/{u}.service.d/texloom.conf", AFTER_WG) for u in units]
    timer = ""
    if m.has("door") and c.certbot:
        files += [File("/usr/local/lib/texloom/cert-metric", CERT_METRIC, "755"),
                  File("/etc/systemd/system/texloom-cert-metric.service", CERT_SERVICE),
                  File("/etc/systemd/system/texloom-cert-metric.timer", CERT_TIMER)]
        timer = "systemctl enable -q --now texloom-cert-metric.timer\nsystemctl start texloom-cert-metric.service\n"
    r.run(put_script(files) + f"install -d -o prometheus -g prometheus {TEXTFILES}\nsystemctl daemon-reload\n"
          + "".join(f"systemctl enable -q {u}\nsystemctl restart {u}\n" for u in units) + timer)


# PostgreSQL's exporter names its count of transactions without the `_total` a counter's name ends in, and Prometheus
# then notes "might not be a counter" on each rate of it (a warning sign on the dashboard): it is renamed as it's read
PG_RENAMED = ("    metric_relabel_configs:\n      - source_labels: [__name__]\n        regex: pg_stat_database_xact_commit\n"
              "        target_label: __name__\n        replacement: pg_stat_database_xact_commit_total\n")


def prometheus_conf(c: Cluster) -> File:
    def job(name: str, port: int, machines: list[Machine], path: str = "/metrics") -> str:
        targets = "".join(f"      - targets: ['{m.wg}:{port}']\n        labels: {{machine: {m.name}}}\n" for m in machines)
        return (f"  - job_name: {name}\n    metrics_path: {path}\n    static_configs:\n{targets}"
                + (PG_RENAMED if name == "postgresql" else "")) if machines else ""
    email = bool(c.monitoring.get("email_to"))
    return File("/etc/prometheus/prometheus.yml", "# Written by deploy/cluster.py: what Prometheus watches. Changes here are replaced.\n"
                "global:\n  scrape_interval: 15s\n  evaluation_interval: 15s\n"
                "rule_files:\n  - /etc/prometheus/texloom-alerts.yml\n"
                + ("alerting:\n  alertmanagers:\n    - static_configs:\n        - targets: ['127.0.0.1:9093']\n" if email else "")
                + "scrape_configs:\n"
                + job("node", EXPORTER_PORTS["prometheus-node-exporter"], c.machines) + job("relay", 8787, c.of("relay"))
                + job("patroni", 8008, c.of("postgresql"))
                + job("postgresql", EXPORTER_PORTS["prometheus-postgres-exporter"], c.of("postgresql"))
                + job("etcd", 2379, c.of("etcd")) + job("valkey", EXPORTER_PORTS["prometheus-redis-exporter"], c.of("valkey")))


def alertmanager_conf(c: Cluster) -> File:
    mo = c.monitoring
    password = ""
    if pf := mo.get("smtp_password_file"):
        try:
            password = (c.path.parent / pf).expanduser().read_text().strip()
        except OSError as e:
            raise Problem(f"[monitoring] smtp_password_file {pf}: {e.strerror}") from None
    smtp = {"smtp_smarthost": mo["smtp"], "smtp_from": mo.get("email_from") or f"texloom-alerts@{c.name}",
            **({"smtp_auth_username": mo["smtp_user"], "smtp_auth_password": password} if mo.get("smtp_user") else {})}
    return File("/etc/prometheus/alertmanager.yml", "# Written by deploy/cluster.py: where alerts go. Changes here are replaced.\n"
                "global:\n" + "".join(f"  {k}: {json.dumps(v)}\n" for k, v in smtp.items())
                + "route:\n  receiver: email\n  group_by: [alertname]\n  group_wait: 1m\n  repeat_interval: 12h\n"
                f"receivers:\n  - name: email\n    email_configs:\n      - to: {json.dumps(mo['email_to'])}\n        send_resolved: true\n",
                "640", "root:prometheus")

# Grafana's signing key (apt.grafana.com/gpg.key), by its fingerprint: a key served in its place is refused
GRAFANA_KEY = "B53AE77BADB630A683046005963FA27710458545"
# the fingerprint of the first key in an armoured OpenPGP file (no gpg on a minimal Debian): SHA-1 of its public-key packet
FINGERPRINT = r"""import base64, hashlib, sys
lines = [l.strip() for l in open(sys.argv[1])]
armor = lines[lines.index("-----BEGIN PGP PUBLIC KEY BLOCK-----") + 1:]
armor = armor[armor.index("") + 1:] if "" in armor else armor
d = base64.b64decode("".join(l for l in armor if l and not l.startswith(("=", "-----"))))
if d[0] & 0x40:
    o = d[1]
    n, i = (o, 2) if o < 192 else (((o - 192) << 8) + d[2] + 192, 3) if o < 224 else (int.from_bytes(d[2:6], "big"), 6)
else:
    k = (1, 2, 4)[d[0] & 3]
    n, i = int.from_bytes(d[1:1 + k], "big"), 1 + k
key = d[i:i + n]
print(hashlib.sha1(b"\x99" + len(key).to_bytes(2, "big") + key).hexdigest().upper())
"""
GRAFANA_REPO = f"""
install -d -m 755 /etc/apt/keyrings
if [ ! -f /etc/apt/sources.list.d/grafana.list ]; then
  key=$(mktemp); trap 'rm -f "$key"' EXIT
  curl -fsSL https://apt.grafana.com/gpg.key -o "$key"
  fpr=$(python3 - "$key" <<'PY'
{FINGERPRINT}PY
)
  [ "$fpr" = {GRAFANA_KEY} ] || {{ echo "Grafana's key isn't the one expected ($fpr, not {GRAFANA_KEY})" >&2; exit 1; }}
  install -m 644 "$key" /etc/apt/keyrings/grafana.asc
  echo "deb [signed-by=/etc/apt/keyrings/grafana.asc] https://apt.grafana.com stable main" > /etc/apt/sources.list.d/grafana.list
  apt-get update -qq
fi
dpkg -s grafana >/dev/null 2>&1 || {{ apt-get install -y -qq --no-install-recommends grafana >/dev/null && apt-get clean; }}
"""

# Grafana's add-ons other than Prometheus's: it would install some at each start and run each data source's as a
# process of its own (some 850 MB of memory in all on a 2 GB machine; 440 MB without them, and 200 MB less disk)
GRAFANA_UNUSED = ("cloudwatch", "tempo", "loki", "elasticsearch", "influxdb", "jaeger", "mssql", "mysql", "opentsdb",
                  "stackdriver", "zipkin", "graphite", "grafana-azure-monitor-datasource", "grafana-postgresql-datasource",
                  "grafana-pyroscope-datasource", "grafana-testdata-datasource", "grafana-advisor-app",
                  "grafana-exploretraces-app", "grafana-lokiexplore-app", "grafana-metricsdrilldown-app",
                  "grafana-pyroscope-app")


def grafana_script() -> str:
    """Grafana installed from its own repository (its key checked), and the add-ons an earlier install had left removed."""
    return GRAFANA_REPO + "".join(f"rm -rf /var/lib/grafana/plugins/{p}\n" for p in GRAFANA_UNUSED)


def grafana_files(password: str, dashboard: str) -> list[File]:
    """Grafana's settings (on the machine itself only; nothing sent anywhere; its own alerting off: Prometheus's rules
    and Alertmanager do that), Prometheus as its data source, and TeXLoom's dashboard."""
    return [File("/etc/systemd/system/grafana-server.service.d/texloom.conf", "# Written by TeXLoom's deploy tools\n"
                 "[Service]\nEnvironmentFile=/etc/texloom/grafana.env\n"),
            File("/etc/texloom/grafana.env", "# Written by TeXLoom's deploy tools: Grafana, on this machine only\n"
                 "GF_SERVER_HTTP_ADDR=127.0.0.1\nGF_USERS_ALLOW_SIGN_UP=false\nGF_ANALYTICS_REPORTING_ENABLED=false\n"
                 "GF_ANALYTICS_CHECK_FOR_UPDATES=false\nGF_PLUGINS_PLUGIN_ADMIN_ENABLED=false\n"
                 f"GF_SECURITY_ADMIN_PASSWORD={password}\n"
                 "GF_SECURITY_DISABLE_GRAVATAR=true\nGF_NEWS_NEWS_FEED_ENABLED=false\n"
                 "GF_UNIFIED_ALERTING_ENABLED=false\n"
                 f"GF_PLUGINS_DISABLE_PLUGINS={','.join(GRAFANA_UNUSED)}\n", "640", "root:grafana"),
            File("/etc/grafana/provisioning/datasources/texloom.yaml", "# Written by TeXLoom's deploy tools\napiVersion: 1\n"
                 "datasources:\n  - name: Prometheus\n    uid: prometheus\n    type: prometheus\n    access: proxy\n"
                 "    url: http://127.0.0.1:9090\n    isDefault: true\n", "640", "root:grafana"),
            File("/etc/grafana/provisioning/dashboards/texloom.yaml", "# Written by TeXLoom's deploy tools\napiVersion: 1\n"
                 "providers:\n  - name: texloom\n    type: file\n    options:\n      path: /var/lib/texloom-dashboards\n",
                 "640", "root:grafana"),
            File("/var/lib/texloom-dashboards/texloom.json", dashboard)]


def step_monitoring(c: Cluster, r: Remote) -> None:
    """Prometheus (watching every part), its alert rules, Alertmanager (if alerts are emailed), and Grafana with the
    dashboard: listening only on the machine itself (reach them with an SSH tunnel: CLUSTER.md)."""
    mo = c.monitoring
    keep = mo.get("retention", "30d")
    files = [prometheus_conf(c), File("/etc/prometheus/texloom-alerts.yml", (HERE / "monitoring" / "alerts.yml").read_text()),
             File("/etc/default/prometheus", f'# Written by deploy/cluster.py\nARGS="--web.listen-address=127.0.0.1:9090 '
                  f'--storage.tsdb.retention.time={keep} --storage.tsdb.retention.size=2GB"\n')]
    units = ["prometheus"]
    if mo.get("email_to"):
        files += [alertmanager_conf(c), File("/etc/default/prometheus-alertmanager", '# Written by deploy/cluster.py\n'
                  'ARGS="--web.listen-address=127.0.0.1:9093 --cluster.listen-address="\n')]
        units.append("prometheus-alertmanager")
    script = ""
    if mo.get("grafana", True):
        say(f"  {r.m.name}: Grafana")
        script = grafana_script()
        files += grafana_files(c.secrets["grafana-admin"], (HERE / "monitoring" / "dashboard.json").read_text())
        units.append("grafana-server")
    r.run(script + put_script(files) + "systemctl daemon-reload\n"
          + "".join(f"systemctl enable -q {u}\nsystemctl restart {u}\n" for u in units)
          + "for i in $(seq 60); do curl -sf http://127.0.0.1:9090/-/ready >/dev/null && exit 0; sleep 1; done\n"
            "echo \"Prometheus isn't ready: journalctl -u prometheus\" >&2; exit 1\n")
