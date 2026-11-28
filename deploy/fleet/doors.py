"""The front doors: nginx sending to the relays that are well, and each door's certificate (deploy/door/)."""

from __future__ import annotations

import shlex

from .common import ACME_DIR, ACME_PORT, HERE, say
from .machines import File, Remote, put_script
from .settings import Cluster, Machine

DOOR_UNIT = """[Unit]
Description=TeXLoom's front door: nginx sends only to relays that are well (deploy/door-watch.py)
After=nginx.service wg-quick@texloom.service
Wants=nginx.service

[Service]
ExecStart=/usr/bin/python3 /usr/local/lib/texloom/door-watch.py
Restart=always

[Install]
WantedBy=multi-user.target
"""


def door_template(name: str, **values: str) -> str:
    """One of the door's nginx files (deploy/door/), as install.sh writes them for one server: @NAME@ filled in."""
    text = (HERE / "door" / name).read_text()
    for k, v in {"ACME_PORT": str(ACME_PORT), "ACME_DIR": ACME_DIR, **values}.items():
        text = text.replace(f"@{k}@", v)
    return text


def acme_files(c: Cluster, m: Machine) -> list[File]:
    """Let's Encrypt's checks on a door: answered from its own folder, else passed to the other doors (whichever asked
    for a certificate has the answer); and the doors' own server for those, reached only over WireGuard."""
    others = "".join(f"    server {d.wg}:{ACME_PORT};\n" for d in c.of("door") if d is not m) or f"    server 127.0.0.1:{ACME_PORT};\n"
    return [File("/etc/nginx/conf.d/texloom-acme.conf", door_template("texloom-acme.conf", DOORS=others)),
            File("/etc/texloom/door/acme.conf", door_template("acme.conf")),
            File("/etc/letsencrypt/renewal-hooks/deploy/texloom-nginx", door_template("texloom-nginx"), "755")]


# The door's certificate (the file tls.conf names) and when it expires (seconds since 1970; empty if none): for
# `status` and for Prometheus (monitoring's CERT_METRIC)
CERT_EXPIRY = r"""crt=$(sed -n 's/^ssl_certificate \(.*\);$/\1/p' /etc/texloom/door/tls.conf 2>/dev/null)
end=$([ -n "$crt" ] && date -d "$(openssl x509 -enddate -noout -in "$crt" | cut -d= -f2)" +%s || true)
"""


def tls_file(crt: str, key: str) -> File:
    return File("/etc/texloom/door/tls.conf", door_template("tls.conf", CERT=crt, KEY=key))

RELOAD = "if nginx -t -q 2>/dev/null; then systemctl reload nginx; else nginx -t; exit 1; fi\n"


def step_door(c: Cluster, r: Remote) -> None:
    """The health watcher, and (with [tls] certbot) the certificate checks passed between doors."""
    listed = "".join(f"{m.wg}:8787\n" for m in c.of("relay"))
    files = [File("/etc/texloom/relays", "# Written by deploy/cluster.py: every relay, for the front door\n" + listed),
             File("/usr/local/lib/texloom/door-watch.py", (HERE / "door-watch.py").read_text(), "755"),
             File("/etc/systemd/system/texloom-door-watch.service", DOOR_UNIT)]
    if c.certbot:
        files += acme_files(c, r.m)
    tidy = "" if c.certbot else "rm -f /etc/texloom/door/acme.conf /etc/texloom/door/tls.conf /etc/nginx/conf.d/texloom-acme.conf\n"
    r.run(put_script(files) + tidy + f"install -d -m 755 {ACME_DIR}\n" + RELOAD + """
systemctl daemon-reload
systemctl enable -q texloom-door-watch
systemctl restart texloom-door-watch
""")


def door_certificate(c: Cluster, r: Remote, outside: Remote | None) -> None:
    """This door's own certificate from Let's Encrypt (checked through any door), renewed by certbot's timer. A door that
    can't get one yet (the name still points at a server moving in from outside) uses that server's, until it can."""
    live = f"/etc/letsencrypt/live/{c.name}"
    args = (f"certonly --webroot -w {ACME_DIR} -d {shlex.quote(c.name)} --cert-name {shlex.quote(c.name)} "
            f"--non-interactive --agree-tos --quiet "
            + (f"--email {shlex.quote(c.acme['email'])} " if c.acme.get("email") else "--register-unsafely-without-email ")
            + (f"--server {shlex.quote(c.acme['server'])} " if c.acme.get("server") else ""))
    have = r.m.facts.get("cert", "")  # ("own", "copied", or none)
    if have != "own":
        out = r.run(f"certbot {args} 2>&1 && echo got || true")
        if "got" in out.split():
            say(f"  {r.m.name}: has its certificate from Let's Encrypt")
            have = "own"
        elif outside and "-----END" in (pem := outside.run(f"cat {live}/fullchain.pem {live}/privkey.pem 2>/dev/null || true")):
            cut = pem.index("-----BEGIN PRIVATE KEY") if "-----BEGIN PRIVATE KEY" in pem else pem.index("-----BEGIN EC PRIVATE KEY")
            crt, key = pem[:cut], pem[cut:]
            r.run(put_script([File(f"/etc/texloom/tls/{c.name}.crt", crt), File(f"/etc/texloom/tls/{c.name}.key", key, "600")]))
            say(f"  {r.m.name}: uses the certificate of the server moving in until it can get its own (once {c.name} "
                "points at the doors: run `apply` again then)")
            have = "copied"
        elif have != "copied":
            say(f"  {r.m.name}: !! no certificate yet: Let's Encrypt couldn't reach any door through {c.name} (does it "
                f"point at them?); HTTPS waits for the next `apply`\n{out.strip()[-600:]}")
            return
    if have == "copied":
        files, tidy = [tls_file(f"/etc/texloom/tls/{c.name}.crt", f"/etc/texloom/tls/{c.name}.key")], ""
    else:
        files, tidy = [tls_file(f"{live}/fullchain.pem", f"{live}/privkey.pem")], "rm -rf /etc/texloom/tls\n"
    r.run(put_script(files) + """if ! nginx -t -q 2>/dev/null; then
  nginx -t || true; rm -f /etc/texloom/door/tls.conf; systemctl reload nginx
  echo "nginx refused the door's HTTPS settings (above): left without HTTPS" >&2; exit 1
fi
systemctl reload nginx
""" + tidy)
