"""Package noknok for the platform this runs on.

    macOS    dist/noknok.app, and noknok-v<version>-macos-<arch>.dmg when create-dmg is installed
    Windows  dist/noknok/, and noknok-v<version>-windows-<arch>.zip
    Linux    dist/noknok/, and dist/noknok-v<version>-x86_64.AppImage

Needs PyInstaller in the environment that runs this script.

macOS extras:
    brew install create-dmg
    xcrun notarytool store-credentials notarytool-creds --apple-id your@apple.id --team-id "XXXXXXXXXX" --password "xxxx-xxxx-xxxx-xxxx"
"""
import argparse
import ast
import glob
import itertools
import os
import platform
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

PKG_BASE = os.fspath(Path(__file__).resolve().parents[1])
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.chdir(PKG_BASE)

NAME = "noknok"
BUNDLE_ID = "com.github.buganini.noknok"
SYSTEM = platform.system()
ARCH = {"AMD64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())
APP = f"dist/{NAME}.app"
# Shown by macOS when it asks the user for permission.
USAGE = {
    "NSBluetoothAlwaysUsageDescription": "noknok scans for Bluetooth LE devices when BLE is enabled.",
    "NSLocalNetworkUsageDescription": "noknok discovers devices and services on the local network.",
    "NSBonjourServices": ["_services._dns-sd._udp"],
}


def version():
    tree = ast.parse(Path("main.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "VERSION" for target in node.targets):
            return ast.literal_eval(node.value)
    raise ValueError("VERSION not found in main.py")


def icon(extension):
    path = os.path.join("resources", f"icon.{extension}")
    return path if os.path.exists(path) else None


parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("--sign", metavar="IDENTITY",
                    help='macOS: codesign identity, "Developer ID Application: NAME (TEAMID)"; '
                         "asked for when omitted and run from a terminal")
parser.add_argument("--no-sign", action="store_true", help="macOS: do not sign and do not ask")
parser.add_argument("--notarize", metavar="PROFILE", default="notarytool-creds",
                    help="macOS: notarytool keychain profile used when signing (default: %(default)s)")
parser.add_argument("--no-archive", action="store_true", help="stop after PyInstaller: no dmg / zip / AppImage")
args = parser.parse_args()

try:
    import PyInstaller.__main__
except ImportError:
    sys.exit("PyInstaller is not installed in this environment: pip install pyinstaller")

VERSION = version()
pyinstaller_args = []

# bleak picks its backend at run time, so PyInstaller cannot see the imports.
pyinstaller_args.append("--collect-submodules=bleak")
# The window title shows these versions, read from the package metadata.
pyinstaller_args.extend(["--copy-metadata=bleak", "--copy-metadata=zeroconf"])
if SYSTEM == "Windows":
    pyinstaller_args.append("--collect-all=winrt")
elif SYSTEM == "Linux":
    pyinstaller_args.append("--collect-submodules=dbus_fast")

codesign_identity = None
if SYSTEM == "Darwin":
    pyinstaller_args.extend(["--osx-bundle-identifier", BUNDLE_ID])
    if icon("icns"):
        pyinstaller_args.extend(["-i", icon("icns")])
    if args.sign:
        codesign_identity = args.sign
    elif not args.no_sign and sys.stdin.isatty():
        subprocess.run(["security", "find-identity", "-v", "-p", "codesigning"])
        codesign_identity = input(
            'Enter the codesign identity "Developer ID Application: XXXXXX (XXXXXXXXXX)" '
            "(leave empty for no signing): ").strip() or None
elif icon("ico"):
    pyinstaller_args.extend(["-i", icon("ico")])

# Window icon, loaded by gui.py at run time.
if icon("png"):
    pyinstaller_args.extend(["--add-data", f"{icon('png')}:resources"])

print(pyinstaller_args)

PyInstaller.__main__.run([
    os.path.join(PKG_BASE, "main.py"),
    "--name", NAME,
    "--onedir",
    "--noconfirm",
    "--windowed",
    *pyinstaller_args,
])

if SYSTEM == "Darwin":
    # PyInstaller's command line cannot add Info.plist keys. Without the usage
    # descriptions macOS kills the app the moment it touches Bluetooth.
    plist_path = Path(APP) / "Contents/Info.plist"
    with plist_path.open("rb") as source:
        info = plistlib.load(source)
    info.update(USAGE)
    info["CFBundleShortVersionString"] = info["CFBundleVersion"] = VERSION
    with plist_path.open("wb") as target:
        plistlib.dump(info, target)

    if codesign_identity:
        for path in itertools.chain(
            glob.glob(f"{APP}/**/*.so", recursive=True),
            glob.glob(f"{APP}/**/*.dylib", recursive=True),
            glob.glob(f"{APP}/**/Python3", recursive=True),
            glob.glob(f"{APP}/**/Python", recursive=True),
            [APP],
        ):
            print("codesign", path)
            subprocess.run(["codesign",
                "--sign", codesign_identity,
                "--entitlements", "resources/entitlements.plist",
                "--timestamp",
                "--deep",
                str(path),
                "--force",
                "--options", "runtime"
            ])
    else:
        # Editing Info.plist broke PyInstaller's ad-hoc signature; without a
        # valid one an arm64 Mac refuses to start the app.
        subprocess.run(["codesign", "--force", "--deep", "--sign", "-", APP], check=True)

    if not args.no_archive:
        if not shutil.which("create-dmg"):
            print("create-dmg not found, no dmg built (brew install create-dmg)")
        else:
            dmg = f"{NAME}-v{VERSION}-macos-{ARCH}.dmg"
            if os.path.exists(dmg):
                os.unlink(dmg)
            create_dmg_args = []
            if icon("icns"):
                create_dmg_args.extend(["--volicon", icon("icns")])
            if codesign_identity:
                create_dmg_args.extend(["--codesign", codesign_identity])
                create_dmg_args.extend(["--notarize", args.notarize])
            subprocess.run([
                "create-dmg",
                "--volname", NAME,
                "--app-drop-link", "0", "0",
                *create_dmg_args,
                dmg, APP,
            ])
            if codesign_identity:
                subprocess.run(["spctl", "-a", "-t", "open", "--context", "context:primary-signature", "-v", dmg])
            print(dmg)

elif SYSTEM == "Windows":
    if not args.no_archive:
        archive = shutil.make_archive(f"{NAME}-v{VERSION}-windows-{ARCH}", "zip", "dist", NAME)
        print(archive)

elif SYSTEM == "Linux":
    if not args.no_archive:
        from linux_appimage import build_appimage

        print(build_appimage(
            Path(PKG_BASE) / "dist" / NAME, NAME, VERSION,
            Path(PKG_BASE) / "dist", Path(PKG_BASE) / "build/linux-tools",
            icon=icon("png"),
        ))
