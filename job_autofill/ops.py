"""Running it day to day: a log file per day, keeping the computer awake during a run, tidying old runs."""
from __future__ import annotations

import contextlib
import re
import datetime as _dt
import shutil
import sys
import time
from pathlib import Path
from typing import Callable, Iterator


class DailyLog:
    """A ``log`` function that prints and also appends to ``runs/logs/YYYY-MM-DD.log``.

    Pass it to AutoFill / ApplicationAgent:  ``AutoFill(profile, log=DailyLog("runs/logs"))``.
    The file holds what the terminal showed (including the values typed into forms), so it stays on your computer.
    """

    def __init__(self, directory: str | Path = "runs/logs", echo: Callable[[str], None] | None = print):
        self.directory = Path(directory)
        self.echo = echo
        self._failed = False

    @property
    def path(self) -> Path:
        return self.directory / f"{_dt.date.today().isoformat()}.log"

    def __call__(self, message: str) -> None:
        if self.echo:
            self.echo(message)
        if self._failed:
            return
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            stamp = _dt.datetime.now().strftime("%H:%M:%S")
            with self.path.open("a", encoding="utf-8") as fh:
                for line in str(message).splitlines() or [""]:
                    fh.write(f"{stamp} {line}\n")
        except Exception as e:       # a full disk / locked file must never stop an application
            self._failed = True
            if self.echo:
                self.echo(f"  ⚠ couldn't write the log file ({e}) – carrying on without it")


@contextlib.contextmanager
def keep_awake(enabled: bool = True) -> Iterator[None]:
    """Stops Windows going to sleep while an application runs (the screen may still turn off).
    Does nothing on other systems or when disabled."""
    if not enabled or sys.platform != "win32":
        yield
        return
    import ctypes
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    except Exception:
        pass
    try:
        yield
    finally:
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
        except Exception:
            pass


RUN_DIR_RE = re.compile(r"^\d{8}-\d{6}-")


def cleanup(runs_dir: str | Path = "runs", older_than_days: float = 30, *, dry_run: bool = False,
            keep_reports: bool = True) -> dict:
    """Free disk space: delete screenshots and saved pages from runs older than ``older_than_days``, and old
    daily logs. Never touches ``applications.json`` (what you've applied to – it prevents duplicates) or
    ``state/`` (what lets a paused application carry on). ``keep_reports`` keeps each run's report.json.
    Returns what was – or with ``dry_run`` would be – removed."""
    root = Path(runs_dir)
    cutoff = time.time() - older_than_days * 86400
    out: dict = {"removed": [], "bytes": 0, "dry_run": dry_run}
    if not root.exists():
        return out

    def drop(f: Path) -> None:
        try:
            out["bytes"] += f.stat().st_size
            out["removed"].append(str(f))
            if not dry_run:
                f.unlink()
        except OSError:
            pass

    for p in sorted(root.iterdir()):
        try:
            if p.is_dir() and RUN_DIR_RE.match(p.name) and p.stat().st_mtime < cutoff:
                for f in sorted(p.rglob("*")):
                    if f.is_file() and not (keep_reports and f.name == "report.json"):
                        drop(f)
                if not dry_run and not any(p.rglob("*.*")):
                    shutil.rmtree(p, ignore_errors=True)
            elif p.is_dir() and p.name == "logs":
                for f in p.glob("*.log"):
                    if f.stat().st_mtime < cutoff:
                        drop(f)
        except OSError:
            continue
    return out
