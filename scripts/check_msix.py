#!/usr/bin/env python3
"""TeXLoom Desktop, the Store's package (packaging/make_msix.py), installed and started on Windows:

- it knows it's the Store's (texloom/packaged.py), so texloom:// links go to its command alias,
  which stays put across updates, not to its versioned folder;
- its writes aren't redirected: its log is in the real %APPDATA%\\texloom, the link in the real registry;
- a login item the downloaded app made is pointed at it.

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
LOG = APPDATA / "texloom" / "texloom.log"
STARTUP = APPDATA / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "TeXLoom.vbs"


def link_command() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\texloom\shell\open\command") as k:
            return winreg.QueryValue(k, None)
    except OSError:
        return ""


def main() -> None:
    assert ALIAS.exists(), f"no command alias at {ALIAS}"
    if os.environ.get("TEXLOOM_HOME"):
        sys.exit("unset TEXLOOM_HOME: this checks the app's own place in AppData")
    # as the downloaded app (in another folder) leaves things
    STARTUP.parent.mkdir(parents=True, exist_ok=True)
    STARTUP.write_text('CreateObject("WScript.Shell").Run "cmd /c ""C:\\Old\\TeXLoom\\TeXLoom.exe"" ""--hidden""", 0, False\n')
    LOG.unlink(missing_ok=True)

    p = subprocess.Popen([str(ALIAS), "--hidden"], env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    try:
        deadline = time.time() + 120
        while time.time() < deadline and not (LOG.exists() and "TeXLoom app" in LOG.read_text(errors="replace")):
            time.sleep(1)
        assert LOG.exists(), f"no log at {LOG}: the package's writes went somewhere else"
        text = LOG.read_text(errors="replace")
        assert "TeXLoom app" in text and "started" in text, f"the app didn't start:\n{text[-3000:]}"
        cmd = link_command()
        assert str(ALIAS).lower() in cmd.lower(), f"texloom:// runs {cmd!r}, not the alias"
        script = STARTUP.read_text()
        assert str(ALIAS) in script and "Old" not in script, f"login item not moved to the alias: {script}"
        print(f"ok: started from {ALIAS}; log in {LOG}; texloom:// and the login item run the alias")
    finally:
        subprocess.run(["taskkill", "/f", "/t", "/im", "TeXLoom.exe"], capture_output=True)
        p.wait(30)
        STARTUP.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
