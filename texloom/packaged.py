"""Is this TeXLoom Desktop from the Microsoft Store (an MSIX package, packaging/msix)?

Windows keeps a packaged app in a folder named after its version, which moves with every update,
and the Store updates it. So what starts the app again later (the login item, texloom:// links, AI
tools and editors) runs it through the package's command alias, which stays put, and the app
doesn't offer GitHub's downloads. The package turns off Windows' redirection of the app's writes
(AppData, the registry), so its settings, login item and link handler are where the downloaded
app's are: someone moving from one to the other keeps them.
"""

from __future__ import annotations

import functools
import os
import sys
from pathlib import Path

STORE_ID = "9P2F8CVP0P98"
STORE_PAGE = f"ms-windows-store://pdp/?productid={STORE_ID}"
ALIAS = "texloom-desktop.exe"  # the AppExecutionAlias in packaging/msix/AppxManifest.xml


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
