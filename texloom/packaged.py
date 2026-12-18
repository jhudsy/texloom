"""Is this TeXLoom Desktop from the Microsoft Store (an MSIX package, packaging/msix)?

Windows keeps a packaged app in a folder named after its version, which moves with every update,
and the Store updates it. So AI tools and editors run it through the package's command alias, which
stays put, and the app doesn't offer GitHub's downloads. The package itself declares texloom:// links
and starting at login (packaging/msix/AppxManifest.xml): the app writes neither, and the person turns
starting at login on or off in Windows' Settings. Windows keeps the package's writes to AppData apart
(removed with it), so its settings start as a copy of the downloaded app's and go their own way.
"""

from __future__ import annotations

import functools
import os
import sys
from pathlib import Path

STORE_ID = "9P2F8CVP0P98"
STORE_PAGE = f"ms-windows-store://pdp/?productid={STORE_ID}"
ALIAS = "texloom-desktop.exe"  # the AppExecutionAlias in packaging/msix/AppxManifest.xml
STARTUP_EXE = "TeXLoom-startup.exe"  # what its startup task runs: a copy of TeXLoom.exe (packaging/make_msix.py)
STARTUP_TASK = "TeXLoomAtLogin"  # the startup task's TaskId
STARTUP_SETTINGS = "ms-settings:startupapps"


@functools.cache
def from_store() -> bool:
    """Running from an MSIX package (only the Store's TeXLoom Desktop is one)."""
    if sys.platform != "win32":
        return False
    import ctypes
    size = ctypes.c_uint32(0)
    try:
        err = ctypes.windll.kernel32.GetCurrentPackageFullName(ctypes.byref(size), None)
    except (AttributeError, OSError):  # Windows before 8 has no packages
        return False
    return err != 15700  # APPMODEL_ERROR_NO_PACKAGE; a package answers ERROR_INSUFFICIENT_BUFFER


def app_executable() -> str:
    """What runs this app (or `… mcp`, `… lsp`) from elsewhere: the Store's alias, else this executable."""
    if from_store():
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return str(local / "Microsoft" / "WindowsApps" / ALIAS)
    return sys.executable


def started_at_login() -> bool:
    """Started by the package's startup task, which can't pass --hidden: it runs the copy of the app
    named TeXLoom-startup.exe."""
    return from_store() and Path(sys.executable).name.lower() == STARTUP_EXE.lower()


def starts_at_login() -> bool:
    """Whether the person turned on the package's startup task, as Windows records it (State 2:
    enabled, 4: enabled by policy). False if that can't be read."""
    import ctypes
    import winreg
    size = ctypes.c_uint32(0)
    ctypes.windll.kernel32.GetCurrentPackageFamilyName(ctypes.byref(size), None)
    name = ctypes.create_unicode_buffer(size.value)
    if ctypes.windll.kernel32.GetCurrentPackageFamilyName(ctypes.byref(size), name):
        return False
    key = (r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel"
           rf"\SystemAppData\{name.value}\{STARTUP_TASK}")
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            return winreg.QueryValueEx(k, "State")[0] in (2, 4)
    except OSError:
        return False
