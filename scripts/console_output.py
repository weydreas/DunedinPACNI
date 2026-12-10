"""Local command logs and compact console output; no change to computation."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def verbose():
    return os.environ.get("PACNI_VERBOSE", "").strip().lower() in ("1", "true", "yes")


class LoggedCommandError(RuntimeError):
    pass


def tail(path, limit=16):
    with path.open("rb") as stream:
        stream.seek(0, os.SEEK_END)
        stream.seek(max(0, stream.tell() - 32768))
        return "\n".join(stream.read().decode("utf-8", errors="replace").splitlines()[-limit:])


def run_logged(args, log_dir, label):
    """Redirect both streams to a unique file without PIPE buffering/deadlock.

    If opening a log fails, keep console diagnostics instead. Never retry
    a command merely because it failed or was interrupted.
    """
    if verbose():
        print("+", " ".join(map(str, args)), flush=True)
        return subprocess.run(args, check=True)
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        fd, filename = tempfile.mkstemp(prefix=label + "-", suffix=".log", dir=log_dir)
    except OSError as error:
        print("Cannot open local command log; showing full output:", error, flush=True)
        return subprocess.run(args, check=True)
    path = Path(filename)
    print(label + " running. Full log: " + str(path), flush=True)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(("+ " + " ".join(map(str, args)) + "\n").encode("utf-8"))
            stream.flush()
            result = subprocess.run(args, stdout=stream, stderr=subprocess.STDOUT, check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        try:
            detail = tail(path)
        except OSError:
            detail = "(Log tail unavailable)"
        raise LoggedCommandError(
            label + " failed: " + str(error) + "\nFull log: " + str(path)
            + "\nLast diagnostic lines:\n" + detail) from error
    print(label + " finished. Full log: " + str(path), flush=True)
    return result


class ConsoleFrame:
    """Replace the visible progress screen on VT-capable interactive terminals.

    Redirected output and unsupported consoles get plain periodic snapshots.
    Never emit escape sequences into a redirected log.
    """
    def __init__(self, stream=None):
        self.stream = sys.stderr if stream is None else stream
        self.mode = None
        self.handle = None
        self.live = False
        if verbose() or not getattr(self.stream, "isatty", lambda: False)():
            return
        if os.name != "nt":
            self.live = os.environ.get("TERM", "") not in ("", "dumb")
            return
        try:
            import ctypes
            from ctypes import wintypes
            import msvcrt
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            get_mode = kernel.GetConsoleMode
            set_mode = kernel.SetConsoleMode
            get_mode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            set_mode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            handle = wintypes.HANDLE(msvcrt.get_osfhandle(self.stream.fileno()))
            mode = wintypes.DWORD()
            if get_mode(handle, ctypes.byref(mode)) and set_mode(handle, mode.value | 4):
                self.mode, self.handle, self.set_mode = mode.value, handle, set_mode
                self.live = True
        except (OSError, ValueError, AttributeError, ImportError):
            pass

    def show(self, text):
        try:
            print(("\x1b[2J\x1b[H" if self.live else "") + text,
                  file=self.stream, flush=True)
        except (OSError, UnicodeError, ValueError):
            pass

    def close(self):
        if self.handle is not None:
            self.set_mode(self.handle, self.mode)
            self.handle = None
