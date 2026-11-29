"""The relays: their settings, install.sh on each, and the owner's first creation code."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import tomllib

from .common import HERE, ROOT, Problem, say
from .machines import File, Remote, put_script, wait_script
from .settings import Cluster, Machine


def example_settings() -> dict:
    """texloom.example.toml's settings (those it sets, not those it only mentions): every relay's starting point."""
    return {k: v for k, v in tomllib.loads((ROOT / "texloom.example.toml").read_text()).items() if not isinstance(v, dict)}


def relay_settings(c: Cluster, m: Machine) -> File:
    """The relay's settings: texloom.example.toml's (as install.sh starts from), then the cluster's own, then [relay]
    and the machine's [machines.NAME.relay]."""
    s = c.secrets
    ours = {"database": database_url(c), **({"database_group": [f"{g}={database_url(c, g)}" for g in c.pg_groups[1:]]}
                                            if len(c.pg_groups) > 1 else {}), "host": m.wg, "port": 8787, "admin_token_file": "/etc/texloom/admin-token",
            "trusted_proxies": sorted(d.wg for d in c.of("door"))}  # (the doors: their X-Real-IP names the client)
    lines = ["# Written by deploy/cluster.py from the cluster's settings ([relay] there): changes here are replaced."]
    if c.of("valkey"):
        bus = (f"redis+sentinel://relay:{s['valkey-relay']}@" + ",".join(f"{x.wg}:26379" for x in c.of("sentinel"))
               + "/texloom?primaries=" + ",".join(f"{x.wg}:6379" for x in c.of("valkey")))
        ours["bus"] = bus
    example = example_settings()
    for k, v in {**c.relay_settings, **m.relay}.items():
        if k in (*ours, "bus", "files", "admin_token", "database_group") or isinstance(v, dict):
            raise Problem(f"[relay] {k}: the tool sets this itself (or, for the bucket, [bucket])")
    for k, v in {**example, **ours, **c.relay_settings, **m.relay}.items():
        lines.append(f"{k} = {json.dumps(v)}")
    b = c.bucket
    if b.get("url"):
        lines.append(f"files = {json.dumps(b['url'])}")
        lines += ["", "[s3]"] + [f"{k} = {json.dumps(b[k])}" for k in ("endpoint", "region", "key_id") if b.get(k)]
        if s.get("s3"):
            lines.append(f"secret = {json.dumps(s['s3'])}")
    return File("/etc/texloom/texloom.toml", "\n".join(lines) + "\n", "640", "root:root")


def database_url(c: Cluster, group: str = "main") -> str:
    return (f"postgresql://texloom:{c.secrets['pg-texloom']}@" + ",".join(f"{p.wg}:5432" for p in c.pg(group))
            + "/texloom?target_session_attrs=primary")

SERVER = "/var/www/texloom/.venv/bin/texloom-server"


CLI = f"runuser -u texloom -- {SERVER} --config /etc/texloom/texloom.toml"  # (a relay's own command line)
SETTINGS_GROUP = "chgrp texloom /etc/texloom/texloom.toml /etc/texloom/admin-token\n"  # (the relay reads them)


def relay_files(c: Cluster, m: Machine) -> list[File]:
    """A relay's settings and admin token (secrets in both: readable by root and the relay alone)."""
    return [relay_settings(c, m), File("/etc/texloom/admin-token", c.secrets["admin-token"] + "\n", "640")]


def wait_well(m: Machine, after: str = "") -> str:
    """A script waiting until the relay on `m` says it's well."""
    return wait_script(f"curl -sf --max-time 2 http://{m.wg}:8787/api/health >/dev/null", 60,
                       f"the relay isn't well{after}: journalctl -u texloom")


def step_relay(c: Cluster, r: Remote, first: bool) -> None:
    """The relay (and, on a door, nginx): install.sh itself, given this machine's settings first."""
    r.run(put_script(relay_files(c, r.m)) + f"getent group texloom >/dev/null && {SETTINGS_GROUP.strip()} || true\n")
    env = {**os.environ, "SSH_OPTS": " ".join(shlex.quote(o) for o in r.opts), "SKIP_CERT": "1",
           "SKIP_BUILD": "" if first else "1"}
    say(f"  {r.m.name}: install.sh")
    p = subprocess.run([str(HERE / "install.sh"), r.target, c.name], env=env, capture_output=True, text=True, timeout=3600)
    if p.returncode != 0:
        raise Problem(f"{r.m.name}: install.sh failed:\n{(p.stdout + p.stderr).strip()[-2500:]}")
    r.run(SETTINGS_GROUP + wait_well(r.m))


def owner_code(c: Cluster, r: Remote) -> None:
    """The owner's creation code, once (codes are in the database: the same for every relay)."""
    server = CLI
    out = r.run(f"""
if ! {server} --list-codes | grep -qE '^[0-9A-Z]{{4}}-[0-9A-Z]{{4}}-'; then
  echo "owner=$({server} --add-code owner --allowance unlimited)"
fi
""")
    for line in out.splitlines():
        if line.startswith("owner="):
            say(f"  the owner's creation code (unlimited): {line[6:]} (keep it: it lets you store projects)")
