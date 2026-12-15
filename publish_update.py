#!/usr/bin/env python3
"""
publish_update.py  -  build Win10ProOptimizer.exe & generate version.json automatically.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_version(script_path: str) -> str:
    with open(script_path, "r", encoding="utf-8-sig") as f:
        m = re.search(r"^APP_VERSION\s*=\s*[\"']([^\"']+)[\"']", f.read(), re.M)
    if not m:
        sys.exit(f"Could not find APP_VERSION in {script_path}")
    return m.group(1)


def build_exe(script_path: str, exe_name: str = "Win10ProOptimizer") -> None:
    print("Building .exe via PyInstaller... Please wait...")
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconsole",
        "--onefile",
        "--uac-admin",
        "--name", exe_name,
        script_path,
    ]
    res = subprocess.run(cmd)
    if res.returncode != 0:
        sys.exit("PyInstaller build failed! Make sure pyinstaller is installed (pip install pyinstaller).")


def main() -> None:
    ap = argparse.ArgumentParser(description="Build .exe and generate version.json for the auto-updater.")
    ap.add_argument("--script", default="win10_pro_optimizer.py", help="Path to the app script")
    ap.add_argument("--exe", default=r"dist\Win10ProOptimizer.exe", help="Path to PyInstaller-built .exe")
    ap.add_argument("--no-build", action="store_true", help="Skip building .exe if already built")
    ap.add_argument("--base-url", default="", help="Optional public folder URL (https://.../)")
    ap.add_argument("--notes", default="New update released", help="Release notes (English)")
    ap.add_argument("--notes-ar", default="تم إصدار تحديث جديد", help="Release notes (Arabic)")
    ap.add_argument("--out", default="version.json", help="Output manifest path")
    args = ap.parse_args()

    if not os.path.isfile(args.script):
        sys.exit(f"Script not found: {args.script}")
    if args.base_url and not args.base_url.lower().startswith("https://"):
        sys.exit("--base-url must start with https://")

    if not args.no_build:
        build_exe(args.script)

    prefix = args.base_url if (not args.base_url or args.base_url.endswith("/")) else args.base_url + "/"
    manifest = {
        "version": read_version(args.script),
        "notes": args.notes,
        "notes_ar": args.notes_ar,
        "py_url": prefix + os.path.basename(args.script),
        "py_sha256": sha256_of(args.script),
    }
    if args.exe:
        if not os.path.isfile(args.exe):
            sys.exit(f"EXE not found: {args.exe}")
        manifest["exe_url"] = prefix + os.path.basename(args.exe)
        manifest["exe_sha256"] = sha256_of(args.exe)

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
        f.write("\n")

    print(f"\nDone! Wrote {args.out}  ->  version {manifest['version']}")
    print("Now upload these 3 files to the same folder on GitHub:")
    print("  1-", os.path.basename(args.script))
    if args.exe:
        print("  2-", os.path.basename(args.exe), "(from dist folder)")
    print("  3-", os.path.basename(args.out))


if __name__ == "__main__":
    main()