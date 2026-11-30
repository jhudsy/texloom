"""The commands: plan, apply, status, rotate and retire."""

from __future__ import annotations

import json
import shlex
import time
from pathlib import Path

from .backups import backup_files, step_backup
from .bus import (
    sentinel_cli,
    current_valkey_primary,
    step_sentinel,
    step_valkey,
    tidy_sentinels,
    vadmin,
    valkey_users,
)
from .common import SECRETS, Problem, say
from .database import (
    etcd_users,
    etcdctl,
    grow_etcd,
    patroni_conf,
    primary_pg,
    set_passwords,
    step_database,
    step_etcd,
    step_patroni,
    wait_etcd,
)
from .doors import CERT_EXPIRY, door_certificate, step_door
from .leaving import dropped, move_pg_primary, move_valkey_primary, stop_dropped
from .machines import Remote, changed, control_dir, on, packages, parallel, put_script
from .monitoring import prometheus_conf, step_exporters, step_monitoring
from .moving import bring_in, moving, moving_lines, take_out
from .network import firewall, step_base, step_network, wait_network, wg_conf
from .relays import (
    SETTINGS_GROUP,
    owner_code,
    relay_files,
    relay_settings,
    step_relay,
    wait_well,
)
from .settings import RESTIC_PASSWORD, Cluster, Machine, new_secret


def plan(c: Cluster, remotes: dict[str, Remote]) -> None:
    """What apply would change, machine by machine."""
    report = dict(zip([m.name for m in c.machines], parallel(lambda m: plan_one(c, remotes, m), c.machines)))
    for m in c.machines:
        say(f"{m.name} ({m.address}, {m.wg}: {', '.join(m.runs)})")
        for line in report[m.name] or ["nothing to change"]:
            say(f"  {line}")
    if c.outside and (mover := moving(c, remotes)):
        say(f"{c.outside.name} ({c.outside.ssh}), outside the cluster")
        for line in moving_lines(c, *mover) + ["then leave its server stopped (it won't start again by itself), and the rest as it is"]:
            say(f"  {line}")


def plan_one(c: Cluster, remotes: dict[str, Remote], m: Machine) -> list[str]:
    """What apply would change on one machine."""
    r = remotes[m.name]
    lines = []
    if missing := [p for p in packages(c, m) if p not in m.facts["installed"]]:
        lines.append(f"install {' '.join(missing)}")
    if not m.facts.get("pubkey"):
        lines.append(f"join the WireGuard network as {m.wg}")
    kept = [wg_conf(c, m)] if m.pubkey else []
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
        if c.backup and (c.path.parent / c.backup.get("password_file", RESTIC_PASSWORD)).exists():
            kept += backup_files(c)
        lines.append("install the relay from this checkout (install.sh)" + (", with nginx" if m.has("door") else ""))
    if kept and "(made at apply)" not in json.dumps([f.content for f in kept]):
        lines += [f"write or change {f.path}" for f in changed(r, kept)]
    for p in dropped(m):
        lines.append(f"stop {p} here (no longer in its runs)" + {
            "postgresql": ", its primary first moved to a machine that keeps it, if it has it",
            "valkey": ", its primary first moved to a machine that keeps it, if it has it",
            "etcd": ", once etcd has let it go"}.get(p, ""))
    if m.name == c.move_in and (mover := moving(c, remotes)):
        lines[:0] = moving_lines(c, *mover)
    if m.has("door") and c.certbot and m.facts.get("cert") != "own":
        lines.append(f"get a certificate for {c.name} from Let's Encrypt")
    return lines


def apply(c: Cluster, remotes: dict[str, Remote]) -> None:
    def R(ms: list[Machine]) -> list[Remote]:
        return on(remotes, ms)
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
        stop_dropped(c, remotes, {"etcd"})  # (a member etcd has let go)
    say("== PostgreSQL (Patroni)")
    parallel(lambda r: step_patroni(c, r), R(c.of("postgresql")))
    etcd_users(c, remotes[c.of("etcd")[0].name])  # (once Patroni has its user)
    for g in c.pg_groups:  # (each database group a Patroni cluster of its own, in the same etcd)
        move_pg_primary(c, remotes, g)  # (off a machine leaving it, before anything relies on where it is)
        gp = primary_pg(c, remotes[c.pg(g)[0].name])
        say(f"  primary{'' if g == 'main' else ' of group ' + g}: {gp.name}")
        step_database(c, remotes[gp.name])
    primary = primary_pg(c, remotes[c.pg("main")[0].name])
    if c.of("valkey"):
        say("== Valkey and its Sentinels")
        move_valkey_primary(c, remotes)  # (off a machine leaving it)
        vp = current_valkey_primary(c, remotes)
        step_valkey(c, remotes[vp.name], vp)  # (the primary first: the replicas start by copying it)
        parallel(lambda r: step_valkey(c, r, vp), R([m for m in c.of("valkey") if m is not vp]))
        stop_dropped(c, remotes, {"valkey", "sentinel"})  # (before the Sentinels are tidied: they'd find them again)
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
    parallel(lambda r: step_backup(c, r), R(relays))
    stop_dropped(c, remotes, {"postgresql"})  # (the relays no longer list it)
    say("== front door")
    parallel(lambda r: step_door(c, r), R(c.of("door")))
    if c.certbot:
        outside = remotes.get(c.outside.name) if c.outside else None
        parallel(lambda r: door_certificate(c, r, outside), R(c.of("door")))
    if c.of("monitoring"):
        say("== monitoring")
        parallel(lambda r: step_exporters(c, r), R(c.machines))
        step_monitoring(c, remotes[c.of("monitoring")[0].name])
    stop_dropped(c, remotes)  # (the rest, once the doors no longer send to it: a relay and its door, the monitoring)
    say("== done")

STATUS = r"""
u() { systemctl is-active -q "$1" && echo up || echo DOWN; }
echo "wireguard $(u wg-quick@texloom) $(wg show texloom latest-handshakes 2>/dev/null | awk -v now=$(date +%s) '$2>0{n++; if (now-$2>180) old++} END{printf "%d peers, %d stale", n, old}')"
"""


def status(c: Cluster, remotes: dict[str, Remote]) -> int:
    """Each part's health, from each machine; returns how many are unwell."""
    bad = 0
    adm = shlex.quote(c.secrets.get("valkey-admin", ""))  # (in the environment: `ps` doesn't show it)

    def one(m: Machine) -> list[str]:
        if m.facts.get("unreachable"):
            return [f"machine DOWN: can't reach it ({m.facts['unreachable']})"]
        s = STATUS
        if m.has("etcd"):
            s += f'echo "etcd $(u etcd) $({etcdctl(c)} endpoint health 2>&1 | grep -o \'is healthy\\|is unhealthy\' || echo unreachable)"\n'
        if m.has("postgresql"):
            s += (f'echo "postgresql{"" if m.pg_group == "main" else " (group " + m.pg_group + ")"} $(u texloom-patroni) $(curl -s --max-time 2 http://{m.wg}:8008/patroni | python3 -c '
                  '\'import json,sys; d=json.load(sys.stdin); print(d.get("role"), d.get("state"), "lag", d.get("replication_state") or "-")\' 2>/dev/null || echo unreachable)"\n')
        if m.has("valkey"):
            s += (f'echo "valkey $(u texloom-valkey) $(REDISCLI_AUTH={adm} valkey-cli -h 127.0.0.1 --user admin --no-auth-warning '
                  'info replication 2>/dev/null | grep -E "^role:|^master_link_status:" | tr -d "\\r" | tr "\\n" " " || echo unreachable)"\n')
        if m.has("sentinel"):
            s += (f'echo "sentinel $(u texloom-sentinel) primary $({sentinel_cli(c)} sentinel get-master-addr-by-name texloom '
                  '2>/dev/null | head -1 || echo unknown)"\n')
        if c.of("monitoring"):
            ours = " ".join(["node"] + (["postgres"] if m.has("postgresql") else []) + (["redis"] if m.has("valkey") else []))
            s += f'echo "exporters $(for x in {ours}; do printf "%s %s " $x $(u prometheus-$x-exporter); done)"\n'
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
                s += CERT_EXPIRY + r"""
if [ -z "$crt" ]; then echo "certificate NONE (HTTPS is off: see apply's output)"
else days=$(( (end - $(date +%s)) / 86400 ))
  case "$crt" in /etc/texloom/tls/*) whose=", the moved-in server's: apply once the name points at the doors";; *) whose="";; esac
  if [ "$days" -lt 14 ]; then echo "certificate EXPIRING: $days days left$whose"; else echo "certificate $days days left$whose"; fi
fi
"""
        return remotes[m.name].run(s, check=False).splitlines()

    for m, lines in zip(c.machines, parallel(one, c.machines)):
        say(f"{m.name} ({m.wg})")
        for line in lines:
            unwell = (" DOWN" in f" {line}" or "unreachable" in line or "unhealthy" in line or '"ok": false' in line
                      or "EXPIRING" in line or "NONE" in line
                      or line.startswith("postgresql") and " replica " in line and "lag streaming" not in line  # (copying nothing)
                      or line.startswith("valkey") and "role:slave" in line and "master_link_status:up" not in line)
            bad += unwell
            say(f"  {'!! ' if unwell else ''}{line}")
    return bad

def rotate(c: Cluster, remotes: dict[str, Remote]) -> None:
    """Every secret the tool made changed, so that one a lost (or once-trusted) machine had no longer works: take the
    machine out first (`apply`), then this. Nothing stops meanwhile: Valkey's users take the new passwords beside the
    old until every part has them; PostgreSQL's roles change and their users follow at once (the relays one at a time,
    each back before the next). If it stops partway, run it again: it carries on with the same new secrets (the old
    are kept as secrets/NAME.old until it ends)."""
    if gone := [m.name for m in c.machines if m.facts.get("unreachable")]:
        raise Problem(f"can't reach {', '.join(gone)}: take a lost machine out of the settings (and `apply`) before rotating")
    # the secrets the tool made (a provider's keys are changed there: the bucket's, the backups' storage, email's)
    restic = bool(c.backup) and "password_file" not in c.backup  # (the backups' password, if the tool made it)
    names = [*SECRETS, *(["restic-password"] if restic else [])]
    old: dict[str, str] = {}
    for name in names:
        f, was = c.secrets_dir / name, c.secrets_dir / f"{name}.old"
        if not was.exists():  # (it exists when a rotation is being carried on)
            was.write_text(f.read_text())
            was.chmod(0o600)
            new_secret(f, 32 if name == "restic-password" else 24)
        old[name] = was.read_text().strip()
        c.secrets[name] = f.read_text().strip()
    q = shlex.quote

    def R(ms: list[Machine]) -> list[Remote]:
        return on(remotes, ms)

    if c.of("valkey"):
        say("== Valkey: the new passwords beside the old, the replicas and Sentinels given the new")
        def valkey_both(r: Remote) -> None:
            r.run(put_script([valkey_users(c, old)]) + vadmin(c.secrets["valkey-admin"], old["valkey-admin"]) + f"""
v acl load
printf %s {q(c.secrets['valkey-replica'])} | v -x config set masterauth
v config rewrite
""")
        parallel(valkey_both, R(c.of("valkey")))
        admin, was = c.secrets["valkey-admin"], old["valkey-admin"]
        # the Sentinels' new passwords beside the old on every one first, then each logs in to the others with it
        parallel(lambda r: r.run(vadmin(admin, was, sentinel=True) + f"""
printf '>%s' {q(admin)} | s -x acl setuser default
printf '>%s' {q(c.secrets['valkey-relay'])} | s -x acl setuser relay
s sentinel flushconfig
"""), R(c.of("sentinel")))
        parallel(lambda r: r.run(vadmin(admin, sentinel=True) + f"""
printf %s {q(admin)} | s -x sentinel config set sentinel-pass
printf %s {q(c.secrets['valkey-sentinel'])} | s -x sentinel set texloom auth-pass
s sentinel flushconfig
"""), R(c.of("sentinel")))
    say("== etcd: root's new password, and a new user for Patroni beside its old one")
    member = remotes[c.of("etcd")[0].name]
    member.run(f"""
was={q(old['etcd-root'])}; new={q(c.secrets['etcd-root'])}
if ETCDCTL_USER=root:$was etcdctl --endpoints=http://127.0.0.1:2379 user get root >/dev/null 2>&1; then
  printf '%s\\n' "$new" | ETCDCTL_USER=root:$was etcdctl --endpoints=http://127.0.0.1:2379 user passwd root --interactive=false >/dev/null
fi
""")
    etcd_users(c, member)
    say("== PostgreSQL: its roles' passwords, then Patroni's settings")
    roles = {"postgres": "pg-superuser", "replicator": "pg-replicator", "texloom": "pg-texloom",
             **({"metrics": "pg-metrics"} if c.of("monitoring") else {})}
    for g in c.pg_groups:
        primary = primary_pg(c, remotes[c.pg(g)[0].name])
        remotes[primary.name].run(set_passwords({role: c.secrets[name] for role, name in roles.items()}))
    parallel(lambda r: r.run(put_script([patroni_conf(c, r.m)]) + "systemctl reload texloom-patroni\n"), R(c.of("postgresql")))
    time.sleep(10)  # (Patroni reads its settings again and logs in to etcd as its new user: then the old one goes)
    etcd_users(c, member, retired=old["etcd-patroni"])
    say("== relays, one at a time (each well again before the next)")
    for r in R(c.of("relay")):
        r.run(put_script(relay_files(c, r.m)) + SETTINGS_GROUP + "systemctl restart texloom\n"
              + wait_well(r.m, " after its restart"))
        say(f"  {r.m.name}: well")
    if c.of("monitoring"):
        say("== monitoring")
        parallel(lambda r: step_exporters(c, r), R(c.machines))
        m = remotes[c.of("monitoring")[0].name]
        if c.monitoring.get("grafana", True):
            m.run(f"printf '%s\\n' {q(c.secrets['grafana-admin'])} | grafana cli --homepath /usr/share/grafana admin "
                  "reset-admin-password --password-from-stdin >/dev/null")
        step_monitoring(c, m)
    if restic:
        say("== backups: restic's repository opened by the new password, not the old")
        new_pw, old_pw = c.secrets["restic-password"], old["restic-password"]
        r = R(c.of("relay"))[0]
        r.run(f"""set -a; . /etc/texloom/backup.env; set +a
umask 077; new=$(mktemp); was=$(mktemp); trap 'rm -f "$new" "$was"' EXIT
printf '%s\\n' {q(new_pw)} > "$new"; printf '%s\\n' {q(old_pw)} > "$was"
if ! RESTIC_PASSWORD_FILE="$new" restic cat config >/dev/null 2>&1; then
  RESTIC_PASSWORD_FILE="$was" restic key add --new-password-file "$new" >/dev/null
fi
id=$(RESTIC_PASSWORD_FILE="$was" restic key list --json 2>/dev/null | python3 -c 'import json,sys; print(next(k["id"] for k in json.load(sys.stdin) if k["current"]))' 2>/dev/null || true)
[ -z "$id" ] || [ "${{APPEND_ONLY:-}}" = yes ] || RESTIC_PASSWORD_FILE="$new" restic key remove "$id" >/dev/null
""")
        if c.backup.get("append_only"):
            say("   (the backups' keys may only add: remove the old password's key from where old backups are forgotten, "
                "`restic key list`, then `restic key remove ID`)")
        parallel(lambda r: step_backup(c, r), R(c.of("relay")))
    if c.of("valkey"):
        say("== Valkey: the old passwords taken away")
        parallel(lambda r: r.run(put_script([valkey_users(c)]) + vadmin(c.secrets["valkey-admin"]) + "v acl load\n"), R(c.of("valkey")))
        parallel(lambda r: r.run(vadmin(c.secrets["valkey-admin"], sentinel=True) + f"""
printf '>%s' {q(c.secrets['valkey-admin'])} | s -x acl setuser default resetpass
printf '>%s' {q(c.secrets['valkey-relay'])} | s -x acl setuser relay resetpass
s sentinel flushconfig
"""), R(c.of("sentinel")))
    for name in names:
        (c.secrets_dir / f"{name}.old").unlink(missing_ok=True)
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
    with control_dir() as control:
        out = Remote(c, m, Path(control)).run(RETIRE)
    say(out.strip() or "nothing of the cluster's was running there")
    say("its data is still there (/var/lib/etcd/texloom, /var/lib/postgresql/texloom, /var/www/texloom): wipe or destroy the "
        "machine before using it again")
