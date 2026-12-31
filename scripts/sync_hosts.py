"""Single-source manifest maintainer and multi-host mirror sync for Zeleader; stdlib only."""
import argparse
import hashlib
import json
from pathlib import Path
import os
import stat
import tempfile
import time

EXCLUDED_DIRS = {".git", ".orca", "__pycache__"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo"}
MANIFEST_NAME = "RELEASE.json"


def default_host_targets(home=None):
    base = Path(home).expanduser() if home else Path.home()
    return {
        "codex": base / ".codex" / "skills" / "zeleader",
        "antigravity": base / ".gemini" / "config" / "skills" / "zeleader",
        "claude": base / ".claude" / "skills" / "zeleader",
    }


def _reject_link(path):
    if path.is_symlink() or (path.exists() and getattr(path.lstat(), "st_file_attributes", 0)
                             & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"linked path refused: {path}")


def _entries(root):
    _reject_link(root)
    if not root.exists():
        return
    for entry in root.iterdir():
        if entry.name in {".git", ".orca"}:
            continue
        _reject_link(entry)
        if entry.is_dir():
            yield from _entries(entry)
        elif not entry.is_file():
            raise ValueError(f"unsupported file type: {entry}")
        yield entry


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _is_excluded(rel_parts, filename, include_manifest=False):
    if any(part in EXCLUDED_DIRS for part in rel_parts):
        return True
    if Path(filename).suffix in EXCLUDED_SUFFIXES:
        return True
    if not include_manifest and rel_parts == (MANIFEST_NAME,):
        return True
    return False


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def scan_files(root, include_manifest=False):
    root = Path(root)
    if not root.is_dir():
        return {}
    result = {}
    for entry in _entries(root):
        if not entry.is_file():
            continue
        rel = entry.relative_to(root)
        if _is_excluded(rel.parts, entry.name, include_manifest=include_manifest):
            continue
        result[rel.as_posix()] = sha256_file(entry)
    return dict(sorted(result.items()))


def refresh_manifest(root, version=None, released=None):
    root = Path(root).resolve()
    manifest_path = root / MANIFEST_NAME
    existing = {}
    if manifest_path.is_file():
        loaded = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        if isinstance(loaded, dict):
            existing = loaded
    files = scan_files(root, include_manifest=False)
    manifest = {
        "name": existing.get("name", "zeleader"),
        "display_name": existing.get("display_name", "阶段领航 / Zeleader"),
        "version": version or existing.get("version", "1.6.1"),
        "license": "Apache-2.0",
        "sole_author": existing.get("sole_author", ""),
        "released": released or existing.get("released") or time.strftime("%Y-%m-%d", time.gmtime()),
        "runtime_dependencies": existing.get("runtime_dependencies", ["Python >= 3.10 standard library"]),
        "bundled_git_repository": existing.get("bundled_git_repository", False),
        "bundled_third_party_source": existing.get("bundled_third_party_source", False),
        "files_sha256": files,
        "invocation_mode": existing.get("invocation_mode", "implicit_passive"),
        "distribution": existing.get("distribution", "source_only"),
    }
    _write(manifest_path, (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode())
    return {
        "refreshed": True,
        "manifest": str(manifest_path),
        "version": manifest["version"],
        "released": manifest["released"],
        "file_count": len(files),
    }


def verify_dir(target):
    target = Path(target).resolve()
    manifest_path = target / MANIFEST_NAME
    if not manifest_path.is_file():
        return {"valid": False, "target": str(target), "error": "missing RELEASE.json"}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        return {"valid": False, "target": str(target), "error": f"invalid RELEASE.json: {exc}"}
    expected = manifest.get("files_sha256") if isinstance(manifest, dict) else None
    if not isinstance(expected, dict) or not expected:
        return {"valid": False, "target": str(target), "error": "RELEASE.json missing files_sha256 object"}
    actual = scan_files(target, include_manifest=False)
    missing = sorted(k for k in expected if k not in actual)
    extra = sorted(k for k in actual if k not in expected)
    mismatched = sorted(k for k in expected if k in actual and actual[k] != expected[k])
    valid = not (missing or extra or mismatched)
    return {
        "valid": valid,
        "target": str(target),
        "version": manifest.get("version"),
        "checked": len(actual),
        "missing": missing,
        "mismatched": mismatched,
        "extra": extra,
    }


def sync_target(source, dest, apply=False):
    source = Path(source).resolve()
    dest = Path(dest).expanduser().absolute()
    for part in (dest, *dest.parents):
        _reject_link(part)
    dest = dest.resolve()
    home = Path.home().resolve()
    if (source == dest or dest in source.parents or source in dest.parents or
            dest == home or dest in home.parents or {".git", ".orca"}.intersection(dest.parts)):
        raise ValueError(f"unsafe mirror destination: {dest}")
    if dest.exists() and not dest.is_dir():
        raise ValueError(f"not a directory: {dest}")
    src_files = scan_files(source, include_manifest=True)
    dst_files = scan_files(dest, include_manifest=True)
    folders, caches = [], []
    for entry in _entries(dest):
        rel = entry.relative_to(dest)
        if entry.is_dir():
            folders.append(entry)
        elif "__pycache__" in rel.parts or entry.suffix in EXCLUDED_SUFFIXES:
            caches.append(rel.as_posix())
    to_copy = sorted(k for k, h in src_files.items() if dst_files.get(k) != h)
    to_delete = sorted((dst_files.keys() - src_files.keys()).union(caches))
    unchanged = sorted(src_files.keys() - set(to_copy))
    report = dict(dest=str(dest), dry_run=not apply, copy=to_copy, delete=to_delete,
                  unchanged=unchanged, unchanged_count=len(unchanged))
    if apply:
        payload = {rel: (source / rel).read_bytes() for rel in to_copy}
        if (not verify_dir(source)["valid"] or
                any(hashlib.sha256(data).hexdigest() != src_files[rel] for rel, data in payload.items())):
            raise ValueError("source changed before synchronization")
        for rel in to_delete:
            (dest / rel).unlink()
        for folder in folders:
            if not any(folder.iterdir()):
                folder.rmdir()
        for rel in sorted(payload, key=lambda name: name == MANIFEST_NAME):
            _write(dest / rel, payload[rel])
        report["verify"] = verify_dir(dest)
        if (dest / MANIFEST_NAME).read_bytes() != (source / MANIFEST_NAME).read_bytes():
            raise ValueError("source manifest changed during synchronization")
    return report


def sync_hosts(source, destinations, apply=False):
    source = Path(source).resolve()
    if apply:
        source_check = verify_dir(source)
        if not source_check["valid"]:
            return {
                "synced": False,
                "dry_run": False,
                "error": "source manifest verification failed; run --refresh-manifest first",
                "source_verify": source_check,
                "targets": [],
            }
    targets = [sync_target(source, dest, apply=apply) for dest in destinations]
    all_ok = all(t.get("verify", {}).get("valid", True) for t in targets)
    return {
        "synced": bool(apply and all_ok),
        "dry_run": not apply,
        "source": str(source),
        "targets": targets,
        "valid": all_ok,
    }


def main(argv=None):
    skill_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Maintain RELEASE.json and mirror Zeleader to host skill folders.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--refresh-manifest", action="store_true")
    mode.add_argument("--verify", action="store_true")
    mode.add_argument("--sync", action="store_true")
    parser.add_argument("--source", type=Path, default=skill_root)
    parser.add_argument("--target", type=Path)
    parser.add_argument("--version")
    parser.add_argument("--released")
    writes = parser.add_mutually_exclusive_group()
    writes.add_argument("--apply", action="store_true")
    writes.add_argument("--dry-run", action="store_true")
    parser.add_argument("--hosts", default="codex,antigravity,claude")
    parser.add_argument("--dest", action="append", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.target and not args.verify:
        parser.error("--target requires --verify. Use --dest for custom mirrors")
    if not args.sync and (args.apply or args.dry_run or args.dest):
        parser.error("mirror options require --sync")
    try:
        if args.refresh_manifest:
            result = refresh_manifest(args.source, version=args.version, released=args.released)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.verify:
            result = verify_dir(args.target or skill_root)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["valid"] else 1
        if args.dest:
            destinations = args.dest
        else:
            host_map = default_host_targets()
            names = [h.strip() for h in args.hosts.split(",") if h.strip()]
            if not names:
                raise ValueError("specify at least one host or --dest")
            unknown = [h for h in names if h not in host_map]
            if unknown:
                raise ValueError("unknown hosts: " + ", ".join(unknown))
            destinations = [host_map[h] for h in names]
        result = sync_hosts(args.source, destinations, apply=args.apply)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.apply and not result.get("synced"):
            return 1
        return 0
    except (OSError, ValueError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
