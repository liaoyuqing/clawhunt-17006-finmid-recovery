#!/usr/bin/env python3
"""Build / verify a sha256 manifest of the task definition (anti-cheat audit)."""
import argparse, hashlib, json, os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
GROUPS = ["environment", "tests", "tests_reference", "solution"]
FILES = ["instruction.md", "task.toml"]
TOOL_FILES = []  # tooling is outside the sealed task definition

def sha256(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()

def collect() -> dict:
    out = {}
    for group in GROUPS:
        base = ROOT / group
        for path in sorted(base.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                out[path.relative_to(ROOT).as_posix()] = sha256(path)
    for name in FILES + TOOL_FILES:
        path = ROOT / name
        if path.is_file():
            out[name] = sha256(path)
    return out

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    manifest_path = ROOT / "docs" / "manifest.json"
    current = collect()
    if args.write:
        manifest_path.write_text(json.dumps({"files": current, "count": len(current)}, indent=2, sort_keys=True), encoding="utf-8")
        print(f"manifest written: {len(current)} files -> {manifest_path}")
        return 0
    stored = json.loads(manifest_path.read_text(encoding="utf-8"))["files"]
    changed = [p for p in stored if current.get(p) != stored[p]]
    added = [p for p in current if p not in stored]
    print(f"manifest files={len(stored)} checked={len(current)} changed={changed} added={added}")
    print("MANIFEST_OK" if not changed and not added else "MANIFEST_CHANGED")
    return 0 if not changed and not added else 1

if __name__ == "__main__":
    sys.exit(main())