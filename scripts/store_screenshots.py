#!/usr/bin/env python3
"""Screenshots of the desktop app for its Microsoft Store listing (TeXLoom Desktop), from real
projects: a throwaway server, a few sample LaTeX projects on it, a co-author's computer editing one
of them, and the app's own window and dialogs on top, each grabbed and set on a 16:9 backdrop.

    uv run --extra app --extra server python scripts/store_screenshots.py [OUT]   # PNGs in OUT (store-screenshots/)

Run on Windows for the Windows look (.github/workflows/store-screenshots.yml); elsewhere it gives
the same pictures in that system's style, to check them. Settings live in a throwaway TEXLOOM_HOME.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "store-screenshots").resolve()
if sys.platform != "win32":  # (on Windows the real platform: offscreen there finds no fonts)
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["TEXLOOM_HOME"] = HOME = tempfile.mkdtemp(prefix="texloom-shots-")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from checklib import CLI, PY, server  # noqa: E402
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

PAPER = r"""\documentclass{article}
\usepackage{amsmath}
\title{Sparse Attention for Long Scientific Documents}
\author{Ana Ruiz \and Jonas Weber \and Mei Chen}
\begin{document}
\maketitle
\begin{abstract}
We show that a learned sparsity pattern keeps 97\% of full attention's accuracy on documents of
100{,}000 tokens while using a tenth of the memory.
\end{abstract}
\input{sections/introduction}
\input{sections/method}
\input{sections/results}
\bibliographystyle{plain}
\bibliography{refs}
\end{document}
"""

PROJECTS = {  # folder: (project name, {file: text})
    "sparse-attention": ("Sparse Attention for Long Documents", {
        "main.tex": PAPER,
        "sections/introduction.tex": "\\section{Introduction}\nLong documents strain attention: its cost grows with the square of their length.\n",
        "sections/method.tex": "\\section{Method}\nEach token attends to a learned set of $k \\ll n$ others.\n",
        "sections/results.tex": "\\section{Results}\nTable~\\ref{tab:main} compares memory and accuracy.\n",
        "refs.bib": "@article{vaswani2017,\n  title={Attention Is All You Need},\n  author={Vaswani, Ashish and others},\n  year={2017}\n}\n",
    }),
    "thesis": ("PhD Thesis", {
        "thesis.tex": "\\documentclass{report}\n\\begin{document}\n\\include{chapters/background}\n\\include{chapters/methods}\n\\end{document}\n",
        "chapters/background.tex": "\\chapter{Background}\n",
        "chapters/methods.tex": "\\chapter{Methods}\n",
    }),
    "grant": ("Research Grant Proposal", {
        "proposal.tex": "\\documentclass{article}\n\\begin{document}\n\\section{Case for support}\n\\end{document}\n",
    }),
    "lecture-notes": ("Logic Lecture Notes", {
        "notes.tex": "\\documentclass{book}\n\\begin{document}\n\\chapter{Propositional logic}\n\\end{document}\n",
    }),
}


def settle(ms: int) -> None:
    end = QtCore.QDeadlineTimer(ms)
    while not end.hasExpired():
        QtWidgets.QApplication.processEvents(QtCore.QEventLoop.AllEvents, 20)


def wait_for(cond, secs: float, what: str) -> None:
    end = time.monotonic() + secs
    while not cond():
        if time.monotonic() > end:
            raise SystemExit(f"timed out: {what}")
        settle(200)


def backdrop(shot: QtGui.QPixmap, over: QtGui.QPixmap | None = None, title: str = "TeXLoom") -> QtGui.QImage:
    """The window (and a dialog over it) on a 16:9 backdrop in TeXLoom's green just larger than it
    (at least 1366×768, the Store's smallest), with a title bar and shadow, as on a Windows desktop."""
    bar = 32
    W = max(1366, shot.width() + 240, (shot.height() + bar + 120) * 16 // 9)
    H = W * 9 // 16
    img = QtGui.QImage(W, H, QtGui.QImage.Format_ARGB32)
    p = QtGui.QPainter(img)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    g = QtGui.QLinearGradient(0, 0, W, H)
    g.setColorAt(0, QtGui.QColor("#2f5d50"))
    g.setColorAt(1, QtGui.QColor("#a8d8c5"))
    p.fillRect(img.rect(), g)

    def window(pm: QtGui.QPixmap, x: int, y: int, title: str) -> None:
        w, h = pm.width(), pm.height() + bar
        for i in range(24, 0, -2):  # a soft shadow
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor(0, 0, 0, 6))
            p.drawRoundedRect(x - i, y - i + 8, w + 2 * i, h + 2 * i, 12 + i, 12 + i)
        path = QtGui.QPainterPath()
        path.addRoundedRect(x, y, w, h, 8, 8)
        p.save()
        p.setClipPath(path)
        p.fillRect(x, y, w, bar, QtGui.QColor("#f3f3f3"))
        icon = QtGui.QPixmap(str(ROOT / "texloom" / "assets" / "icon.png")).scaled(16, 16, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)
        p.drawPixmap(x + 12, y + 8, icon)
        p.setPen(QtGui.QColor("#1b1b1b"))
        f = QtGui.QFont("Segoe UI", 9)
        p.setFont(f)
        p.drawText(QtCore.QRect(x + 38, y, w, bar), QtCore.Qt.AlignVCenter, title)
        for k, glyph in enumerate(("✕", "☐", "—")):
            p.drawText(QtCore.QRect(x + w - 46 * (k + 1), y, 46, bar), QtCore.Qt.AlignCenter, glyph)
        p.fillRect(x, y + bar, pm.width(), pm.height(), QtWidgets.QApplication.palette().window())
        p.drawPixmap(x, y + bar, pm)
        p.restore()

    x, y = (W - shot.width()) // 2, (H - shot.height() - bar) // 2
    window(shot, x, y, "TeXLoom")
    if over is not None:
        p.fillRect(img.rect(), QtGui.QColor(0, 0, 0, 40))
        window(over, (W - over.width()) // 2, (H - over.height() - bar) // 2, title)
    p.end()
    return img


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="texloom-shots-work-"))
    with server("shots") as srv:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        # where someone would keep them (on CI's throwaway Windows machine: a path that reads naturally)
        docs = Path(r"C:\Users\Ana\Documents\Papers") if sys.platform == "win32" else work / "Documents"
        for folder, (name, files) in PROJECTS.items():
            d = docs / folder
            for rel, text in files.items():
                (d / rel).parent.mkdir(parents=True, exist_ok=True)
                (d / rel).write_text(text, encoding="utf-8")
            subprocess.run(PY + [CLI, "new", str(d), "--server", srv.url, "--name", name], cwd=ROOT, env=env, check=True,
                           capture_output=True)
        # a co-author's computer on the paper, editing it while the app watches
        coauthor = work / "coauthor"
        (coauthor / "home").mkdir(parents=True)
        cenv = {**env, "TEXLOOM_HOME": str(coauthor / "home")}
        link = subprocess.run(PY + [CLI, "links", str(docs / "sparse-attention")], cwd=ROOT, env=env, check=True,
                              capture_output=True, text=True).stdout
        edit_link = next(w for w in link.split() if w.startswith("http") and "#" in w)
        subprocess.run(PY + [CLI, "clone", edit_link, str(coauthor / "paper")], cwd=ROOT, env=cenv, check=True, capture_output=True)
        runner = subprocess.Popen(PY + [CLI, "run", str(coauthor / "paper")], cwd=ROOT, env=cenv,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            return shoot(docs, coauthor / "paper")
        finally:
            runner.terminate()
            runner.wait(20)


def shoot(docs: Path, theirs: Path) -> int:
    import logging

    from texloom import app as appmod
    from texloom import dialogs_tools
    from texloom.dialogs_share import LinksDialog
    from texloom.dialogs_share import ShareFolderDialog
    from texloom.ui import DEFAULT_SERVER, Engine, describe, project_name

    app = QtWidgets.QApplication(sys.argv[:1])
    if sys.platform == "win32":
        app.setStyle("windows11")
    app.setQuitOnLastWindowClosed(False)
    QtGui.QDesktopServices.openUrl = lambda url: True
    # the activity log, as the app's main() sets it up
    activity = appmod.Activity()
    activity.setLevel(logging.INFO)
    logging.getLogger().setLevel(logging.INFO)
    logging.getLogger().addHandler(activity)
    activity.addFilter(appmod.FolderTag())
    logging.getLogger("watchfiles").setLevel(logging.WARNING)
    # the command the Store's app gives AI tools (packaged.app_executable), for Ana
    dialogs_tools.from_store = lambda: True
    dialogs_tools.texloom_command = lambda: (r"C:\Users\Ana\AppData\Local\Microsoft\WindowsApps\texloom-desktop.exe", False)
    engine = Engine()
    win = appmod.Window(engine, activity)
    engine.start()
    win.resize(1440, 860)  # (CI's Windows screen is 1024×768: Windows fits it to that)
    win.show_window()
    folders = [(docs / f).resolve() for f in PROJECTS]
    wait_for(lambda: all(describe(d, engine)[0].startswith("Up to date") for d in folders), 120, "every project up to date")

    # an afternoon's work on the paper, in its activity: the co-author's edits arriving, Ana's going out
    paper = folders[0]
    activity.lines.clear()  # (not the start-up lines, which name the throwaway server)

    def append(folder: Path, rel: str, text: str) -> None:
        f = folder / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text((f.read_text(encoding="utf-8") if f.exists() else "") + text, encoding="utf-8")
        mine = (paper / rel)
        wait_for(lambda: mine.exists() and text in mine.read_text(encoding="utf-8"), 60, f"{rel} in step")
        settle(1200)

    append(theirs, "sections/introduction.tex", "We keep its cost near-linear without losing accuracy.\n")
    append(paper, "sections/method.tex", "The pattern is learned jointly with the model, at no extra cost.\n")
    append(theirs, "sections/results.tex", "Memory falls tenfold on every benchmark.\n")
    append(theirs, "refs.bib", "@article{child2019,\n  title={Generating Long Sequences with Sparse Transformers},\n  year={2019}\n}\n")
    append(paper, "main.tex", "% camera-ready\n")
    win.refresh()
    win.select_folder(paper)
    if hasattr(win, "show_activity"):
        win.show_activity(True)
    settle(1500)

    shots = []
    main_pm = win.grab()
    shots.append(("1-projects", backdrop(main_pm)))

    links = LinksDialog(paper, win, engine, project_name(paper, engine))
    links.show()
    settle(800)
    shots.append(("2-share-links", backdrop(main_pm, links.grab(), links.windowTitle())))
    links.close()

    tool = dialogs_tools.ConnectToolDialog(paper, win)
    tool.show()
    settle(800)
    shots.append(("3-ai-tools", backdrop(main_pm, tool.grab(), tool.windowTitle())))
    tool.close()

    new = ShareFolderDialog(engine, win, DEFAULT_SERVER)  # filled in as someone would
    new.folder.setText(str(docs / "retrieval-survey"))
    new.name.setText("A Survey of Retrieval Models")
    new.me.setText("Ana Ruiz")
    new.folder.setCursorPosition(0)
    new.show()
    settle(1500)
    shots.append(("4-new-project", backdrop(main_pm, new.grab(), new.windowTitle())))
    new.close()

    for name, img in shots:
        img.save(str(OUT / f"{name}.png"))
        print(OUT / f"{name}.png")
    engine.loop.call_soon_threadsafe(engine.loop.stop)
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    if sys.platform == "win32":  # as in check_app.py: Qt's shutdown on Windows can crash after the work is done
        import ctypes
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        k.TerminateProcess(k.GetCurrentProcess(), code)
    os._exit(code)
