"""Persistent desktop identity for source runs and portable Linux builds.

Wayland compositors find a window's icon through a .desktop file named after
the application; a window icon alone is not shown in the dock. An AppImage is
mounted somewhere temporary on every start, so the launcher and the icon are
written to the user's data directory instead.
"""
import os
from pathlib import Path
import sys

DESKTOP_ID = "noknok"
GENERATED_MARKER = "X-noknok-Generated=true"
ROOT = Path(__file__).resolve().parent


def desktop_exec_argument(value):
    # Desktop-entry string escaping is applied before Exec quoting.
    value = os.fspath(value).replace("%", "%%")
    for character in ("\\", '"', "`", "$"):
        value = value.replace(character, "\\" + character)
    value = value.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r")
    return '"' + value + '"'


def register_linux_desktop(icon_path, desktop_id=DESKTOP_ID, name="noknok"):
    """Write or refresh the launcher and its icon.

    Only launchers created here are refreshed; manually installed entries, and
    ones a system package provides, are left alone.
    """
    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    desktop = data_home / "applications" / f"{desktop_id}.desktop"
    if desktop.exists() and GENERATED_MARKER not in desktop.read_text():
        return
    if not desktop.exists():
        for directory in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":"):
            if directory and (Path(directory) / "applications" / desktop.name).exists():
                return

    if os.environ.get("APPIMAGE"):
        command = [os.environ["APPIMAGE"]]
    elif getattr(sys, "frozen", False):
        command = [sys.executable]
    else:
        command = [sys.executable, str(ROOT / "main.py")]

    icon = data_home / "icons/hicolor/1024x1024/apps" / f"{desktop_id}.png"
    icon_data = Path(icon_path).read_bytes()
    icon.parent.mkdir(parents=True, exist_ok=True)
    if not icon.exists() or icon.read_bytes() != icon_data:
        icon.write_bytes(icon_data)
    contents = (
        f"[Desktop Entry]\nType=Application\nName={name}\n"
        "Comment=Local network service scanner\n"
        f"Exec={' '.join(desktop_exec_argument(argument) for argument in command)}\n"
        f"Icon={icon}\nTerminal=false\nCategories=Network;Utility;\n"
        f"StartupWMClass={desktop_id}\n{GENERATED_MARKER}\n"
    )
    desktop.parent.mkdir(parents=True, exist_ok=True)
    if not desktop.exists() or desktop.read_text() != contents:
        desktop.write_text(contents)
