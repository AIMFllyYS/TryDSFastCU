"""Frozen-aware runtime paths, portable/AppData fallback, rotating logging, and Win32 guards.

Designed for both development (`uv run`) and PyInstaller `--onedir --windowed` `.exe`
deployments where `sys.frozen` is True and `sys.stdout` / `sys.stderr` may be `None`.
"""

from __future__ import annotations

import ctypes
import faulthandler
import logging
import os
import subprocess
import sys
import uuid
from ctypes import wintypes
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import IO, Any

APP_DATA_FOLDER_NAME = "TryDeepSeekFastComputerUse"
INSTALLED_MARKER_NAME = ".installed"
DEFAULT_MUTEX_NAME = r"Local\TryDeepSeekFastComputerUse_SingleInstance_v1"
DEFAULT_WINDOW_TITLE = "TryDeepSeekFastComputerUse"

_ERROR_ALREADY_EXISTS = 183
_SW_SHOWNORMAL = 1
_SW_RESTORE = 9
_HANDLER_MARKER_ATTR = "_try_ds_fast_cu_file_handler"

_CRASH_LOG_HANDLE: IO[str] | None = None


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller frozen executable."""
    return bool(getattr(sys, "frozen", False))


def get_bundle_dir() -> Path:
    """Return read-only bundled resource root (`_MEIPASS` when frozen, repo root in dev)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    here = Path(__file__).resolve()
    repo_root = here.parent.parent.parent.parent
    if (repo_root / "pyproject.toml").exists():
        return repo_root
    return Path.cwd()


def get_app_base_dir() -> Path:
    """Return executable directory when frozen, or current working directory in dev."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path.cwd()


def _is_directory_writable(directory: Path) -> bool:
    probe_file: Path | None = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe_file = directory / f".write_probe_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        probe_file.write_bytes(b"ok")
        return True
    except OSError:
        return False
    finally:
        if probe_file is not None:
            try:
                probe_file.unlink(missing_ok=True)
            except OSError:
                pass


def is_installed_mode(app_dir: Path | None = None) -> bool:
    """Return True when running as an installed edition (marked by `.installed`).

    In dev mode (`not is_frozen()`), returns True only when an explicit `app_dir`
    containing `.installed` is passed (for unit testing).
    """
    if app_dir is None and not is_frozen():
        return False
    target = Path(app_dir) if app_dir is not None else get_app_base_dir()
    try:
        return (target / INSTALLED_MARKER_NAME).is_file()
    except OSError:
        return False


def resolve_writable_base_dir(
    app_dir: Path | None = None,
    local_appdata: Path | None = None,
) -> tuple[Path, bool]:
    """Resolve writable base directory for `.env` and `data/`.

    Returns `(base_dir, is_portable)`:
    - If `target` is marked as an installed edition (`.installed` file exists) ->
      uses `<LOCALAPPDATA>/TryDeepSeekFastComputerUse` and returns `(dir, False)`
      so installer upgrades preserve API keys, settings, and session history.
    - Else if `target` (`app_dir` or `get_app_base_dir()`) is writable ->
      returns `(target, True)` (Portable Mode).
    - Else if read-only (e.g., `C:\\Program Files`) -> falls back to
      `<LOCALAPPDATA>/TryDeepSeekFastComputerUse` and returns `(fallback, False)`.
    """
    target = Path(app_dir) if app_dir is not None else get_app_base_dir()
    if not is_installed_mode(target) and _is_directory_writable(target):
        return target, True

    if local_appdata is not None:
        base_local = Path(local_appdata)
    else:
        env_local = os.environ.get("LOCALAPPDATA", "").strip()
        base_local = Path(env_local) if env_local else Path.home()
    fallback = base_local / APP_DATA_FOLDER_NAME
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback, False


def get_default_dotenv_path() -> Path:
    base, _ = resolve_writable_base_dir()
    return base / ".env"


def get_default_data_dir() -> Path:
    base, _ = resolve_writable_base_dir()
    return base / "data"


def get_default_log_path() -> Path:
    return get_default_data_dir() / "app.log"


def setup_file_logging(
    log_path: Path | None = None,
    level: int = logging.INFO,
) -> Path:
    """Configure UTF-8 rotating file logging & faulthandler safely in `--windowed` mode.

    Works cleanly even when `sys.stdout` and `sys.stderr` are `None`.
    """
    global _CRASH_LOG_HANDLE

    target = Path(log_path) if log_path is not None else get_default_log_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    # Remove any previous file handler installed by this helper (idempotent)
    for existing in list(root_logger.handlers):
        if getattr(existing, _HANDLER_MARKER_ATTR, False):
            root_logger.removeHandler(existing)
            try:
                existing.close()
            except Exception:
                pass

    handler = RotatingFileHandler(
        target,
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    handler.setLevel(level)
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s [%(levelname)s] %(name)s (%(threadName)s): %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    setattr(handler, _HANDLER_MARKER_ATTR, True)
    root_logger.addHandler(handler)

    # Attach faulthandler to a dedicated crash log file so `--windowed` (`stderr is None`) never fails
    crash_log_path = target.with_name(f"{target.stem}_crash.log")
    try:
        new_handle = crash_log_path.open("a", encoding="utf-8")
        try:
            faulthandler.enable(file=new_handle, all_threads=True)
        except Exception:
            new_handle.close()
            raise
        old_handle = _CRASH_LOG_HANDLE
        _CRASH_LOG_HANDLE = new_handle
        if old_handle is not None and not old_handle.closed:
            try:
                old_handle.close()
            except Exception:
                pass
    except Exception:
        logging.getLogger(__name__).debug("faulthandler attachment skipped", exc_info=True)

    return target


def _load_win32_mutex_dlls() -> tuple[Any, Any] | None:
    if sys.platform != "win32":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    return kernel32, user32


class SingleInstanceGuard:
    """Win32 named-mutex single-instance lock with existing-window activation."""

    def __init__(
        self,
        mutex_name: str = DEFAULT_MUTEX_NAME,
        window_title: str = DEFAULT_WINDOW_TITLE,
    ) -> None:
        self.mutex_name = mutex_name
        self.window_title = window_title
        self._handle: int | None = None
        self._dlls = _load_win32_mutex_dlls()

    @property
    def is_acquired(self) -> bool:
        return self._handle is not None

    def acquire(self) -> bool:
        """Acquire named mutex. Returns True if primary instance, False if already running."""
        if self._handle is not None:
            return True
        if self._dlls is None:
            self._handle = 1
            return True

        kernel32, _ = self._dlls
        ctypes.set_last_error(0)
        handle = kernel32.CreateMutexW(None, False, self.mutex_name)
        last_error = ctypes.get_last_error()
        if not handle:
            return True
        if last_error == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        self._handle = int(handle)
        return True

    def notify_existing_window(self) -> bool:
        """Restore and focus the already-running instance's window by title."""
        if self._dlls is None:
            return False
        _, user32 = self._dlls
        hwnd = user32.FindWindowW(None, self.window_title)
        if not hwnd:
            return False
        user32.ShowWindow(hwnd, _SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return True

    def release(self) -> None:
        """Release mutex handle cleanly (idempotent)."""
        if self._handle is None:
            return
        handle = self._handle
        self._handle = None
        if self._dlls is not None:
            kernel32, _ = self._dlls
            kernel32.CloseHandle(wintypes.HANDLE(handle))

    def __enter__(self) -> SingleInstanceGuard:
        self.acquire()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


def relaunch_as_admin(extra_args: list[str] | None = None) -> bool:
    """Relaunch the current app elevated via Win32 `ShellExecuteW(..., 'runas', ...)`."""
    if sys.platform != "win32":
        return False
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteW.argtypes = [
        wintypes.HWND,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_int,
    ]
    shell32.ShellExecuteW.restype = ctypes.c_void_p

    args = list(extra_args or [])
    if is_frozen():
        exe = sys.executable
        cmd_args = args
    else:
        exe = sys.executable
        cmd_args = ["-m", "try_ds_fast_cu.main", *args]

    params = subprocess.list2cmdline(cmd_args) if cmd_args else ""
    work_dir = str(get_app_base_dir())
    result = shell32.ShellExecuteW(None, "runas", exe, params, work_dir, _SW_SHOWNORMAL)
    return bool(result is not None and int(result) > 32)


def open_directory_in_explorer(path: Path) -> bool:
    """Create `path` if missing and open it in Windows File Explorer."""
    target = Path(path)
    try:
        target.mkdir(parents=True, exist_ok=True)
        os.startfile(str(target))  # type: ignore[attr-defined]
        return True
    except (OSError, AttributeError):
        return False
