"""The environment to run the host's own programs with.

Inside the AppImage the process environment points at the bundled libraries
(LD_LIBRARY_PATH and friends). A host program started with it, such as arp or
xdg-open, loads the bundled C library with the host's loader and crashes.
AppRun therefore records the environment it was started with in
NOKNOK_HOST_ENV, and host programs get that one back.
"""
import base64
import os

SNAPSHOT = "NOKNOK_HOST_ENV"


def in_appimage() -> bool:
    return bool(os.environ.get(SNAPSHOT))


def external_process_environment() -> dict:
    environment = os.environ.copy()
    snapshot = environment.get(SNAPSHOT)
    if snapshot:
        try:
            entries = base64.b64decode(snapshot, validate=True).split(b"\0")
            restored = dict(os.fsdecode(entry).split("=", 1) for entry in entries if entry)
        except (ValueError, UnicodeError):
            restored = {}
        if "PATH" in restored:
            environment = restored
        else:
            # A damaged snapshot: at least keep the bundled libraries out.
            for name in ("LD_LIBRARY_PATH", "LD_PRELOAD"):
                environment.pop(name, None)
        for name in list(environment):
            if name in {"APPDIR", "APPIMAGE", "ARGV0", "OWD", SNAPSHOT, "NOKNOK_LAUNCHER", "GIO_MODULE_DIR"} \
                    or name.startswith(("SHARUN_", "URUNTIME_")):
                environment.pop(name, None)
    elif "LD_LIBRARY_PATH_ORIG" in environment:
        # A plain PyInstaller build keeps the original value here.
        environment["LD_LIBRARY_PATH"] = environment.pop("LD_LIBRARY_PATH_ORIG")
    return environment
