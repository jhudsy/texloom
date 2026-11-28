#!/usr/bin/env python3
"""Set up TeXLoom on several machines from one settings file (CLUSTER.md).

    deploy/cluster.py plan   cluster.toml     # what would change (changes nothing)
    deploy/cluster.py apply  cluster.toml     # make it so; run again whenever the file (or this checkout) changes
    deploy/cluster.py status cluster.toml     # every part's health
    deploy/cluster.py rotate cluster.toml     # every secret it made changed (after taking out a lost machine)

deploy/cluster.example.toml says what the file holds. One machine needs none of this: deploy/install.sh sets it up.

Each machine runs Debian 13 and is reached over SSH as root (as install.sh does). The tool puts the machines on a
private WireGuard network of their own, and every part listens only there (or on localhost): PostgreSQL kept
available by Patroni, with etcd; Valkey, with Sentinels to replace its primary; the relays; and nginx on each relay's
machine as the front door, sending to every relay that is well (deploy/door-watch.py). A relay's machine is set up
by install.sh itself, with the settings this writes. The machines' firewalls let TeXLoom's own ports be reached only
through WireGuard ("ports", the default, which leaves the rest alone, so other services on a machine are unaffected);
"strict" lets in nothing but SSH, HTTP(S) and WireGuard.

Secrets (database, Valkey and admin passwords) are made the first time and kept in a folder `secrets/` beside the
settings file, never in it: keep that folder private (it is all that's needed to reach the parts).

Each door gets its own Let's Encrypt certificate for the name (`[tls]`): a check from Let's Encrypt that reaches a door
which didn't ask is passed over WireGuard to the others, so a door can get (and renew) its certificate whichever door
the name's addresses send the check to, including a door not yet in DNS.

A server install.sh set up can move into a new cluster (`move_in`), bringing its projects, stored files and codes:
either as one of its machines, or from outside it (its server is then stopped and left as it is).
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # (deploy/fleet/, beside this file)
from fleet.commands import apply, plan, retire, rotate, status  # noqa: E402
from fleet.common import Problem, say  # noqa: E402
from fleet.machines import connect  # noqa: E402
from fleet.settings import load, load_secrets, warnings  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("plan", "apply", "status", "retire", "rotate"))
    ap.add_argument("settings", type=Path, help="the cluster's settings file (see deploy/cluster.example.toml)")
    ap.add_argument("machine", nargs="?", help="retire: the machine taken out of the settings (its address, or host:port for SSH)")
    a = ap.parse_args()
    try:
        c = load(a.settings)
        for w in warnings(c):
            say(f"note: {w}")
        load_secrets(c, make=a.command == "apply")
        if a.command == "retire":
            if not a.machine:
                raise Problem("retire: name the machine (its address)")
            retire(c, a.machine)
            return 0
        # (SSH's control sockets: a short path, since macOS allows 104 bytes for one)
        with tempfile.TemporaryDirectory(prefix="tl-", dir="/tmp" if Path("/tmp").is_dir() else None) as control:
            remotes = connect(c, Path(control), tolerate=a.command in ("status", "rotate"))
            if a.command == "plan":
                plan(c, remotes)
                return 0
            if a.command == "apply":
                apply(c, remotes)
                return 1 if status(c, remotes) else 0
            if a.command == "rotate":
                rotate(c, remotes)
                return 1 if status(c, remotes) else 0
            return 1 if status(c, remotes) else 0
    except Problem as e:
        print(f"cluster: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
