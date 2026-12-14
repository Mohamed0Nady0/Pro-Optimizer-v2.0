#!/usr/bin/env python3
"""
publish_update.py  -  generate version.json for the Win10 Pro Optimizer auto-updater.

Typical release workflow
------------------------
1. Edit win10_pro_optimizer.py and raise APP_VERSION (e.g. "2.0.0" -> "2.0.1").
2. Run:   python publish_update.py --notes "Fixed X" --notes-ar "تم إصلاح X"
          (add  --exe dist\\Win10ProOptimizer.exe  if you also ship a PyInstaller build)
3. Upload win10_pro_optimizer.py (and the .exe if any) + version.json to the SAME
   folder on your host (e.g. a GitHub repository). Running copies update themselves.
"""
import argparse
import hashlib
import json
import os
import re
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


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate version.json for the auto-updater.")
    ap.add_argument("--script", default="win10_pro_optimizer.py", help="Path to the app script")
    ap.add_argument("--exe", default="", help="Optional path to a PyInstaller-built .exe")
    ap.add_argument("--base-url", default="",
                    help="Optional public folder URL (https://.../) - omit it to use relative file names, "
                         "which resolve next to version.json automatically")
    ap.add_argument("--notes", default="", help="Release notes (English)")
    ap.add_argument("--notes-ar", default="", help="Release notes (Arabic)")
    ap.add_argument("--out", default="version.json", help="Output manifest path")
    args = ap.parse_args()

    if not os.path.isfile(args.script):
        sys.exit(f"Script not found: {args.script}")
    if args.base_url and not args.base_url.lower().startswith("https://"):
        sys.exit("--base-url must start with https://")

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

    print(f"Wrote {args.out}  ->  version {manifest['version']}")
    print("Now upload these files to the same folder on your host:")
    print("  -", os.path.basename(args.script))
    if args.exe:
        print("  -", os.path.basename(args.exe))
    print("  -", os.path.basename(args.out))


if __name__ == "__main__":
    main()
