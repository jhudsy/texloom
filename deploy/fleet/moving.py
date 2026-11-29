"""Moving a server install.sh set up into a new cluster: as one of its machines, or from outside it."""

from __future__ import annotations

import json
import shlex
import subprocess

from .common import Problem, say
from .database import PSQL
from .machines import File, Remote, put_script
from .relays import CLI, SERVER, example_settings
from .settings import Cluster, Machine

# What a server install.sh set up used: its database, files and codes files (the settings file, /etc/texloom/env,
# and the service's environment, where a drop-in may add TEXLOOM_CODES_FILES), and its settings.
OLD_SERVER = r"""
CONF=/etc/texloom/texloom.toml.before-cluster
[ -f "$CONF" ] || CONF=/etc/texloom/texloom.toml
[ -f "$CONF" ] || { echo "no /etc/texloom/texloom.toml: not a server deploy/install.sh set up" >&2; exit 1; }
ENVS="$(cat /etc/texloom/env 2>/dev/null; systemctl show texloom -p Environment --value 2>/dev/null | tr ' ' '\n')"
CONF="$CONF" ENVS="$ENVS" python3 - <<'PY'
import json, os, tomllib
from pathlib import Path
s = tomllib.load(open(os.environ["CONF"], "rb"))
env = dict(l.split("=", 1) for l in os.environ["ENVS"].splitlines() if l.startswith("TEXLOOM_") and "=" in l)
app = Path("/var/www/texloom")
data = Path(env.get("TEXLOOM_DATA") or s.get("data") or "data")
data = data if data.is_absolute() else app / data
database = env.get("TEXLOOM_DATABASE") or s.get("database") or f"sqlite:{data / 'texloom.db'}"
files = env.get("TEXLOOM_FILES") or s.get("files") or ""
codes = [*s.get("codes_file", []), *[x for x in env.get("TEXLOOM_CODES_FILES", "").split(":") if x]]
codes = [str(c if Path(c).is_absolute() else app / c) for c in codes]
print(json.dumps({"database": database, "data": str(data), "files": files, "folder": str(data / "files"), "codes": codes,
                  # (a drop-in's TEXLOOM_PURGE_EXPIRED_AFTER, say: settings as much as the file's; not the bucket's, as
                  # the file's [s3], nor anything secret, which `plan` would print)
                  "settings": {**{k: v for k, v in s.items() if not isinstance(v, dict)},
                               **{k[8:].lower(): v for k, v in env.items() if k != "TEXLOOM_CODES_FILES"
                                  and not k.startswith("TEXLOOM_S3_")
                                  and not any(w in k for w in ("SECRET", "TOKEN", "PASSWORD", "KEY"))}},
                  "moved": os.path.exists("/etc/texloom/moved-in")}))
PY
"""

# settings every relay of the cluster has its own way (or install.sh's), not to be carried over from a server moving in
CLUSTER_OWN = {"database", "bus", "host", "port", "trusted_proxies", "files", "admin_token", "admin_token_file", "data", "static", "tex_assets",
               "codes_file", "texlive"}


def old_server(r: Remote) -> dict:
    return json.loads(r.run(OLD_SERVER).strip().splitlines()[-1])


def moving(c: Cluster, remotes: dict[str, Remote]) -> tuple[Remote, dict] | None:
    """The server moving in (its machine, and what it has), unless there is none or it has moved in already."""
    name = c.outside.name if c.outside else c.move_in
    if not name:
        return None
    old = old_server(remotes[name])
    return None if old["moved"] else (remotes[name], old)


def carried(c: Cluster, m: Machine, old: dict) -> list[str]:
    """The moving-in server's settings that the cluster's relay settings don't give the same."""
    new = {**example_settings(), **c.relay_settings, **m.relay}
    # (one from the environment is text: 30 and "30" are the same)
    return [f"{k} = {json.dumps(v)}" for k, v in old["settings"].items()
            if k not in CLUSTER_OWN and new.get(k) != v and str(new.get(k)) != str(v)]

SNAPSHOT = "/var/tmp/texloom-move-in"  # the moving server's database (SQLite) and codes files, on their way in


def bucket_settings(c: Cluster) -> File:
    """The bucket's settings, for the moving server's own texloom-server putting its files there: in a file (its secret
    on a command line would show in `ps`), removed once they are."""
    b = c.bucket
    return File(f"{SNAPSHOT}/bucket.toml", "[s3]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in (
        ("endpoint", b.get("endpoint", "")), ("region", b.get("region", "auto")), ("key_id", b.get("key_id", "")),
        ("secret", c.secrets.get("s3", "")))), "600", "texloom:texloom")


def take_out(c: Cluster, s: Remote, old: dict) -> None:
    """Moving a server in, first half, on its machine: its relay stopped (its settings kept as
    texloom.toml.before-cluster); its database copied into a SQLite file, with its codes files beside it; its stored files
    put into the bucket (unless they are there already). Nothing of its own is changed or deleted."""
    say(f"== moving in {s.m.name}'s server")
    if missing := carried(c, s.m, old):
        say("  note: settings it had that the cluster's relays don't (add them to [relay] if they should stay): " + "; ".join(missing))
    server = f"runuser -u texloom -- {SERVER} --config /dev/null --data {shlex.quote(old['data'])}"
    snap = f"sqlite:{SNAPSHOT}/texloom.db"
    steps = [f"rm -rf {SNAPSHOT} && install -d -o texloom -g texloom -m 700 {SNAPSHOT}",
             f"{server} --database {snap} --copy-database-from {shlex.quote(old['database'])}"]
    if not old["files"].startswith("s3://"):
        steps.append(put_script([bucket_settings(c)]).strip())
        steps.append(f"runuser -u texloom -- {SERVER} --config {SNAPSHOT}/bucket.toml --data {shlex.quote(old['data'])} "
                     f"--database {snap} --files {shlex.quote(c.bucket['url'])} --files-restore {shlex.quote(old['files'] or old['folder'])}")
        steps.append(f"rm -f {SNAPSHOT}/bucket.toml")
    elif old["files"].rstrip("/") != c.bucket.get("url", "").rstrip("/"):
        raise Problem(f"{s.m.name} keeps its files in {old['files']}, not the cluster's bucket: copy them across first")
    for i, f in enumerate(old["codes"]):
        steps.append(f"[ ! -f {shlex.quote(f)} ] || install -m 600 -o texloom {shlex.quote(f)} {SNAPSHOT}/codes-{i}.txt")
    say(f"  stopping its relay, then copying its database{'' if old['files'].startswith('s3://') else ', putting its files into the bucket'}")
    try:
        out = s.run("cp -np /etc/texloom/texloom.toml /etc/texloom/texloom.toml.before-cluster\nsystemctl stop texloom\n"
                    + "\n".join(steps) + "\n")
    except Problem:
        s.run(f"rm -f {SNAPSHOT}/bucket.toml; systemctl start texloom", check=False)
        raise Problem(f"moving {s.m.name}'s server in failed before anything of the cluster's changed, and it was started "
                      "again as it was. What went wrong: see above") from None
    for line in out.splitlines():
        if "row(s)" in line or "copied" in line or "put back" in line:
            say(f"    {line.strip()}")


def bring_in(c: Cluster, s: Remote, t: Remote, primary: Remote, old: dict) -> None:
    """Moving a server in, second half, on the first relay (t, which may be s itself): the copy taken out of it put into
    the cluster's database (emptied first: it is new, so holds nothing but what its relay made on starting), and its
    codes files imported. On failure, the cluster's database is emptied and the server started again as it was."""
    if s is not t:
        say(f"  copying it to {t.m.name}")
        t.run(f"rm -rf {SNAPSHOT} && install -d -m 700 {SNAPSHOT}")
        send = subprocess.Popen(s.argv(f"tar -C {SNAPSHOT} -c ."),
                                stdout=subprocess.PIPE)
        got = subprocess.run(t.argv(f"tar -C {SNAPSHOT} -x"),
                             stdin=send.stdout, capture_output=True, text=True, timeout=3600)
        send.stdout.close()
        if send.wait() != 0 or got.returncode != 0:
            s.run("systemctl start texloom", check=False)
            raise Problem(f"copying {s.m.name}'s database to {t.m.name} failed ({got.stderr.strip()[-500:]}): its server "
                          "was started again as it was")
        t.run(f"chown -R texloom:texloom {SNAPSHOT}")
    psql = f"cd /tmp; {PSQL}"
    server = CLI
    say(f"  putting it into the cluster's database (from {t.m.name})")
    try:
        t.run("systemctl stop texloom")
        held = primary.run(f"""{psql} texloom -c "SELECT CASE WHEN to_regclass('log') IS NULL THEN 0 ELSE
  (SELECT COUNT(*) FROM log) + (SELECT COUNT(*) FROM projects) END" """).strip()
        if held != "0":
            raise Problem("the cluster's database already holds projects, so a server can't move into it (moving in is "
                          "for a new cluster: its database is copied whole)")
        primary.run(f"{psql} -c 'DROP DATABASE IF EXISTS texloom' -c 'CREATE DATABASE texloom OWNER texloom'")
        out = t.run(f"{server} --copy-database-from sqlite:{SNAPSHOT}/texloom.db\n"
                    f"for f in {SNAPSHOT}/codes-*.txt; do [ ! -f \"$f\" ] || {server} --import-codes-file \"$f\"; done\n"
                    f"systemctl start texloom\nrm -rf {SNAPSHOT}\n")
        s.run(f"date -u > /etc/texloom/moved-in\nrm -rf {SNAPSHOT}\n"
              + ("" if s is t else "systemctl disable -q texloom\n"))
    except Problem as e:
        t.run("systemctl stop texloom", check=False)
        primary.run(f"{psql} -c 'DROP DATABASE IF EXISTS texloom' -c 'CREATE DATABASE texloom OWNER texloom'", check=False)
        t.run("systemctl start texloom", check=False)
        s.run("cp /etc/texloom/texloom.toml.before-cluster /etc/texloom/texloom.toml && systemctl start texloom"
              if s is t else "systemctl start texloom", check=False)
        raise Problem(f"moving {s.m.name}'s server in failed: it was started again as it was, and the cluster's database "
                      f"emptied, so `apply` can try again. What went wrong: {e}") from None
    for line in out.splitlines():
        if "row(s)" in line or "default allowance" in line or "imported" in line:
            say(f"    {line.strip()}")
    if old["codes"]:
        say(f"  its codes files ({', '.join(old['codes'])}) are in the database now: take them out of what still names them "
            "(a sales service's --codes-file, say)")
    if s is not t:
        say(f"  {s.m.name}'s server is stopped, and won't start again by itself; its data and nginx are left as they "
            f"were. Point {c.name} at the doors.")


def moving_lines(c: Cluster, r: Remote, old: dict) -> list[str]:
    return ([f"move its server in: stop it, copy its database ({old['database'].split('?')[0]})"
             + ("" if old["files"].startswith("s3://") else f", its files ({old['files'] or old['folder']}) into the bucket")
             + (f", the codes of {', '.join(old['codes'])}" if old["codes"] else "")]
            + [f"note: a setting it has that the cluster's relays don't: {x}" for x in carried(c, r.m, old)])
