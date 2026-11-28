"""Backups on every relay (deploy/texloom-backup), with restic, and the bucket's copy (rclone)."""

from __future__ import annotations

import secrets
import shlex

from .common import Problem, say
from .machines import File, Remote, put_script
from .settings import Cluster


def backup_files(c: Cluster) -> list[File]:
    """A relay's backup settings (deploy/texloom-backup): restic's repository, password and keys, and rclone's for the
    bucket's copy. Every relay has them: each tries every hour, and the first to begin makes the hour's backup."""
    b, d = c.backup, c.path.parent

    def read(setting: str, path: str) -> str:
        try:
            return (d / path).expanduser().read_text().strip()
        except OSError as e:
            raise Problem(f"[backup] {setting} {path}: {e.strerror}") from None
    pw = b.get("password_file", "secrets/restic-password")
    if not (d / pw).expanduser().exists() and pw == "secrets/restic-password":  # (made the first time, as the other secrets)
        f = d / pw
        f.parent.mkdir(mode=0o700, exist_ok=True)
        f.write_text(secrets.token_urlsafe(32) + "\n")
        f.chmod(0o600)
        say(f"  backups: made a password for them in {f}: keep a copy somewhere else (without it they can't be read)")
    env = [f"RESTIC_REPOSITORY={b['repository']}", "RESTIC_PASSWORD_FILE=/etc/texloom/restic-password",
           f"KEEP_HOURLY={int(b.get('keep_hourly', 48))}", f"KEEP_DAILY={int(b.get('keep_daily', 30))}"]
    if b.get("keys_file"):
        env += [line.strip() for line in read("keys_file", b["keys_file"]).splitlines()
                if line.strip() and not line.startswith("#")]
    if b.get("healthcheck_url"):
        env.append(f"HEALTHCHECK_URL={b['healthcheck_url']}")
    files = [File("/etc/texloom/restic-password", read("password_file", pw) + "\n", "600")]
    if copy := b.get("bucket_copy"):
        def remote(name: str, bucket: dict, secret: str) -> str:
            return (f"[{name}]\ntype = s3\nprovider = Other\nendpoint = {bucket.get('endpoint', '')}\n"
                    f"region = {bucket.get('region', 'auto')}\naccess_key_id = {bucket.get('key_id', '')}\n"
                    f"secret_access_key = {secret}\nno_check_bucket = true\n\n")
        files.append(File("/etc/texloom/rclone.conf", "# Written by deploy/cluster.py: the bucket, and where it is copied\n"
                          + remote("source", c.bucket, c.secrets.get("s3", ""))
                          + remote("copy", copy, read("bucket_copy.secret_file", copy.get("secret_file", ""))
                                   if copy.get("secret_file") else ""), "600"))
        env += [f"BUCKET_SOURCE={c.bucket['url'].removeprefix('s3://')}", f"BUCKET_COPY=copy:{copy['url'].removeprefix('s3://')}"]
    files.append(File("/etc/texloom/backup.env", "# Written by deploy/cluster.py ([backup]): deploy/texloom-backup's settings\n"
                      + "".join(f"{shlex.quote(line.split('=', 1)[0])}={shlex.quote(line.split('=', 1)[1])}\n" for line in env),
                      "600"))
    return files


def step_backup(c: Cluster, r: Remote) -> None:
    if not c.backup:
        r.run("rm -f /etc/texloom/backup.env /etc/texloom/restic-password /etc/texloom/rclone.conf\n")
        return
    r.run(put_script(backup_files(c)))
