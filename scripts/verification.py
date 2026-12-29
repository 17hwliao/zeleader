"""Targeted verification runner and post-edit snapshot checker; stdlib only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid

IGNORED_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", "node_modules", ".venv", "venv",
    ".mypy_cache", ".pytest_cache", ".ruff_cache",
}
IGNORED_SUFFIXES = {".pyc", ".pyo"}
LAYERS = {"floor", "truth"}
RECEIPT_SOURCES = {"executor_receipt", "host_tool", "artifact"}
RECEIPT_RESULTS = {"passed", "failed", "timed_out", "error", "unverified", "not_applicable"}
MAX_SCOPE_ENTRIES = 32
MAX_SCOPED_FILES = 2000
CHUNK_SIZE = 65536
MAX_OUTPUT_CHARS = 600
MAX_TIMEOUT_SEC = 600.0
TRIVIAL_BYPASS_BINS = {"echo", "printf", "true", ":"}
SHELL_BINS = {"sh", "bash", "zsh", "dash", "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe"}
FORGED_SHELL_PATTERN = re.compile(
    r"(?:\|\|\s*true\b|;\s*true\b|[;&|]\s*exit(?:\s+/b)?\s+0\b|\r?\n\s*exit(?:\s+/b)?\s+0\b|^\s*(?:echo|printf|write-output|true)\b)",
    re.I,
)
ZERO_TESTS_PATTERN = re.compile(r"\bRan\s+0\s+tests?\b", re.I)

# Sensitive content redaction for persisted verification receipts.
_REDACT_PATTERNS = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-(?:proj-)?[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{35})\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"(\bBearer\s+)[A-Za-z0-9_.+/=-]{20,}", re.I), r"\1[REDACTED_TOKEN]"),
    (re.compile(r"([a-z][a-z0-9+.-]*://[^/\s:@\"']+:)(?!\[REDACTED)[^@\s\"']+(@)", re.I), r"\1[REDACTED]\2"),
    (re.compile(r'''(["']?\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|passwd)\b["']?\s*[:=]\s*["']?)([^\s,"';\n]{6,})''', re.I), r"\1[REDACTED]"),
)


def _utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _is_within(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def redact_sensitive_text(text):
    if not isinstance(text, str) or not text:
        return ""
    cleaned = text
    for pattern, repl in _REDACT_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


def _hash_file_streaming(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while True:
            chunk = stream.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def normalize_scope(project_root, scope):
    """Normalize scope paths relative to project_root and reject escaping paths."""
    root = Path(project_root).resolve()
    if not root.is_dir():
        raise ValueError("project_root must be an existing directory")
    if scope is None:
        return []
    if not isinstance(scope, list) or len(scope) > MAX_SCOPE_ENTRIES:
        raise ValueError(f"scope must be a list of at most {MAX_SCOPE_ENTRIES} paths")
    normalized = []
    seen = set()
    for raw in scope:
        if not isinstance(raw, str) or not raw.strip() or len(raw) > 1000:
            raise ValueError("invalid scope path")
        item = Path(raw.strip())
        raw_target = item if item.is_absolute() else root / item
        candidate = raw_target.resolve()
        if not _is_within(candidate, root):
            raise ValueError(f"scope path escapes project_root: {raw}")
        rel = candidate.relative_to(root).as_posix()
        rel = "." if rel == "" else rel
        if rel not in seen:
            seen.add(rel)
            normalized.append(rel)
    return sorted(normalized)


def compute_scope_snapshot(project_root, scope):
    """Compute a deterministic streaming SHA-256 fingerprint over files inside scope."""
    root = Path(project_root).resolve()
    normalized = normalize_scope(root, scope)
    if not normalized:
        return {
            "scope": [],
            "scope_bound": False,
            "scope_valid": False,
            "input_snapshot": None,
            "files_hashed": 0,
            "missing_paths": [],
            "skipped_symlinks": [],
            "unreadable_files": [],
        }
    digest = hashlib.sha256()
    file_entries = {}
    missing = []
    skipped_symlinks = []
    unreadable = []
    count = 0
    for rel in normalized:
        target = root if rel == "." else root / rel
        if target.is_symlink():
            skipped_symlinks.append(rel)
            continue
        if not target.exists():
            missing.append(rel)
            continue
        if target.is_file():
            file_entries[rel] = target
        elif target.is_dir():
            for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
                base = Path(dirpath)
                kept_dirs = []
                for d in sorted(dirnames):
                    if d in IGNORED_DIRS:
                        continue
                    dpath = base / d
                    if dpath.is_symlink():
                        skipped_symlinks.append(dpath.relative_to(root).as_posix())
                        continue
                    kept_dirs.append(d)
                dirnames[:] = kept_dirs
                for fname in sorted(filenames):
                    if Path(fname).suffix in IGNORED_SUFFIXES:
                        continue
                    fpath = base / fname
                    if fpath.is_symlink():
                        skipped_symlinks.append(fpath.relative_to(root).as_posix())
                        continue
                    if not fpath.is_file():
                        continue
                    count += 1
                    if count > MAX_SCOPED_FILES:
                        raise ValueError(f"scope exceeds {MAX_SCOPED_FILES} files; narrow the scope paths")
                    file_entries[fpath.resolve().relative_to(root).as_posix()] = fpath
    for rel in sorted(file_entries):
        fpath = file_entries[rel]
        try:
            st = fpath.stat()
            content_hash = _hash_file_streaming(fpath)
            token = f"F:{rel}:{st.st_size}:{content_hash}\n"
        except OSError:
            unreadable.append(rel)
            token = f"E:{rel}\n"
        digest.update(token.encode("utf-8"))
    for rel in sorted(missing):
        digest.update(f"M:{rel}\n".encode("utf-8"))
    for rel in sorted(skipped_symlinks):
        digest.update(f"S:{rel}\n".encode("utf-8"))
    scope_valid = bool(file_entries) and not missing and not skipped_symlinks and not unreadable
    return {
        "scope": normalized,
        "scope_bound": True,
        "scope_valid": scope_valid,
        "input_snapshot": digest.hexdigest(),
        "files_hashed": len(file_entries),
        "missing_paths": sorted(missing),
        "skipped_symlinks": sorted(skipped_symlinks),
        "unreadable_files": sorted(unreadable),
    }


def derive_verification_id(layer, kind, scope, command=None, source=None, explicit=None):
    """Derive a stable obligation id distinguishing different checks even on the same scope."""
    if explicit is not None:
        if not isinstance(explicit, str) or not explicit.strip() or len(explicit) > 80:
            raise ValueError("invalid verification_id")
        return explicit.strip()
    payload = {
        "layer": layer,
        "kind": kind,
        "scope": sorted(scope or []),
        "command": [redact_sensitive_text(part) for part in command] if command else None,
        "source": source if not command else "executor_receipt",
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "vid-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def validate_command(command):
    """Validate argv list and block obvious shell-bypass or forged pass patterns."""
    if not isinstance(command, list) or not command or len(command) > 64:
        raise ValueError("command must be a non-empty argv list of at most 64 items")
    argv = []
    for part in command:
        if not isinstance(part, str) or not part.strip() or len(part) > 2000:
            raise ValueError("invalid command argument")
        argv.append(part)
    exe = Path(argv[0]).name.lower()
    if exe in TRIVIAL_BYPASS_BINS:
        raise ValueError(f"verification command cannot be a trivial output/no-op command: {exe}")
    if exe in SHELL_BINS:
        payload_parts = [p for p in argv[1:] if not re.fullmatch(r"[-/][A-Za-z]+", p)]
        joined = " ".join(payload_parts).strip()
        if not joined or FORGED_SHELL_PATTERN.search(joined):
            raise ValueError("verification command refuses failure-swallowing or trivial shell patterns")
    return argv


def _summarize_output(stdout, stderr, limit=MAX_OUTPUT_CHARS):
    combined = "\n".join(part.strip() for part in (stdout, stderr) if part and part.strip()).strip()
    combined = redact_sensitive_text(combined)
    if len(combined) <= limit:
        return combined
    return "..." + combined[-(limit - 3):]


def _is_unittest_command(argv):
    lowered = [part.lower() for part in argv]
    return "unittest" in lowered or any(part.endswith("unittest") for part in lowered)


def run_verification_command(
    project_root,
    command,
    layer="floor",
    scope=None,
    plan_revision=1,
    edit_revision=0,
    timeout=60.0,
    receipt_id=None,
    verification_id=None,
):
    """Run an authorized verification command directly (shell=False) and emit a redacted scoped receipt."""
    if layer not in LAYERS:
        raise ValueError("layer must be floor or truth")
    if not isinstance(timeout, (int, float)) or timeout <= 0 or timeout > MAX_TIMEOUT_SEC:
        raise ValueError(f"timeout must be between 0 and {MAX_TIMEOUT_SEC} seconds")
    argv = validate_command(command)
    root = Path(project_root).resolve()
    if not root.is_dir():
        raise ValueError("project_root must be an existing directory")
    if receipt_id is not None and (not isinstance(receipt_id, str) or not receipt_id.strip() or len(receipt_id) > 80):
        raise ValueError("invalid receipt_id")
    snap_before = compute_scope_snapshot(root, scope)
    rid = receipt_id.strip() if receipt_id else f"vrf-{uuid.uuid4().hex[:12]}"
    vid = derive_verification_id(layer, "command", snap_before["scope"], command=argv, explicit=verification_id)
    started_at = _utc_now()
    t0 = time.monotonic()
    exit_code = None
    output_summary = ""
    result = "error"
    try:
        proc = subprocess.run(
            argv,
            cwd=str(root),
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=float(timeout),
        )
        exit_code = proc.returncode
        output_summary = _summarize_output(proc.stdout, proc.stderr)
        result = "passed" if proc.returncode == 0 else "failed"
        if result == "passed" and _is_unittest_command(argv) and ZERO_TESTS_PATTERN.search(proc.stdout + "\n" + proc.stderr):
            result = "failed"
            output_summary = _summarize_output(output_summary, "[zero tests discovered]")
    except subprocess.TimeoutExpired as exc:
        result = "timed_out"
        out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        output_summary = _summarize_output(out, err or f"timed out after {timeout}s")
    except OSError as exc:
        result = "error"
        output_summary = redact_sensitive_text(str(exc))[:MAX_OUTPUT_CHARS]
    duration_ms = int((time.monotonic() - t0) * 1000)
    finished_at = _utc_now()
    snap_after = compute_scope_snapshot(root, scope)
    mutated_during_run = (
        snap_before["scope_bound"]
        and snap_before["input_snapshot"] != snap_after["input_snapshot"]
    )
    redacted_cmd = [redact_sensitive_text(part) for part in argv]
    return {
        "receipt_id": rid,
        "verification_id": vid,
        "source": "executor_receipt",
        "kind": "command",
        "layer": layer,
        "command": redacted_cmd,
        "exit_code": exit_code,
        "result": result,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "plan_revision": plan_revision,
        "edit_revision": edit_revision,
        "scope": snap_after["scope"],
        "scope_bound": snap_after["scope_bound"],
        "scope_valid": snap_after["scope_valid"],
        "input_snapshot": snap_after["input_snapshot"],
        "files_hashed": snap_after["files_hashed"],
        "missing_paths": snap_after["missing_paths"],
        "skipped_symlinks": snap_after["skipped_symlinks"],
        "unreadable_files": snap_after["unreadable_files"],
        "mutated_during_run": mutated_during_run,
        "output_summary": output_summary,
    }


def build_external_receipt(
    project_root,
    source,
    kind,
    layer,
    result,
    evidence,
    scope=None,
    plan_revision=1,
    edit_revision=0,
    receipt_id=None,
    verification_id=None,
):
    """Build a structured non-executor receipt (host_tool or artifact); never impersonates executor_receipt."""
    if source not in {"host_tool", "artifact"}:
        raise ValueError("external receipt source must be host_tool or artifact")
    if kind not in {"command", "render", "manual", "artifact"}:
        raise ValueError("external receipt kind must be command, render, manual, or artifact")
    if layer not in LAYERS:
        raise ValueError("layer must be floor or truth")
    if result not in {"passed", "failed", "unverified", "not_applicable"}:
        raise ValueError("invalid external receipt result")
    if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > MAX_OUTPUT_CHARS:
        raise ValueError("missing or invalid receipt evidence")
    if receipt_id is not None and (not isinstance(receipt_id, str) or not receipt_id.strip() or len(receipt_id) > 80):
        raise ValueError("invalid receipt_id")
    snap = compute_scope_snapshot(project_root, scope)
    now = _utc_now()
    rid = receipt_id.strip() if receipt_id else f"ext-{uuid.uuid4().hex[:12]}"
    vid = derive_verification_id(layer, kind, snap["scope"], source=source, explicit=verification_id)
    return {
        "receipt_id": rid,
        "verification_id": vid,
        "source": source,
        "kind": kind,
        "layer": layer,
        "command": None,
        "exit_code": 0 if result == "passed" else None,
        "result": result,
        "started_at": now,
        "finished_at": now,
        "duration_ms": 0,
        "plan_revision": plan_revision,
        "edit_revision": edit_revision,
        "scope": snap["scope"],
        "scope_bound": snap["scope_bound"],
        "scope_valid": snap["scope_valid"],
        "input_snapshot": snap["input_snapshot"],
        "files_hashed": snap["files_hashed"],
        "missing_paths": snap["missing_paths"],
        "skipped_symlinks": snap["skipped_symlinks"],
        "unreadable_files": snap["unreadable_files"],
        "mutated_during_run": False,
        "output_summary": redact_sensitive_text(evidence.strip()),
    }


def evaluate_receipt_freshness(receipt, project_root, current_plan_revision, current_edit_revision=None):
    """Check whether a recorded receipt is still valid after edits or plan revisions."""
    if not isinstance(receipt, dict):
        return {"fresh": False, "status": "invalid", "reason": "malformed_receipt"}
    # Always check plan_revision first (including for not_applicable receipts).
    if receipt.get("plan_revision") != current_plan_revision:
        return {"fresh": False, "status": "stale", "reason": "plan_revision_changed"}
    result = receipt.get("result")
    if result == "not_applicable":
        return {"fresh": True, "status": "not_applicable", "reason": "not_applicable"}
    if result != "passed":
        return {"fresh": False, "status": "failed", "reason": f"receipt_result_{result}"}
    if receipt.get("mutated_during_run") is True:
        return {"fresh": False, "status": "stale", "reason": "scope_mutated_during_verification"}
    if receipt.get("scope_bound"):
        if receipt.get("scope_valid") is False or receipt.get("files_hashed", 0) <= 0:
            return {"fresh": False, "status": "unverified", "reason": "incomplete_or_empty_scope"}
        if not receipt.get("scope") or not receipt.get("input_snapshot"):
            return {"fresh": False, "status": "unverified", "reason": "incomplete_or_empty_scope"}
        try:
            current = compute_scope_snapshot(project_root, receipt["scope"])
        except (OSError, ValueError):
            return {"fresh": False, "status": "stale", "reason": "scope_unreadable"}
        if not current["scope_valid"]:
            return {"fresh": False, "status": "unverified", "reason": "incomplete_or_empty_scope"}
        if current["input_snapshot"] == receipt["input_snapshot"]:
            return {"fresh": True, "status": "fresh", "reason": "scope_unchanged"}
        return {"fresh": False, "status": "stale", "reason": "scope_files_changed"}
    if current_edit_revision is not None and receipt.get("edit_revision") != current_edit_revision:
        return {"fresh": False, "status": "stale", "reason": "unscoped_edit_occurred"}
    return {"fresh": True, "status": "fresh_unscoped", "reason": "no_recorded_edit_since_receipt"}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run an authorized verification command and emit a scoped receipt.")
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--layer", choices=sorted(LAYERS), default="floor")
    parser.add_argument("--scope", action="append", default=None)
    parser.add_argument("--plan-revision", type=int, default=1)
    parser.add_argument("--edit-revision", type=int, default=0)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--receipt-id", default=None)
    parser.add_argument("--verification-id", default=None)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    try:
        receipt = run_verification_command(
            project_root=args.project_root,
            command=cmd,
            layer=args.layer,
            scope=args.scope,
            plan_revision=args.plan_revision,
            edit_revision=args.edit_revision,
            timeout=args.timeout,
            receipt_id=args.receipt_id,
            verification_id=args.verification_id,
        )
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return 0 if receipt["result"] == "passed" else 1
    except (OSError, ValueError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
