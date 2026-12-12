"""Build a Linux AppImage from the PyInstaller onedir.

The AppImage is the onedir in a DwarFS image behind the uruntime launcher;
both tools are downloaded once, pinned by version and checksum.
"""
import argparse
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
TOOLS = {
    "uruntime": {
        "version": "v0.5.6",
        "url": "https://github.com/VHSgunzo/uruntime/releases/download/v0.5.6/uruntime-appimage-dwarfs-x86_64",
        "sha256": "6416a112fac1e9983b1c0738cd140f17dc1205f515b9bdb36b4607ef98ee2a70",
    },
    "dwarfs": {
        "version": "v0.14.1",
        "url": "https://github.com/mhx/dwarfs/releases/download/v0.14.1/dwarfs-universal-0.14.1-Linux-x86_64",
        "sha256": "f3a117fd6d5b7304944b199af7fdb8086a48c509ea2e9832255d8f9a54c98587",
    },
}
APP_RUN = '''#!/bin/sh
set -eu
root="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
exec "$root/usr/lib/{name}/{name}" "$@"
'''
DESKTOP = '''[Desktop Entry]
Type=Application
Name={name}
Comment=Local network service scanner
Exec={name}
Icon={name}
Terminal=false
Categories=Network;Utility;
StartupWMClass={name}
'''


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def download_tool(name, cache):
    spec = TOOLS[name]
    cache = cache / f"{name}-{spec['version']}-x86_64"
    path = cache / name
    cache.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as temporary:
            temporary_path = Path(temporary.name)
            try:
                with urllib.request.urlopen(spec["url"], timeout=60) as response:
                    shutil.copyfileobj(response, temporary)
                temporary.flush()
                if sha256(temporary_path) != spec["sha256"]:
                    raise ValueError(f"Checksum mismatch downloading {name}")
                temporary_path.replace(path)
            finally:
                temporary_path.unlink(missing_ok=True)
    if sha256(path) != spec["sha256"]:
        raise ValueError(f"Checksum mismatch for cached tool {path}; remove it and retry")
    path.chmod(0o755)
    return path


def build_appimage(onedir, name, version, output_dir, cache, icon=None):
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("Linux AppImage packaging supports native x86_64 builds only")
    onedir = Path(onedir).resolve()
    if not (onedir / name).is_file():
        raise FileNotFoundError(f"Expected the PyInstaller executable {onedir / name}")
    tools = {tool: download_tool(tool, Path(cache).resolve()) for tool in TOOLS}
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"{name}-v{version}-x86_64.AppImage"

    with tempfile.TemporaryDirectory(prefix=f"{name}-appimage-") as directory:
        staging = Path(directory)
        appdir = staging / "AppDir"
        (appdir / "usr/lib").mkdir(parents=True)
        shutil.copytree(onedir, appdir / "usr/lib" / name, symlinks=True)
        (appdir / "AppRun").write_text(APP_RUN.format(name=name))
        (appdir / "AppRun").chmod(0o755)
        (appdir / f"{name}.desktop").write_text(DESKTOP.format(name=name))
        if icon and Path(icon).is_file():
            shutil.copy(icon, appdir / f"{name}.png")
            (appdir / ".DirIcon").symlink_to(f"{name}.png")

        # Smoke test the tree before and after it is packed.
        subprocess.run([str(appdir / "AppRun"), "--version"], check=True)
        mkdwarfs = staging / "mkdwarfs"   # the universal binary selects the tool by argv[0]
        shutil.copy2(tools["dwarfs"], mkdwarfs)
        packed = staging / output.name
        subprocess.run([str(mkdwarfs), "--force", "--set-owner", "0", "--set-group", "0",
                        "--no-history", "--no-create-timestamp", "--header", str(tools["uruntime"]),
                        "--input", str(appdir), "-C", "zstd:level=5", "--output", str(packed)], check=True)
        packed.chmod(0o755)
        subprocess.run([str(packed), "--version"], check=True,
                       env={**os.environ, "APPIMAGE_EXTRACT_AND_RUN": "1"})
        shutil.copy2(packed, output)

    output.with_suffix(".AppImage.sha256").write_text(f"{sha256(output)}  {output.name}\n")
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--onedir", type=Path, default=ROOT / "dist/noknok")
    parser.add_argument("--name", default="noknok")
    parser.add_argument("--version", required=True)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    parser.add_argument("--tool-cache", type=Path, default=ROOT / "build/linux-tools")
    args = parser.parse_args()
    print(build_appimage(args.onedir, args.name, args.version, args.output_dir, args.tool_cache))
