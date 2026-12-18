#!/usr/bin/env python3
"""TeXLoom Desktop, the Store's package (packaging/make_msix.py), installed and started on Windows:

- it knows it's the Store's (texloom/packaged.py) and keeps to its package: its settings and log in
  the package's own AppData, which Windows removes with it; no texloom:// handler in the registry,
  and the downloaded app's login item left alone (the package declares both itself);
- a texloom:// link starts it (the package's protocol);
- the copy its startup task runs, TeXLoom-startup.exe, is in the package.

App builds run it after installing the package signed for testing (.github/workflows/app.yml).
It changes this user's TeXLoom settings, so: a throwaway Windows machine only.

    python scripts/check_msix.py
"""
import os
import subprocess
import sys
import time
import winreg
from pathlib import Path

ALIAS = Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "WindowsApps" / "texloom-desktop.exe"
APPDATA = Path(os.environ["APPDATA"])
REAL_LOG = APPDATA / "texloom" / "texloom.log"  # the downloaded app's
STARTUP = APPDATA / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "TeXLoom.vbs"
OLD_ITEM = 'CreateObject("WScript.Shell").Run "cmd /c ""C:\\Old\\TeXLoom\\TeXLoom.exe"" ""--hidden""", 0, False\n'


def package_log() -> Path:
    found = list((Path(os.environ["LOCALAPPDATA"]) / "Packages").glob("NirOren.TeXLoomDesktop_*"))
    assert found, "the package has no folder in %LOCALAPPDATA%\\Packages"
    return found[0] / "LocalCache" / "Roaming" / "texloom" / "texloom.log"


def install_folder() -> Path:
    out = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-AppxPackage NirOren.TeXLoomDesktop).InstallLocation"],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out, "Get-AppxPackage doesn't know the package"
    return Path(out)


def link_command() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\texloom\shell\open\command") as k:
            return winreg.QueryValue(k, None)
    except OSError:
        return ""


def started(log: Path) -> None:
    deadline = time.time() + 120
    while time.time() < deadline and not (log.exists() and "TeXLoom app" in log.read_text(errors="replace")):
        time.sleep(1)
    assert log.exists(), f"no log at {log}: the package's writes went somewhere else"
    text = log.read_text(errors="replace")
    assert "TeXLoom app" in text and "started" in text, f"the app didn't start:\n{text[-3000:]}"


def stop(p: subprocess.Popen | None = None) -> None:
    subprocess.run(["taskkill", "/f", "/t", "/im", "TeXLoom.exe"], capture_output=True)
    if p:
        p.wait(30)
    time.sleep(2)


def main() -> None:
    assert ALIAS.exists(), f"no command alias at {ALIAS}"
    if os.environ.get("TEXLOOM_HOME"):
        sys.exit("unset TEXLOOM_HOME: this checks the app's own place in AppData")
    assert (install_folder() / "TeXLoom-startup.exe").exists(), "no TeXLoom-startup.exe for the startup task"
    # as the downloaded app (in another folder) leaves things
    STARTUP.parent.mkdir(parents=True, exist_ok=True)
    STARTUP.write_text(OLD_ITEM)
    REAL_LOG.unlink(missing_ok=True)
    before = link_command()
    log = package_log()
    log.unlink(missing_ok=True)

    p = subprocess.Popen([str(ALIAS), "--hidden"], env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    try:
        started(log)
        assert not REAL_LOG.exists(), f"the package wrote to the real {REAL_LOG}"
        assert link_command() == before, f"the package wrote a texloom:// handler: {link_command()!r}"
        assert STARTUP.read_text() == OLD_ITEM, "the package changed the downloaded app's login item"
        stop(p)

        log.unlink()
        os.startfile("texloom://check")  # nothing to do: the window opens
        started(log)
        print(f"ok: started from {ALIAS} and from a texloom:// link; its log in {log}; nothing written outside the package")
    finally:
        stop()
        STARTUP.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
