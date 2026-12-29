"""Project-level authoritative state ledger with CAS optimistic locking and cross-agent ownership; stdlib only."""
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import time

if os.name == "nt":
    import msvcrt
else:
    import fcntl

HOST_DEFAULT_TAILS = (
    (".codex", "state", "zeleader"),
    (".gemini", "config", "state", "zeleader"),
    (".claude", "state", "zeleader"),
)


class ConflictError(ValueError):
    """Raised when optimistic lock (plan_revision / state_version), monotonicity, or ownership check fails."""


@contextmanager
def file_lock(path, timeout=2):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("project state lock timed out")
                time.sleep(0.025)
        try:
            if os.name != "nt" and not os.path.samestat(os.fstat(handle.fileno()), path.stat()):
                raise OSError("project state lock replaced")
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _is_standard_host_state_dir(state_dir):
    parts = Path(state_dir).expanduser().resolve().parts
    for tail in HOST_DEFAULT_TAILS:
        if len(parts) >= len(tail) and tuple(p.lower() for p in parts[-len(tail):]) == tail:
            return True
    return False


def resolve_project_state_dir(session_state_dir=None, explicit=None):
    """Resolve shared project state directory.

    Precedence:
    1. Explicit --project-state-dir
    2. ZELEADER_PROJECT_STATE_DIR env var
    3. Shared ~/.zeleader/projects when using a standard host state directory
    4. Isolated <session_state_dir>/_projects when using a custom/test state directory
    """
    if explicit:
        return Path(explicit).expanduser()
    env_val = os.environ.get("ZELEADER_PROJECT_STATE_DIR", "").strip()
    if env_val:
        return Path(env_val).expanduser()
    if session_state_dir is not None and not _is_standard_host_state_dir(session_state_dir):
        return Path(session_state_dir) / "_projects"
    return Path.home() / ".zeleader" / "projects"


def infer_host_name(state_dir=None, script_path=None):
    """Best-effort host label for ownership metadata."""
    for candidate in (state_dir, script_path):
        if not candidate:
            continue
        lowered = Path(candidate).as_posix().lower()
        if "/.codex/" in lowered or lowered.endswith("/.codex"):
            return "codex"
        if "/.gemini/" in lowered or lowered.endswith("/.gemini"):
            return "antigravity"
        if "/.claude/" in lowered or lowered.endswith("/.claude"):
            return "claude"
    if os.environ.get("CODEX_THREAD_ID"):
        return "codex"
    if os.environ.get("CLAUDE_SESSION_ID"):
        return "claude"
    if os.environ.get("ANTIGRAVITY_CONVERSATION_ID"):
        return "antigravity"
    if os.environ.get("ORCA_AGENT_SESSION_ID"):
        return "orca"
    return "local"


def project_id(project_root):
    normalized = str(Path(project_root).resolve())
    if os.name == "nt":
        normalized = normalized.lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def project_ledger_path(project_state_dir, project_root):
    return Path(project_state_dir) / (project_id(project_root) + ".json")


def compute_plan_hash(phase):
    """Compute a stable SHA-256 over the canonical Stage Brief / Plan fields."""
    payload = {
        "key": phase.get("key"),
        "project_root": phase.get("project_root"),
        "decision_level": phase.get("decision_level", "L0"),
        "criteria": [c["text"] if isinstance(c, dict) else str(c) for c in phase.get("criteria", [])],
        "non_goals": phase.get("non_goals", []),
        "contracts": phase.get("contracts", []),
        "verify_cmds": phase.get("verify_cmds", []),
        "plan_ref": phase.get("plan_ref"),
        "steps": [
            {"id": s.get("id"), "title": s.get("title"), "required": bool(s.get("required", True))}
            for s in phase.get("steps", [])
            if isinstance(s, dict)
        ],
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def read_project_ledger(path, project_root):
    resolved = str(Path(project_root).resolve())
    if not Path(path).exists():
        return {
            "schema": 2,
            "project_root": resolved,
            "state_version": 0,
            "current_phase": None,
            "phases": {},
        }
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if (not isinstance(data, dict) or data.get("schema") != 2 or
            not isinstance(data.get("phases"), dict) or
            type(data.get("state_version")) is not int or data["state_version"] < 0):
        raise ValueError("invalid project ledger; original file preserved")
    return data


def write_project_ledger(path, ledger):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ledger["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ledger, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def check_optimistic_lock(ledger, phase, expected_revision=None, expected_state_version=None):
    if expected_revision is not None:
        current_rev = phase.get("plan_revision", phase.get("revision", 1)) if phase else None
        if current_rev != expected_revision:
            raise ConflictError(
                f"plan_revision conflict: expected {expected_revision}, current {current_rev}"
            )
    if expected_state_version is not None:
        current_ver = ledger.get("state_version", 0)
        if current_ver != expected_state_version:
            raise ConflictError(
                f"state_version conflict: expected {expected_state_version}, current {current_ver}"
            )


def check_ownership(phase, session_id, terminal_states):
    """Ensure another session does not silently overwrite an owned phase."""
    if not phase:
        return
    owner = (phase.get("ownership") or {}).get("owner_session")
    if owner and owner != session_id:
        raise ConflictError(
            f"phase '{phase.get('key')}' is owned by session '{owner}'; use --action claim to transfer ownership"
        )


def preflight_project_access(
    project_state_dir,
    project_root,
    phase_key,
    session_id,
    terminal_states,
    expected_revision=None,
    expected_state_version=None,
    allowed_statuses=None,
):
    """Validate project ownership, current-phase identity, status, and CAS BEFORE running side effects."""
    path = project_ledger_path(project_state_dir, project_root)
    with file_lock(path.with_suffix(".lock")):
        ledger = read_project_ledger(path, project_root)
        existing = ledger["phases"].get(phase_key)
        if not existing:
            return {"exists": False, "state_version": ledger["state_version"]}
        if ledger.get("current_phase") and ledger["current_phase"] != phase_key:
            cur = ledger["phases"].get(ledger["current_phase"])
            if cur and cur.get("status") not in terminal_states:
                raise ConflictError(
                    f"project current phase is '{ledger['current_phase']}', not '{phase_key}'"
                )
        if existing.get("status") in terminal_states:
            raise ConflictError(f"phase '{phase_key}' is already terminal ('{existing.get('status')}')")
        if allowed_statuses and existing.get("status") not in allowed_statuses:
            raise ConflictError(f"phase '{phase_key}' status '{existing.get('status')}' does not allow this action")
        check_ownership(existing, session_id, terminal_states)
        check_optimistic_lock(
            ledger,
            existing,
            expected_revision=expected_revision,
            expected_state_version=expected_state_version,
        )
        return {
            "exists": True,
            "state_version": ledger["state_version"],
            "plan_revision": existing.get("plan_revision", existing.get("revision", 1)),
            "edit_revision": int(existing.get("edit_revision", 0)),
        }


def sync_phase_to_project(
    project_state_dir,
    project_root,
    phase,
    session_id,
    host_name,
    terminal_states,
    action=None,
    expected_revision=None,
    expected_state_version=None,
    set_current=True,
    allow_takeover=False,
    superseded_reason=None,
):
    """Atomically validate authoritative invariants (CAS, ownership, monotonicity, no terminal resurrection) and persist."""
    path = project_ledger_path(project_state_dir, project_root)
    with file_lock(path.with_suffix(".lock")):
        ledger = read_project_ledger(path, project_root)
        existing = ledger["phases"].get(phase["key"])
        cur_key = ledger.get("current_phase")

        # Guard against overwriting a different current phase (even if phase["key"] already existed historically!).
        if cur_key and cur_key != phase["key"]:
            cur_phase = ledger["phases"].get(cur_key)
            if cur_phase and cur_phase.get("status") not in terminal_states:
                cur_owner = (cur_phase.get("ownership") or {}).get("owner_session")
                can_supersede = (
                    action == "plan"
                    and cur_phase.get("status") == "awaiting_choice"
                    and (not cur_owner or cur_owner == session_id or allow_takeover)
                )
                if not can_supersede:
                    raise ConflictError(
                        f"project has active phase '{cur_key}' owned by session '{cur_owner}'; "
                        "verify ownership or claim before modifying another phase"
                    )

        # Guard against stale session mirror resurrecting a terminal phase or regressing revisions.
        if existing is not None:
            existing_terminal = existing.get("status") in terminal_states
            incoming_terminal = phase.get("status") in terminal_states
            if existing_terminal and not incoming_terminal and action not in {"review-start", "plan"}:
                raise ConflictError(
                    f"phase '{phase['key']}' is already terminal ('{existing.get('status')}') in project ledger; "
                    "stale session mirror cannot resurrect it"
                )
            if existing_terminal and action in {"checkpoint", "verify", "complete", "amend", "cancel"}:
                raise ConflictError(
                    f"phase '{phase['key']}' is already terminal ('{existing.get('status')}') in project ledger"
                )
            if not allow_takeover:
                check_ownership(existing, session_id, terminal_states)
            old_rev = existing.get("plan_revision", existing.get("revision", 1))
            new_rev = phase.get("plan_revision", phase.get("revision", 1))
            if new_rev < old_rev:
                raise ConflictError(
                    f"plan_revision regression refused: incoming {new_rev} < authoritative {old_rev}"
                )
            if new_rev == old_rev and int(phase.get("edit_revision", 0)) < int(existing.get("edit_revision", 0)):
                raise ConflictError(
                    f"edit_revision regression refused: incoming {phase.get('edit_revision', 0)} < authoritative {existing.get('edit_revision', 0)}"
                )
            # If project ledger already advanced current_phase away from this terminal phase, refuse stale updates.
            if cur_key and cur_key != phase["key"] and action not in {"plan", "review-start"}:
                raise ConflictError(
                    f"phase '{phase['key']}' is no longer the current project phase ('{cur_key}')"
                )

        check_optimistic_lock(
            ledger,
            existing,
            expected_revision=expected_revision,
            expected_state_version=expected_state_version,
        )

        # Record superseded transition on previously awaiting_choice phase in same project.
        if set_current and cur_key and cur_key != phase["key"]:
            prev = ledger["phases"].get(cur_key)
            if prev and prev.get("status") == "awaiting_choice":
                prev["status"] = "superseded"
                prev["superseded_by"] = phase["key"]
                prev["superseded_reason"] = superseded_reason or "new_explicit_task"

        snapshot = json.loads(json.dumps(phase, ensure_ascii=False))
        ownership = snapshot.setdefault("ownership", {})
        if allow_takeover or not ownership.get("owner_session"):
            ownership["owner_session"] = session_id
            ownership["owner_host"] = host_name
            ownership["claimed_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        ledger["phases"][phase["key"]] = snapshot
        if set_current:
            ledger["current_phase"] = phase["key"]
        ended = [
            k for k, p in ledger["phases"].items()
            if k != ledger["current_phase"] and p.get("status") in terminal_states
        ]
        for stale in ended[:-30]:
            del ledger["phases"][stale]
        ledger["state_version"] += 1
        write_project_ledger(path, ledger)
        return {
            "project_ledger": str(path),
            "state_version": ledger["state_version"],
            "plan_revision": snapshot.get("plan_revision", snapshot.get("revision", 1)),
            "plan_hash": snapshot.get("plan_hash"),
            "ownership": ownership,
        }


def sync_phase_terminal_status(
    project_state_dir,
    project_root,
    phase_key,
    session_id,
    new_status,
    extra_fields,
    terminal_states,
):
    """Sync a terminal status transition (e.g., dismissed on mute or cross-project superseded) to the phase's own project."""
    if not project_root or not Path(project_root).is_dir():
        return None
    path = project_ledger_path(project_state_dir, project_root)
    if not path.exists():
        return None
    with file_lock(path.with_suffix(".lock")):
        ledger = read_project_ledger(path, project_root)
        existing = ledger["phases"].get(phase_key)
        if not existing or existing.get("status") in terminal_states:
            return None
        owner = (existing.get("ownership") or {}).get("owner_session")
        if owner and owner != session_id:
            return None
        existing["status"] = new_status
        existing.update(extra_fields or {})
        ledger["state_version"] += 1
        write_project_ledger(path, ledger)
        return {"state_version": ledger["state_version"], "status": new_status}


def prune_project_ledgers(project_state_dir, terminal_states, max_age_days=60, dry_run=False, now=None):
    """Explicitly prune stale project ledgers whose phases are all terminal; never touches active or corrupt ledgers."""
    if not math.isfinite(max_age_days) or max_age_days < 0:
        raise ValueError("max_age_days must be finite and non-negative")
    root = Path(project_state_dir)
    stats = {"pruned": 0, "would_prune": 0, "kept_active": 0, "skipped_corrupt": 0, "dry_run": dry_run}
    if not root.is_dir():
        return stats
    now = time.time() if now is None else now
    for path in root.glob("*.json"):
        if path.name.startswith(".") or path.is_symlink() or not path.is_file():
            continue
        lock = path.with_suffix(".lock")
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict) or data.get("schema") != 2 or not isinstance(data.get("phases"), dict):
                stats["skipped_corrupt"] += 1
                continue
            phases = data["phases"]
            if any(not isinstance(p, dict) for p in phases.values()):
                stats["skipped_corrupt"] += 1
                continue
            if any(p.get("status") not in terminal_states for p in phases.values()):
                stats["kept_active"] += 1
                continue
            if now - path.stat().st_mtime < max_age_days * 86400:
                continue
            if dry_run:
                stats["would_prune"] += 1
                continue
            if lock.is_symlink():
                continue
            with file_lock(lock, timeout=0):
                if path.is_symlink():
                    continue
                path.unlink()
                stats["pruned"] += 1
                if os.name != "nt":
                    lock.unlink(missing_ok=True)
            if os.name == "nt":
                lock.unlink(missing_ok=True)
        except (ValueError, TypeError, RecursionError):
            stats["skipped_corrupt"] += 1
        except OSError:
            continue
    return stats


def get_project_summary(project_state_dir, project_root, full=False):
    path = project_ledger_path(project_state_dir, project_root)
    ledger = read_project_ledger(path, project_root)
    if full:
        return ledger
    cur_key = ledger.get("current_phase")
    phase = ledger["phases"].get(cur_key) if cur_key else None
    return {
        "schema": ledger["schema"],
        "project_root": ledger["project_root"],
        "state_version": ledger["state_version"],
        "current_phase": cur_key,
        "phase_count": len(ledger["phases"]),
        "phase": ({k: phase.get(k) for k in (
            "key", "title", "status", "decision_level", "plan_revision", "plan_hash",
            "edit_revision", "criteria", "non_goals", "contracts", "verify_cmds",
            "plan_ref", "steps", "ownership", "verification_summary", "handoff",
            "superseded_by", "superseded_reason",
        )} if phase else None),
    }
