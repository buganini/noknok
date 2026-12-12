"""Build a Linux AppImage from the PyInstaller onedir.

PyInstaller copies the build machine's system libraries (glib, xcb, ...) into
the onedir but leaves glibc out, so on its own the result only runs where glibc
is at least as new as on the build machine. Here sharun adds glibc and its
loader as well and starts the application through them, which makes the
AppImage independent of the host's libraries.

The AppImage is that tree in a DwarFS image behind the uruntime launcher. The
three tools are downloaded once, pinned by version and checksum.
"""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
TOOLS = {
    "sharun": {
        "version": "v0.8.1",
        "url": "https://github.com/VHSgunzo/sharun/releases/download/v0.8.1/sharun-x86_64",
        "sha256": "18d970f56eca2c527ffd3993b161b6bc340055129db14b394a77cb67d8bbfff9",
    },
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
# The host's own programs (arp, xdg-open) must not inherit the bundled
# libraries: keep the environment as it was, for them.
unset NOKNOK_HOST_ENV
NOKNOK_HOST_ENV="$(env -0 | base64 -w0)"
export NOKNOK_HOST_ENV
# What the application starts its BLE worker with: the launcher, not the bare
# executable, which would run on the host's loader.
export NOKNOK_LAUNCHER="$root/bin/{name}"
# The host's GIO modules (gvfs, dconf) are built against the host's glib and
# fail to load into the bundled one; point GIO at a directory with none.
export GIO_MODULE_DIR="$root/shared/lib/gio-modules-none"
exec "$root/bin/{name}" "$@"
'''
ENV = '''APPDIR=${{SHARUN_DIR}}
QT_PLUGIN_PATH=${{SHARUN_DIR}}/shared/bin/_internal/PySide6/Qt/plugins
'''
# glibc's own libraries: the bootloader must find the bundled ones in _internal too.
GLIBC = ("libc.so.6", "libdl.so.2", "libpthread.so.0", "libm.so.6",
         "librt.so.1", "libutil.so.1", "libresolv.so.2", "libanl.so.1")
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


def elf_files(directory):
    found = []
    for path in sorted(Path(directory).rglob("*")):
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as source:
                if source.read(4) == b"\x7fELF":
                    found.append(path)
    return found


def external_dependencies(files, internal, environment):
    """System libraries the onedir needs but does not carry: glibc, its loader, and whatever else."""
    dependencies = set()
    for start in range(0, len(files), 100):
        result = subprocess.run(["ldd", *(str(path) for path in files[start:start + 100])],
                                env=environment, capture_output=True, text=True)
        missing = [line.strip() for line in result.stdout.splitlines() if "=> not found" in line]
        if missing:
            raise RuntimeError("Unresolved native dependencies: " + "; ".join(sorted(set(missing))))
        for line in result.stdout.splitlines():
            match = re.match(r"\s*(?:\S+\s+=>\s+)?(/.*?)\s+\(0x[0-9a-f]+\)", line)
            if match:
                # Keep the name the library is looked up by (libGL.so.1, not
                # libGL.so.1.7.0): lib4bin stores the file and links that name to it.
                path = Path(match.group(1))
                if not path.resolve().is_relative_to(internal.resolve()):
                    dependencies.add(path)
    return sorted(dependencies)


def build_appimage(onedir, name, version, output_dir, cache, icon=None):
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("Linux AppImage packaging supports native x86_64 builds only")
    for command in ("bash", "file", "readelf", "patchelf", "ldd", "env", "base64"):   # what sharun's lib4bin needs
        if not shutil.which(command):
            raise RuntimeError(f"Missing build tool: {command} (on Ubuntu: sudo apt install file binutils patchelf)")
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
        internal = appdir / "shared/bin/_internal"
        appdir.mkdir()

        # Everything the onedir links against outside itself goes to shared/lib.
        libraries = elf_files(onedir / "_internal")
        environment = os.environ.copy()
        environment["SHARUN"] = str(tools["sharun"])
        environment["LD_LIBRARY_PATH"] = os.pathsep.join(
            sorted({str(path.parent) for path in libraries})
            + ([environment["LD_LIBRARY_PATH"]] if environment.get("LD_LIBRARY_PATH") else []))
        dependencies = external_dependencies([onedir / name, *libraries], onedir / "_internal", environment)
        print(f"Collecting {len(dependencies)} system libraries", flush=True)
        for start in range(0, len(dependencies), 100):
            subprocess.run([str(tools["sharun"]), "lib4bin", "--libs-only", "--with-hooks", "--dst-dir", str(appdir),
                            *(str(path) for path in dependencies[start:start + 100])], env=environment, check=True)

        if not (appdir / "shared/lib/libc.so.6").is_file():
            raise RuntimeError("sharun did not collect glibc")

        # The bootloader and its _internal directory stay together, untouched.
        # They are added only now: lib4bin, finding shared/bin/_internal, would
        # move its contents into shared/lib and leave a symlink in its place.
        (appdir / "shared/bin").mkdir(parents=True, exist_ok=True)
        (appdir / "bin").mkdir(exist_ok=True)
        shutil.copy2(onedir / name, appdir / "shared/bin" / name)
        shutil.copytree(onedir / "_internal", internal, symlinks=True)
        # sharun, called by the application's name, runs shared/bin/<name> on the bundled loader.
        shutil.copy2(tools["sharun"], appdir / "sharun")
        os.link(appdir / "sharun", appdir / "bin" / name)
        # PyInstaller points LD_LIBRARY_PATH at _internal and re-executes itself,
        # so the bundled loader then searches only there. Everything collected
        # is made visible in _internal: glibc above all, which must never come
        # from the host once the loader is the bundled one.
        for library in sorted((appdir / "shared/lib").iterdir()):
            if ".so" not in library.name or library.name.startswith("ld-linux"):
                continue
            link = internal / library.name
            if library.name in GLIBC:
                link.unlink(missing_ok=True)
            if not link.exists() and not link.is_symlink():
                link.symlink_to(Path("../../lib") / library.name)
        if (internal / "libc.so.6").resolve() != (appdir / "shared/lib/libc.so.6").resolve():
            raise RuntimeError("The bundled glibc is not the one _internal resolves to")

        (appdir / ".env").write_text(ENV.format(name=name))
        (appdir / "AppRun").write_text(APP_RUN.format(name=name))
        (appdir / "AppRun").chmod(0o755)
        (appdir / f"{name}.desktop").write_text(DESKTOP.format(name=name))
        if icon and Path(icon).is_file():
            shutil.copy(icon, appdir / f"{name}.png")
            (appdir / ".DirIcon").symlink_to(f"{name}.png")

        # Smoke test the tree before and after it is packed.
        subprocess.run([str(appdir / "AppRun"), "--version"], check=True)
        # As in kikakuka's build: the runtime's extraction mode 2 instead of its default 3.
        runtime = staging / "uruntime"
        runtime_data = tools["uruntime"].read_bytes()
        if b"URUNTIME_EXTRACT=3" not in runtime_data:
            raise RuntimeError("Unexpected uruntime extraction configuration")
        runtime.write_bytes(runtime_data.replace(b"URUNTIME_EXTRACT=3", b"URUNTIME_EXTRACT=2"))
        runtime.chmod(0o755)
        mkdwarfs = staging / "mkdwarfs"   # the universal binary selects the tool by argv[0]
        shutil.copy2(tools["dwarfs"], mkdwarfs)
        packed = staging / output.name
        subprocess.run([str(mkdwarfs), "--force", "--set-owner", "0", "--set-group", "0",
                        "--no-history", "--no-create-timestamp", "--header", str(runtime),
                        "--input", str(appdir), "-C", "zstd:level=5", "--output", str(packed)], check=True)
        packed.chmod(0o755)
        subprocess.run([str(packed), "--version"], check=True,
                       env={**os.environ, "APPIMAGE_EXTRACT_AND_RUN": "1"})
        # Replace the output only once everything above has succeeded.
        with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as destination:
            destination_path = Path(destination.name)
        try:
            shutil.copy2(packed, destination_path)
            destination_path.replace(output)
        finally:
            destination_path.unlink(missing_ok=True)

    digest = sha256(output)
    output.with_suffix(".AppImage.sha256").write_text(f"{digest}  {output.name}\n")
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True,
                                         stderr=subprocess.DEVNULL).strip()
        dirty = bool(subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"],
                                             cwd=ROOT, stderr=subprocess.DEVNULL))
    except (OSError, subprocess.CalledProcessError):
        commit, dirty = None, None   # not built from a git checkout
    output.with_suffix(".build-info.json").write_text(json.dumps({
        "version": version, "architecture": "x86_64", "commit": commit,
        "tracked_changes": dirty, "python": platform.python_version(),
        "pyinstaller": importlib.metadata.version("PyInstaller"),
        "libc": " ".join(platform.libc_ver()),
        "extraction_fallback": True, "compression": "zstd:level=5",
        "tools": TOOLS, "appimage_sha256": digest,
    }, indent=2) + "\n")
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
