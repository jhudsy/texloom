"""The commands: plan, apply, status, rotate and retire."""

from __future__ import annotations

import json
import secrets
import shlex
import tempfile
from pathlib import Path

from .backups import backup_files, step_backup
from .bus import (
    current_valkey_primary,
    step_sentinel,
    step_valkey,
    tidy_sentinels,
    vadmin,
    valkey_users,
)
from .common import SECRETS, Problem, say
from .database import (
    grow_etcd,
    patroni_conf,
    primary_pg,
    step_database,
    step_etcd,
    step_patroni,
    wait_etcd,
)
from .doors import door_certificate, step_door
from .machines import File, Remote, packages, parallel, put_script, shas_script
from .monitoring import prometheus_conf, step_exporters, step_monitoring
from .moving import bring_in, moving, moving_lines, take_out
from .network import firewall, step_base, step_network, wait_network, wg_conf
from .relays import owner_code, relay_settings, step_relay
from .settings import Cluster, Machine


def plan(c: Cluster, remotes: dict[str, Remote]) -> int:
    """What apply would change, machine by machine."""
    changes = 0
    for m in c.machines:
        r = remotes[m.name]
        lines = []
        if missing := [p for p in packages(c, m) if p not in m.facts["installed"]]:
            lines.append(f"install {' '.join(missing)}")
        if not m.facts.get("pubkey"):
            lines.append(f"join the WireGuard network as {m.wg}")
        kept = [wg_conf(c, m)] if m.pubkey else []
        if c.firewall != "off":
            kept.append(firewall(c, m))
        if m.has("etcd") and m.facts.get("etcd_data") != "yes":
            lines.append("start etcd")
        if m.has("postgresql"):
            kept.append(patroni_conf(c, m))
            if m.facts.get("pg_data") != "yes":
                lines.append("start PostgreSQL (Patroni)")
        if m.has("valkey"):
            kept.append(valkey_users(c))
            if m.facts.get("valkey_conf") != "yes":
                lines.append("start Valkey")
        if m.has("sentinel") and m.facts.get("sentinel_conf") != "yes":
            lines.append("start a Sentinel")
        if m.has("monitoring"):
            kept.append(prometheus_conf(c))
        if m.has("relay"):
            kept.append(relay_settings(c, m))
            if c.backup and (c.path.parent / c.backup.get("password_file", "secrets/restic-password")).exists():
                kept += backup_files(c)
            lines.append("install the relay from this checkout (install.sh)" + (", with nginx" if m.has("door") else ""))
        if kept and "(made at apply)" not in json.dumps([f.content for f in kept]):
            there = dict(line.split(" ", 1) for line in r.run(shas_script([f.path for f in kept])).splitlines())
            lines += [f"{'write' if there.get(f.path) == '-' else 'change'} {f.path}" for f in kept if there.get(f.path) != f.sha]
        if m.name == c.move_in and (mover := moving(c, remotes)):
            lines[:0] = moving_lines(c, *mover)
        if m.has("door") and c.certbot:
            if not m.facts.get("cert") or m.facts["cert"] == "copied":
                lines.append(f"get a certificate for {c.name} from Let's Encrypt")
        say(f"{m.name} ({m.address}, {m.wg}: {', '.join(m.runs)})")
        for line in lines or ["nothing to change"]:
            say(f"  {line}")
        changes += len(lines)
    if c.outside and (mover := moving(c, remotes)):
        lines = moving_lines(c, *mover)
        say(f"{c.outside.name} ({c.outside.ssh}), outside the cluster")
        for line in lines + ["then leave its server stopped (it won't start again by itself), and the rest as it is"]:
            say(f"  {line}")
        changes += len(lines)
    return changes


def apply(c: Cluster, remotes: dict[str, Remote]) -> None:
    R = lambda ms: [remotes[m.name] for m in ms]  # noqa: E731
    say("== packages and keys")
    parallel(lambda r: step_base(c, r), R(c.machines))
    say("== the private network (WireGuard) and firewall")
    parallel(lambda r: step_network(c, r), R(c.machines))
    parallel(lambda r: wait_network(c, r), R(c.machines))
    say("== etcd")
    started = [m for m in c.of("etcd") if m.facts.get("etcd_data") == "yes"]
    if not started:  # a new cluster: every member at once
        parallel(lambda r: step_etcd(c, r, "new"), R(c.of("etcd")))
        parallel(lambda r: wait_etcd(c, r), R(c.of("etcd")))
    else:
        parallel(lambda r: step_etcd(c, r, "existing"), R(started))
        parallel(lambda r: wait_etcd(c, r), R(started))
        grow_etcd(c, remotes, started)
    say("== PostgreSQL (Patroni)")
    parallel(lambda r: step_patroni(c, r), R(c.of("postgresql")))
    primary = primary_pg(c, remotes[c.of("postgresql")[0].name])
    say(f"  primary: {primary.name}")
    step_database(c, remotes[primary.name])
    if c.of("valkey"):
        say("== Valkey and its Sentinels")
        vp = current_valkey_primary(c, remotes)
        step_valkey(c, remotes[vp.name], vp)  # (the primary first: the replicas start by copying it)
        parallel(lambda r: step_valkey(c, r, vp), R([m for m in c.of("valkey") if m is not vp]))
        parallel(lambda r: step_sentinel(c, r, vp), R(c.of("sentinel")))
        tidy_sentinels(c, remotes)
    relays = sorted(c.of("relay"), key=lambda m: m.name != c.move_in)  # (a server moving in from among them: first)
    mover = moving(c, remotes)
    if mover:
        take_out(c, *mover)
    say("== relays")
    step_relay(c, remotes[relays[0].name], first=True)
    if mover:
        bring_in(c, mover[0], remotes[relays[0].name], remotes[primary_pg(c, remotes[primary.name]).name], mover[1])
    owner_code(c, remotes[relays[0].name])
    parallel(lambda r: step_relay(c, r, first=False), R(relays[1:]))
    if c.backup:
        backup_files(c)  # (its password, made here the first time, before the relays get it at once)
    parallel(lambda r: step_backup(c, r), R(relays))
    say("== front door")
    parallel(lambda r: step_door(c, r), R(c.of("door")))
    if c.certbot:
        outside = remotes.get(c.outside.name) if c.outside else None
        parallel(lambda r: door_certificate(c, r, outside), R(c.of("door")))
    if c.of("monitoring"):
        say("== monitoring")
        parallel(lambda r: step_exporters(c, r), R(c.machines))
        step_monitoring(c, remotes[c.of("monitoring")[0].name])
    say("== done")

STATUS = r"""
u() { systemctl is-active -q "$1" && echo up || echo DOWN; }
echo "wireguard $(u wg-quick@texloom) $(wg show texloom latest-handshakes 2>/dev/null | awk -v now=$(date +%s) '$2>0{n++; if (now-$2>180) old++} END{printf "%d peers, %d stale", n, old}')"
"""


def status(c: Cluster, remotes: dict[str, Remote]) -> int:
    """Each part's health, from each machine; returns how many are unwell."""
    bad = 0
    adm = shlex.quote(c.secrets.get("valkey-admin", ""))

    def one(m: Machine) -> list[str]:
        if m.facts.get("unreachable"):
            return [f"machine DOWN: can't reach it ({m.facts['unreachable']})"]
        s = STATUS
        if m.has("etcd"):
            s += 'echo "etcd $(u etcd) $(etcdctl --endpoints=http://127.0.0.1:2379 endpoint health 2>&1 | grep -o \'is healthy\\|is unhealthy\' || echo unreachable)"\n'
        if m.has("postgresql"):
            s += (f'echo "postgresql $(u texloom-patroni) $(curl -s --max-time 2 http://{m.wg}:8008/patroni | python3 -c '
                  '\'import json,sys; d=json.load(sys.stdin); print(d.get("role"), d.get("state"), "lag", d.get("replication_state") or "-")\' 2>/dev/null || echo unreachable)"\n')
        if m.has("valkey"):
            s += (f'echo "valkey $(u texloom-valkey) $(valkey-cli -h 127.0.0.1 --user admin --pass {adm} --no-auth-warning '
                  'info replication 2>/dev/null | grep -E "^role:|^master_link_status:" | tr -d "\\r" | tr "\\n" " " || echo unreachable)"\n')
        if m.has("sentinel"):
            s += ('echo "sentinel $(u texloom-sentinel) primary $(valkey-cli -h 127.0.0.1 -p 26379 sentinel get-master-addr-by-name texloom '
                  '2>/dev/null | head -1 || echo unknown)"\n')
        if c.of("monitoring"):
            s += 'echo "exporters $(for x in node postgres redis; do systemctl cat -q prometheus-$x-exporter >/dev/null 2>&1 && printf "%s %s " $x $(u prometheus-$x-exporter); done)"\n'
        if m.has("monitoring"):
            s += ('echo "monitoring prometheus $(u prometheus), targets down: $(curl -s --max-time 5 http://127.0.0.1:9090/api/v1/targets | python3 -c '
                  '\'import json,sys; t=json.load(sys.stdin)["data"]["activeTargets"]; d=[x["labels"].get("machine","?")+" "+x["labels"]["job"] for x in t if x["health"]=="down"]; print(len(d), "(DOWN: "+", ".join(d)+")" if d else "")\' 2>/dev/null || echo unreachable)'
                  + (', grafana $(u grafana-server)' if c.monitoring.get("grafana", True) else "")
                  + (', alertmanager $(u prometheus-alertmanager)' if c.monitoring.get("email_to") else "") + '"\n')
        if m.has("relay"):
            s += f'echo "relay $(u texloom) $(curl -s --max-time 2 http://{m.wg}:8787/api/health || echo unreachable)"\n'
        if m.has("door"):
            s += 'echo "door $(u nginx) watcher $(u texloom-door-watch), marked down: $(grep -c " down;" /etc/nginx/conf.d/texloom-relays.conf 2>/dev/null || true)"\n'
            if c.certbot:
                s += r"""crt=$(sed -n 's/^ssl_certificate \(.*\);$/\1/p' /etc/texloom/door/tls.conf 2>/dev/null)
if [ -z "$crt" ]; then echo "certificate NONE (HTTPS is off: see apply's output)"
else days=$(( ($(date -d "$(openssl x509 -enddate -noout -in "$crt" | cut -d= -f2)" +%s) - $(date +%s)) / 86400 ))
  case "$crt" in /etc/texloom/tls/*) whose=", the moved-in server's: apply once the name points at the doors";; *) whose="";; esac
  if [ "$days" -lt 14 ]; then echo "certificate EXPIRING: $days days left$whose"; else echo "certificate $days days left$whose"; fi
fi
"""
        return remotes[m.name].run(s, check=False).splitlines()

    for m, lines in zip(c.machines, parallel(one, c.machines)):
        say(f"{m.name} ({m.wg})")
        for line in lines:
            unwell = (" DOWN" in f" {line}" or "unreachable" in line or "unhealthy" in line or '"ok": false' in line
                      or "EXPIRING" in line or "NONE" in line)
            bad += unwell
            say(f"  {'!! ' if unwell else ''}{line}")
    return bad

ROTATED = SECRETS  # the secrets the tool made (a provider's keys are changed there: the bucket's, the backups', email)


def rotate(c: Cluster, remotes: dict[str, Remote]) -> None:
    """Every secret the tool made changed, so that one a lost (or once-trusted) machine had no longer works: take the
    machine out first (`apply`), then this. Nothing stops meanwhile: Valkey's users take the new passwords beside the
    old until every part has them; PostgreSQL's roles change and their users follow at once (the relays one at a time,
    each back before the next). If it stops partway, run it again: it carries on with the same new secrets (the old
    are kept as secrets/NAME.old until it ends)."""
    if gone := [m.name for m in c.machines if m.facts.get("unreachable")]:
        raise Problem(f"can't reach {', '.join(gone)}: take a lost machine out of the settings (and `apply`) before rotating")
    d = c.secrets_dir
    old: dict[str, str] = {}
    for name in ROTATED:
        f, was = d / name, d / f"{name}.old"
        if not was.exists():  # (it exists when a rotation is being carried on)
            was.write_text(f.read_text())
            was.chmod(0o600)
            f.write_text(secrets.token_urlsafe(24) + "\n")
        old[name] = was.read_text().strip()
        c.secrets[name] = f.read_text().strip()
    restic = c.backup and "password_file" not in c.backup  # (the tool's own restic password: changed too)
    if restic:
        f, was = d / "restic-password", d / "restic-password.old"
        if not was.exists():
            was.write_text(f.read_text())
            was.chmod(0o600)
            f.write_text(secrets.token_urlsafe(32) + "\n")
    q = shlex.quote
    R = lambda ms: [remotes[m.name] for m in ms]  # noqa: E731

    if c.of("valkey"):
        say("== Valkey: the new passwords beside the old, the replicas and Sentinels given the new")
        def valkey_both(r: Remote) -> None:
            r.run(put_script([valkey_users(c, old)]) + vadmin(c.secrets["valkey-admin"], old["valkey-admin"]) + f"""
v acl load
v config set masterauth {q(c.secrets['valkey-replica'])}
v config rewrite
""")
        parallel(valkey_both, R(c.of("valkey")))
        parallel(lambda r: r.run(f"""out=$(valkey-cli -h 127.0.0.1 -p 26379 sentinel set texloom auth-pass {q(c.secrets['valkey-sentinel'])} 2>&1)
[ "$out" = OK ] || {{ echo "sentinel set: $out" >&2; exit 1; }}
"""), R(c.of("sentinel")))
    say("== PostgreSQL: its roles' passwords, then Patroni's settings")
    primary = primary_pg(c, remotes[c.of("postgresql")[0].name])
    roles = {"postgres": "pg-superuser", "replicator": "pg-replicator", "texloom": "pg-texloom",
             **({"metrics": "pg-metrics"} if c.of("monitoring") else {})}
    remotes[primary.name].run("cd /tmp\n" + "".join(
        f"runuser -u postgres -- psql -h /var/run/postgresql -qtAX -v ON_ERROR_STOP=1 -f - <<'SQL' >/dev/null\n"
        f"ALTER ROLE {role} PASSWORD '{c.secrets[name].replace(chr(39), chr(39) * 2)}';\nSQL\n" for role, name in roles.items()))
    parallel(lambda r: r.run(put_script([patroni_conf(c, r.m)]) + "systemctl reload texloom-patroni\n"), R(c.of("postgresql")))
    say("== relays, one at a time (each well again before the next)")
    for r in R(c.of("relay")):
        files = [relay_settings(c, r.m), File("/etc/texloom/admin-token", c.secrets["admin-token"] + "\n", "640")]
        r.run(put_script(files) + f"""chgrp texloom /etc/texloom/texloom.toml /etc/texloom/admin-token
systemctl restart texloom
for i in $(seq 60); do curl -sf --max-time 2 http://{r.m.wg}:8787/api/health >/dev/null && exit 0; sleep 1; done
echo "the relay isn't well after its restart: journalctl -u texloom" >&2; exit 1
""")
        say(f"  {r.m.name}: well")
    if c.of("monitoring"):
        say("== monitoring")
        parallel(lambda r: step_exporters(c, r), R(c.machines))
        m = remotes[c.of("monitoring")[0].name]
        if c.monitoring.get("grafana", True):
            m.run(f"grafana cli --homepath /usr/share/grafana admin reset-admin-password {q(c.secrets['grafana-admin'])} "
                  ">/dev/null 2>&1 || grafana-cli --homepath /usr/share/grafana admin reset-admin-password "
                  f"{q(c.secrets['grafana-admin'])} >/dev/null")
        step_monitoring(c, m)
    if restic:
        say("== backups: restic's repository opened by the new password, not the old")
        new_pw, old_pw = (d / "restic-password").read_text().strip(), (d / "restic-password.old").read_text().strip()
        r = R(c.of("relay"))[0]
        r.run(f"""set -a; . /etc/texloom/backup.env; set +a
umask 077; new=$(mktemp); was=$(mktemp); trap 'rm -f "$new" "$was"' EXIT
printf '%s\\n' {q(new_pw)} > "$new"; printf '%s\\n' {q(old_pw)} > "$was"
if ! RESTIC_PASSWORD_FILE="$new" restic cat config >/dev/null 2>&1; then
  RESTIC_PASSWORD_FILE="$was" restic key add --new-password-file "$new" >/dev/null
fi
id=$(RESTIC_PASSWORD_FILE="$was" restic key list --json 2>/dev/null | python3 -c 'import json,sys; print(next(k["id"] for k in json.load(sys.stdin) if k["current"]))' 2>/dev/null || true)
[ -z "$id" ] || RESTIC_PASSWORD_FILE="$new" restic key remove "$id" >/dev/null
""")
        parallel(lambda r: step_backup(c, r), R(c.of("relay")))
    if c.of("valkey"):
        say("== Valkey: the old passwords taken away")
        parallel(lambda r: r.run(put_script([valkey_users(c)]) + vadmin(c.secrets["valkey-admin"]) + "v acl load\n"), R(c.of("valkey")))
    for name in [*ROTATED, *(["restic-password"] if restic else [])]:
        (d / f"{name}.old").unlink(missing_ok=True)
    say("== done: the old secrets work nowhere now. Keep a copy of the new secrets/ (a password manager).")
    say("   Not changed here (a provider's keys: make a new one there, put it in its file, `apply`, then delete the old "
        "one there): the bucket's" + (", the backups' storage" if c.backup else "")
        + (", the copy's bucket" if c.backup.get("bucket_copy") else "")
        + (", the mail server's" if c.monitoring.get("smtp_password_file") else "") + ".")

RETIRE = """
for u in texloom-door-watch texloom-cert-metric.timer texloom texloom-sentinel texloom-valkey texloom-patroni etcd prometheus grafana-server \
         prometheus-alertmanager prometheus-node-exporter prometheus-postgres-exporter prometheus-redis-exporter wg-quick@texloom texloom-firewall; do
  if systemctl is-enabled -q $u 2>/dev/null || systemctl is-active -q $u 2>/dev/null; then systemctl disable -q --now $u && echo "stopped $u"; fi
done
"""


def retire(c: Cluster, target: str) -> None:
    """Stop and disable every part the cluster put on a machine no longer in it (its data is left where it is), so that
    it can't come back and rejoin as if it were still a member."""
    if target in [m.name for m in c.machines] or target in [m.address for m in c.machines] or target in [m.ssh for m in c.machines]:
        raise Problem(f"{target} is in the settings: take it out of them (and `apply`) first")
    m = Machine("retired", target, target, ())
    with tempfile.TemporaryDirectory(prefix="tl-", dir="/tmp" if Path("/tmp").is_dir() else None) as control:
        out = Remote(c, m, Path(control)).run(RETIRE)
    say(out.strip() or "nothing of the cluster's was running there")
    say("its data is still there (/var/lib/etcd/texloom, /var/lib/postgresql/texloom, /var/www/texloom): wipe or destroy the "
        "machine before using it again")
