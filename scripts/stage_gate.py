"""Dual-layer stage ledger (session + authoritative project CAS) and Codex hook adapter; stdlib only."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import project_state as pstate  # noqa: E402
import verification as verify_mod  # noqa: E402

if os.name == "nt":
    import msvcrt
else:
    import fcntl

TERMINAL = {"continued", "closed", "reviewed", "handed_off", "dismissed", "cancelled", "superseded"}
EVENTS = {"SessionStart", "UserPromptSubmit", "PostCompact", "Stop"}
ACTIONS = {
    "hook", "status", "project-status", "project-prune", "plan", "amend", "cancel",
    "checkpoint", "verify", "claim", "complete", "choose",
    "review-start", "review-result", "handoff-progress", "mute", "resume", "prune",
}
DECISION_LEVELS = {"L-1", "L0", "L1", "L2"}
STEP_STATUSES = {"pending", "running", "completed", "failed", "blocked", "skipped", "stale"}
SKIP_REASONS = {"not_applicable", "user_cancelled", "equivalent_evidence", "superseded_by_plan"}
CHECK_STATUSES = {"met", "not_met", "unverified", "not_applicable"}
CHECK_KINDS = {"command", "render", "manual", "static", "artifact", "unspecified"}
SESSION_ENV_VARS = (
    "ZELEADER_SESSION_ID",
    "CODEX_THREAD_ID",
    "ORCA_AGENT_SESSION_ID",
    "CLAUDE_SESSION_ID",
    "ANTIGRAVITY_CONVERSATION_ID",
)
PRUNE_STAMP = ".prune_stamp"


@contextmanager
def locked(path, timeout=2):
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
                    raise TimeoutError("state lock timed out")
                time.sleep(0.025)
        try:
            if os.name != "nt" and not os.path.samestat(os.fstat(handle.fileno()), path.stat()):
                raise OSError("state lock replaced")
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def text_arg(value, name, limit=240):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("missing or invalid " + name)
    return value.strip()


def optional_text_list(value, name, max_items=10, item_limit=240):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > max_items:
        raise ValueError(f"{name} must be a list of at most {max_items} items")
    cleaned = [text_arg(item, name, item_limit) for item in value]
    if len(set(cleaned)) != len(cleaned):
        raise ValueError(f"duplicate entries in {name}")
    return cleaned


def normalize_steps(raw_steps):
    if raw_steps is None:
        return []
    if not isinstance(raw_steps, list) or len(raw_steps) > 20:
        raise ValueError("steps must be a list of at most 20 items")
    steps = []
    seen = set()
    for idx, item in enumerate(raw_steps):
        if isinstance(item, str):
            sid = f"s{idx + 1}"
            title = text_arg(item, "step", 180)
            required = True
        elif isinstance(item, dict):
            sid = text_arg(item.get("id") or f"s{idx + 1}", "step.id", 40)
            title = text_arg(item.get("title"), "step.title", 180)
            required = item.get("required", True)
            if type(required) is not bool:
                raise ValueError("step.required must be a boolean")
        else:
            raise ValueError("each step must be a string or object")
        if sid in seen:
            raise ValueError("duplicate step id: " + sid)
        seen.add(sid)
        steps.append({
            "id": sid,
            "title": title,
            "status": "pending",
            "required": required,
            "note": "",
            "skip_reason": None,
            "attempts": 0,
            "last_error": None,
        })
    return steps


def _step_signature(steps):
    return [(s.get("id"), s.get("title"), bool(s.get("required", True))) for s in (steps or [])]


def _receipt_vid(rec):
    if rec.get("verification_id"):
        return rec["verification_id"]
    return verify_mod.derive_verification_id(
        rec.get("layer", "floor"),
        rec.get("kind", "command"),
        rec.get("scope") or [],
        command=rec.get("command"),
        source=rec.get("source"),
    )


def _trim_receipts(phase, limit=40):
    receipts = phase.get("receipts", [])
    if len(receipts) <= limit:
        return
    plan_rev = phase.get("plan_revision", phase.get("revision", 1))
    protected = {c.get("receipt_id") for c in (phase.get("checks") or []) if isinstance(c, dict) and c.get("receipt_id")}
    # Always protect the latest receipt per verification_id on the current plan_revision.
    latest_by_vid = {}
    for rec in receipts:
        if isinstance(rec, dict) and rec.get("plan_revision") == plan_rev and rec.get("receipt_id"):
            latest_by_vid[_receipt_vid(rec)] = rec["receipt_id"]
    protected.update(latest_by_vid.values())
    kept = []
    drop_needed = len(receipts) - limit
    for rec in receipts:
        rid = rec.get("receipt_id") if isinstance(rec, dict) else None
        if drop_needed > 0 and rid not in protected:
            drop_needed -= 1
            continue
        kept.append(rec)
    phase["receipts"] = kept


def state_path(root, session):
    return Path(root) / (hashlib.sha256(session.encode()).hexdigest() + ".json")


def read_state(path, session):
    state = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {
        "schema": 1, "session_id": session, "auto_count": 0,
        "coverage": "no_host_events_observed", "muted": False,
    }
    if (not isinstance(state, dict) or state.get("schema") != 1 or state.get("session_id") != session or
            type(state.get("auto_count")) is not int or state["auto_count"] < 0 or
            type(state.get("muted", False)) is not bool):
        raise ValueError("invalid legacy state; original file preserved")
    state.setdefault("phase_gate", {"version": 1, "current": None, "phases": {},
                                  "restore_pending": False, "notice_count": 0})
    gate = state["phase_gate"]
    if (not isinstance(gate, dict) or gate.get("version") != 1 or
            not isinstance(gate.get("phases"), dict) or
            type(gate.get("notice_count")) is not int):
        raise ValueError("invalid stage state; original file preserved")
    return state


def current(state, key=None):
    gate = state["phase_gate"]
    key = key or gate["current"]
    if not key or key not in gate["phases"] or key != gate["current"]:
        raise ValueError("phase is not the current registered phase")
    return gate["phases"][key]


def summary(state):
    gate = state["phase_gate"]
    phase = gate["phases"].get(gate["current"])
    return {
        "session_id": state["session_id"],
        "turn_id": state.get("active_turn_id"),
        "auto_compactions": state["auto_count"],
        "coverage": state.get("coverage"),
        "muted": state.get("muted", False),
        "notice_count": gate["notice_count"],
        "phase": ({k: phase.get(k) for k in (
            "key", "title", "project_root", "decision_level",
            "criteria", "non_goals", "contracts", "verify_cmds", "plan_ref",
            "steps", "checks", "status", "offer_id", "has_next", "next_action",
            "choice", "review", "handoff", "revision", "plan_revision",
            "plan_hash", "edit_revision", "review_mode", "review_request",
            "verification_summary", "ownership", "superseded_by",
        )} if phase else None),
    }


def require_human(data):
    if data.get("human_confirmed") is not True:
        raise ValueError("explicit human choice required")
    return text_arg(data.get("approval_note"), "approval_note")


def criteria_arg(criteria):
    if not isinstance(criteria, list) or not 1 <= len(criteria) <= 5:
        raise ValueError("use 1 to 5 acceptance criteria")
    criteria = [text_arg(c, "criterion", 180) for c in criteria]
    if len(set(criteria)) != len(criteria):
        raise ValueError("duplicate acceptance criteria")
    return criteria


def archive_review(phase):
    previous = phase.pop("review", None)
    if previous:
        history = phase.setdefault("review_history", [])
        history.append(previous)
        if len(history) > 20:
            del history[:-20]


def _check_session_expected_revision(phase, data):
    expected_rev = data.get("expected_revision")
    if expected_rev is not None:
        if type(expected_rev) is not int or expected_rev < 1:
            raise ValueError("expected_revision must be a positive integer")
        actual_rev = phase.get("plan_revision", phase.get("revision", 1))
        if actual_rev != expected_rev:
            raise pstate.ConflictError(
                f"plan_revision conflict: expected {expected_rev}, current {actual_rev}"
            )


def _apply_step_update(step, update):
    new_status = update.get("status")
    if new_status not in STEP_STATUSES:
        raise ValueError("invalid step status: " + str(new_status))
    note = str(update.get("note", "")).strip()[:240]
    stop_recommended = False
    stop_reason = None
    if new_status == "skipped":
        reason = update.get("skip_reason")
        if reason not in SKIP_REASONS:
            raise ValueError("skipped step requires skip_reason in " + ", ".join(sorted(SKIP_REASONS)))
        if not note:
            raise ValueError("skipped step requires an explanatory note")
        step["skip_reason"] = reason
        step["status"] = "skipped"
        step["note"] = note
        return stop_recommended, stop_reason
    step["skip_reason"] = None
    if new_status == "failed":
        error_sig = text_arg(update.get("error_signature") or note or "unknown_failure", "error_signature", 200)
        changed_input = bool(update.get("changed_input", False))
        prev_err = step.get("last_error")
        step["attempts"] = int(step.get("attempts", 0)) + 1
        if prev_err == error_sig and not changed_input:
            step["status"] = "blocked"
            stop_recommended = True
            stop_reason = "repeated_failure_without_new_evidence"
        else:
            step["status"] = "failed"
        step["last_error"] = error_sig
        step["note"] = note or error_sig
        return stop_recommended, stop_reason
    step["status"] = new_status
    if note:
        step["note"] = note
    if new_status == "completed":
        step["last_error"] = None
    return stop_recommended, stop_reason


def _kinds_compatible(check_kind, receipt_kind):
    if check_kind in {"unspecified", None}:
        return True
    if check_kind == "command":
        return receipt_kind == "command"
    if check_kind == "render":
        return receipt_kind in {"render", "artifact"}
    if check_kind == "manual":
        return receipt_kind in {"manual", "artifact"}
    if check_kind == "artifact":
        return receipt_kind in {"artifact", "render"}
    if check_kind == "static":
        return True
    return False


def _summarize_verification(clean_checks, receipt_states):
    by_kind = {}
    layer_statuses = {"floor": set(), "truth": set()}
    for chk in clean_checks:
        kind = chk.get("kind", "unspecified")
        by_kind[kind] = by_kind.get(kind, 0) + 1
        layer = chk.get("layer")
        if layer in layer_statuses:
            # Static self-descriptions cannot mark a layer as verified pass on their own unless receipt-backed.
            if kind == "static" and not chk.get("receipt_id") and chk["status"] == "met":
                layer_statuses[layer].add("static_only")
            else:
                layer_statuses[layer].add(chk["status"])
    for rstate in receipt_states.values():
        layer = rstate.get("layer")
        if layer in layer_statuses:
            layer_statuses[layer].add(rstate["status"])

    def collapse(statuses):
        if not statuses:
            return "unverified"
        if statuses == {"not_applicable"}:
            return "not_applicable"
        if "not_met" in statuses or "failed" in statuses:
            return "fail"
        has_strong_pass = bool(statuses & {"met", "fresh"})
        if "stale" in statuses or "unverified" in statuses or "static_only" in statuses:
            return "partial" if has_strong_pass else "unverified"
        if statuses <= {"fresh_unscoped", "not_applicable"}:
            return "partial"
        return "pass"

    fresh = sum(1 for r in receipt_states.values() if r["status"] in {"fresh", "not_applicable"})
    unscoped = sum(1 for r in receipt_states.values() if r["status"] == "fresh_unscoped")
    stale = sum(1 for r in receipt_states.values() if r["status"] in {"stale", "failed", "invalid", "unverified"})
    return {
        "floor": collapse(layer_statuses["floor"]),
        "truth": collapse(layer_statuses["truth"]),
        "by_kind": by_kind,
        "fresh_receipts": fresh,
        "unscoped_receipts": unscoped,
        "stale_receipts": stale,
    }


def mutate(state, action, data, turn):
    gate = state["phase_gate"]
    if action in {"mute", "resume"}:
        note = require_human(data)
        state["muted"] = action == "mute"
        gate["reminder_preference"] = {"turn": turn, "action": action, "note": note}
        phase = gate["phases"].get(gate["current"])
        dismissed_meta = None
        if action == "mute" and phase and phase["status"] == "awaiting_choice":
            dismissal = {"turn": turn, "note": note}
            phase.update(status="dismissed", dismissal=dismissal)
            dismissed_meta = {
                "project_root": phase.get("project_root"),
                "phase_key": phase.get("key"),
                "extra": {"dismissal": dismissal},
            }
        res = {"muted": state["muted"]}
        if dismissed_meta:
            res["_sync_dismissed"] = dismissed_meta
        return res

    if action == "plan":
        key = text_arg(data.get("phase_key"), "phase_key", 80)
        title = text_arg(data.get("title"), "title", 80)
        project = Path(text_arg(data.get("project_root"), "project_root", 1000))
        if data.get("confirmed") is not True:
            raise ValueError("minimum acceptance scope must be established with the user")
        if not project.is_absolute() or not project.is_dir():
            raise ValueError("project_root must be an existing absolute directory")
        decision_level = data.get("decision_level", "L0")
        if decision_level not in DECISION_LEVELS:
            raise ValueError("decision_level must be one of L-1, L0, L1, L2")
        criteria = criteria_arg(data.get("criteria"))
        non_goals = optional_text_list(data.get("non_goals"), "non_goals", max_items=10, item_limit=240)
        contracts = optional_text_list(data.get("contracts"), "contracts", max_items=10, item_limit=240)
        verify_cmds = optional_text_list(data.get("verify_cmds"), "verify_cmds", max_items=10, item_limit=300)
        plan_ref = text_arg(data["plan_ref"], "plan_ref", 400) if data.get("plan_ref") else None
        steps = normalize_steps(data.get("steps"))
        files = data.get("related_files", [])
        if not isinstance(files, list) or len(files) > 12:
            raise ValueError("related_files must contain at most 12 paths")
        files = [text_arg(f, "related_file", 1000) for f in files]
        resolved_project = str(project.resolve())
        candidate = {
            "key": key,
            "project_root": resolved_project,
            "decision_level": decision_level,
            "criteria": [{"id": "c" + str(i + 1), "text": c} for i, c in enumerate(criteria)],
            "non_goals": non_goals,
            "contracts": contracts,
            "verify_cmds": verify_cmds,
            "plan_ref": plan_ref,
            "steps": steps,
        }
        candidate_hash = pstate.compute_plan_hash(candidate)
        if key in gate["phases"]:
            old = gate["phases"][key]
            old_hash = old.get("plan_hash") or pstate.compute_plan_hash(old)
            if old["project_root"] != resolved_project or old_hash != candidate_hash:
                raise ValueError("same phase cannot silently replace scope or project")
            return {"registered": False, "already_exists": True, "phase": old}
        superseded_key = None
        cross_project_superseded = None
        old = gate["phases"].get(gate["current"])
        if old and old["status"] not in TERMINAL:
            if old["status"] == "awaiting_choice":
                reason = str(data.get("supersede_reason") or "new_explicit_task")[:120]
                old.update(
                    status="superseded",
                    superseded_by=key,
                    superseded_reason=reason,
                    superseded_turn=turn,
                )
                superseded_key = old["key"]
                if old.get("project_root") and old["project_root"] != resolved_project:
                    cross_project_superseded = {
                        "project_root": old["project_root"],
                        "phase_key": old["key"],
                        "extra": {
                            "superseded_by": key,
                            "superseded_reason": reason,
                            "superseded_turn": turn,
                        },
                    }
            else:
                raise ValueError("current phase has not been closed or handed off")
        phase = {
            "key": key,
            "title": title,
            "project_root": resolved_project,
            "decision_level": decision_level,
            "task": str(data.get("task", ""))[:240],
            "baseline": data.get("baseline"),
            "related_files": files,
            "criteria": candidate["criteria"],
            "non_goals": non_goals,
            "contracts": contracts,
            "verify_cmds": verify_cmds,
            "plan_ref": plan_ref,
            "steps": steps,
            "checkpoints": [],
            "receipts": [],
            "status": "active",
            "revision": 1,
            "plan_revision": 1,
            "edit_revision": 0,
            "plan_hash": candidate_hash,
        }
        gate["phases"][key] = phase
        gate["current"] = key
        ended = [k for k, p in gate["phases"].items() if k != key and p["status"] in TERMINAL]
        for stale in ended[:-20]:
            del gate["phases"][stale]
        res = {"registered": True, "phase": phase}
        if superseded_key:
            res["superseded_phase"] = superseded_key
        if cross_project_superseded:
            res["_sync_cross_superseded"] = cross_project_superseded
        return res

    phase = current(state, data.get("phase_key"))

    if action == "checkpoint":
        if phase["status"] != "active":
            raise ValueError("checkpoint is only allowed during an active phase")
        _check_session_expected_revision(phase, data)
        steps_by_id = {s["id"]: s for s in phase.get("steps", [])}
        stop_recommended = False
        stop_reason = None
        completed_batch = data.get("completed_steps", [])
        if not isinstance(completed_batch, list):
            raise ValueError("completed_steps must be a list of step ids")
        for sid in completed_batch:
            if sid not in steps_by_id:
                raise ValueError("unknown step id in completed_steps: " + str(sid))
            steps_by_id[sid]["status"] = "completed"
            steps_by_id[sid]["skip_reason"] = None
            steps_by_id[sid]["last_error"] = None
        step_updates = data.get("step_updates", [])
        if not isinstance(step_updates, list):
            raise ValueError("step_updates must be a list")
        for upd in step_updates:
            if not isinstance(upd, dict) or upd.get("id") not in steps_by_id:
                raise ValueError("each step_update must reference a known step id")
            s_rec, s_why = _apply_step_update(steps_by_id[upd["id"]], upd)
            if s_rec:
                stop_recommended = True
                stop_reason = s_why
        current_step = data.get("current_step")
        if current_step is not None:
            if current_step not in steps_by_id:
                raise ValueError("unknown current_step: " + str(current_step))
            if steps_by_id[current_step]["status"] == "pending":
                steps_by_id[current_step]["status"] = "running"
        next_step = data.get("next_step")
        if next_step is not None and next_step not in steps_by_id:
            raise ValueError("unknown next_step: " + str(next_step))
        remaining_risks = optional_text_list(data.get("remaining_risks"), "remaining_risks", max_items=10, item_limit=200)
        summary_text = str(data.get("summary", "")).strip()[:400]
        if not (completed_batch or step_updates or current_step or summary_text or data.get("edited")):
            raise ValueError("checkpoint requires progress, step_updates, summary, or edited flag")
        if data.get("edited") is True:
            phase["edit_revision"] = int(phase.get("edit_revision", 0)) + 1
        entry = {
            "turn": turn,
            "plan_revision": phase.get("plan_revision", phase.get("revision", 1)),
            "edit_revision": int(phase.get("edit_revision", 0)),
            "completed_steps": completed_batch,
            "current_step": current_step,
            "next_step": next_step,
            "remaining_risks": remaining_risks,
            "summary": summary_text,
            "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        checkpoints = phase.setdefault("checkpoints", [])
        checkpoints.append(entry)
        if len(checkpoints) > 30:
            del checkpoints[:-30]
        result = {
            "recorded": True,
            "status": phase["status"],
            "plan_revision": entry["plan_revision"],
            "edit_revision": entry["edit_revision"],
            "checkpoint_count": len(checkpoints),
        }
        if stop_recommended:
            result["stop_recommended"] = True
            result["why"] = stop_reason
        return result

    if action == "review-start":
        note = require_human(data)
        request_id = text_arg(data.get("request_id"), "request_id", 80)
        followup = data.get("followup", False)
        if type(followup) is not bool:
            raise ValueError("followup must be a boolean")
        mode = data.get("mode", phase.get("review_mode", "stage") if followup else "stage")
        if mode not in {"stage", "full"}:
            raise ValueError("mode must be stage or full")
        previous_request = phase.get("review_request")
        if previous_request and previous_request["id"] == request_id:
            if previous_request["mode"] != mode or previous_request["followup"] != followup:
                raise ValueError("same review request cannot change scope or purpose")
            return {"authorized": False, "already_recorded": True, "status": phase["status"]}
        allowed = {"active", "awaiting_choice", "continued", "closed", "reviewed", "dismissed",
                   "review_authorized", "review_then_handoff", "handoff_authorized"}
        if phase["status"] not in allowed:
            raise ValueError("cannot start Review here; verify ownership or cancellation first")
        return_status = phase["status"]
        if return_status == "review_authorized":
            return_status = (previous_request or {}).get("return_status", "reviewed")
        elif return_status == "review_then_handoff":
            return_status = "handoff_authorized"
        elif return_status == "awaiting_choice":
            return_status = "reviewed"
        archive_review(phase)
        phase.update(status="review_authorized", review_mode=mode,
                     review_request={"id": request_id, "mode": mode, "followup": followup,
                                     "turn": turn, "note": note, "return_status": return_status})
        return {"authorized": True, "mode": mode, "followup": followup, "status": phase["status"]}

    if action in {"amend", "cancel"}:
        note = require_human(data)
        _check_session_expected_revision(phase, data)
        if action == "cancel" and phase["status"] == "cancelled":
            return {"cancelled": False, "already_recorded": True}
        allowed = {"active", "awaiting_choice"}
        if action == "cancel":
            allowed |= {"review_authorized", "review_then_handoff", "handoff_authorized", "handoff_in_progress"}
        if phase["status"] not in allowed or (phase.get("handoff") or {}).get("rank", -1) >= 3:
            raise ValueError("phase cannot change in this state; verify ownership after dispatch")
        if action == "cancel":
            phase.update(status="cancelled", cancellation={"turn": turn, "note": note})
            return {"cancelled": True, "status": phase["status"]}
        old_criteria = [c["text"] for c in phase["criteria"]]
        criteria = criteria_arg(data["criteria"]) if "criteria" in data else old_criteria
        non_goals = optional_text_list(data["non_goals"], "non_goals") if "non_goals" in data else phase.get("non_goals", [])
        contracts = optional_text_list(data["contracts"], "contracts") if "contracts" in data else phase.get("contracts", [])
        verify_cmds = optional_text_list(data["verify_cmds"], "verify_cmds", item_limit=300) if "verify_cmds" in data else phase.get("verify_cmds", [])
        plan_ref = (text_arg(data["plan_ref"], "plan_ref", 400) if data["plan_ref"] else None) if "plan_ref" in data else phase.get("plan_ref")
        old_steps = phase.get("steps", [])
        if "steps" in data:
            candidate_steps = normalize_steps(data["steps"])
            steps_changed = _step_signature(candidate_steps) != _step_signature(old_steps)
            steps = candidate_steps if steps_changed else old_steps
        else:
            steps_changed = False
            steps = old_steps
        unchanged = (
            criteria == old_criteria
            and non_goals == phase.get("non_goals", [])
            and contracts == phase.get("contracts", [])
            and verify_cmds == phase.get("verify_cmds", [])
            and plan_ref == phase.get("plan_ref")
            and not steps_changed
        )
        if unchanged:
            return {"amended": False, "already_exists": True, "revision": phase.get("revision", 1)}
        previous = {k: v for k, v in phase.items() if k not in {"revisions"}}
        revision = phase.get("revision", 1) + 1
        already_offered = phase.get("offer_issued", bool(phase.get("offer_id")))
        history = phase.setdefault("revisions", [])
        history.append({"turn": turn, "note": note, "previous": previous})
        if len(history) > 20:
            del history[:-20]
        for field in ("checks", "summary", "has_next", "next_action", "benefit", "allow_handoff",
                      "offer_id", "choices", "notice", "offer_turn", "delivered", "retry_used", "delivery_unknown",
                      "review", "review_mode", "review_request", "verification_summary"):
            phase.pop(field, None)
        phase.update(
            status="active",
            revision=revision,
            plan_revision=revision,
            offer_issued=already_offered,
            criteria=[{"id": f"r{revision}-c{i + 1}", "text": c} for i, c in enumerate(criteria)],
            non_goals=non_goals,
            contracts=contracts,
            verify_cmds=verify_cmds,
            plan_ref=plan_ref,
            steps=steps,
        )
        phase["plan_hash"] = pstate.compute_plan_hash(phase)
        return {"amended": True, "revision": revision, "plan_revision": revision, "plan_hash": phase["plan_hash"], "phase": phase}

    if action == "complete":
        if phase["status"] != "active":
            return {"eligible": False, "why": "already_evaluated", "status": phase["status"]}
        _check_session_expected_revision(phase, data)
        incomplete_steps = [
            s["id"] for s in phase.get("steps", [])
            if s.get("required", True) and s.get("status") not in {"completed", "skipped"}
        ]
        if incomplete_steps:
            return {"eligible": False, "why": "incomplete_steps", "incomplete_steps": incomplete_steps}
        checks = data.get("checks")
        expected = {c["id"] for c in phase["criteria"]}
        if (not isinstance(checks, list) or len(checks) != len(expected) or
                any(not isinstance(c, dict) for c in checks) or
                {c.get("id") for c in checks} != expected):
            raise ValueError("provide exactly one check for each acceptance criterion")
        plan_rev = phase.get("plan_revision", phase.get("revision", 1))
        edit_rev = int(phase.get("edit_revision", 0))
        require_receipts = bool(data.get("require_receipts", False))

        # Index phase receipts and track latest receipt per verification_id on current plan_revision.
        all_receipts = [r for r in phase.get("receipts", []) if isinstance(r, dict) and r.get("receipt_id")]
        receipts_by_id = {}
        receipt_index = {}
        latest_by_vid = {}
        for idx, rec in enumerate(all_receipts):
            rid = rec["receipt_id"]
            receipts_by_id[rid] = rec
            receipt_index[rid] = idx
            if rec.get("plan_revision") == plan_rev:
                latest_by_vid[_receipt_vid(rec)] = (idx, rec)

        clean = []
        receipt_states = {}
        stale_checks = []
        missing_receipts = []
        for check in checks:
            if check.get("status") not in CHECK_STATUSES:
                raise ValueError("invalid criterion status")
            kind = check.get("kind", "unspecified")
            if kind not in CHECK_KINDS:
                raise ValueError("invalid check kind: " + str(kind))
            layer = check.get("layer")
            if layer is not None and layer not in verify_mod.LAYERS:
                raise ValueError("invalid check layer: " + str(layer))
            evidence = text_arg(check.get("evidence"), "evidence", 400)
            entry = {"id": check["id"], "status": check["status"], "kind": kind, "evidence": evidence}
            if layer is not None:
                entry["layer"] = layer
            rid = check.get("receipt_id")
            if rid is not None:
                entry["receipt_id"] = text_arg(rid, "receipt_id", 80)
                rec = receipts_by_id.get(entry["receipt_id"])
                if not rec:
                    entry["status"] = "unverified"
                    entry["receipt_freshness"] = "missing"
                    stale_checks.append({"id": check["id"], "receipt_id": entry["receipt_id"], "reason": "receipt_not_found"})
                else:
                    eval_res = verify_mod.evaluate_receipt_freshness(rec, phase["project_root"], plan_rev, edit_rev)
                    entry["receipt_freshness"] = eval_res["status"]
                    receipt_states[entry["receipt_id"]] = {"status": eval_res["status"], "layer": rec.get("layer")}
                    mismatch_reason = None
                    if layer is not None and rec.get("layer") and layer != rec.get("layer"):
                        mismatch_reason = "layer_mismatch"
                    elif not _kinds_compatible(kind, rec.get("kind")):
                        mismatch_reason = "kind_mismatch"
                    elif eval_res["status"] == "not_applicable" and entry["status"] == "met":
                        mismatch_reason = "not_applicable_cannot_satisfy_met"
                    elif not eval_res["fresh"] and entry["status"] in {"met", "not_applicable"}:
                        mismatch_reason = eval_res["reason"]
                    elif require_receipts and eval_res["status"] == "fresh_unscoped" and kind == "command":
                        mismatch_reason = "unscoped_receipt_in_strict_mode"
                    else:
                        # Reject citing an older passing receipt when the same verification_id later failed.
                        vid = _receipt_vid(rec)
                        latest_pair = latest_by_vid.get(vid)
                        if latest_pair and latest_pair[0] > receipt_index[entry["receipt_id"]]:
                            latest_rec = latest_pair[1]
                            if latest_rec.get("result") != "passed":
                                mismatch_reason = "superseded_by_newer_failure"
                    if mismatch_reason:
                        entry["status"] = "unverified"
                        stale_checks.append({"id": check["id"], "receipt_id": entry["receipt_id"], "reason": mismatch_reason})
            elif require_receipts and entry["status"] == "met" and kind in {"command", "render"}:
                entry["status"] = "unverified"
                missing_receipts.append(check["id"])
            clean.append(entry)

        # Always include failing latest receipts per verification_id on current plan_revision so failures cannot be hidden.
        # Un-cited fresh passing receipts may also enrich layer summary; un-cited stale older ad-hoc runs must not poison a freshly verified layer.
        failed_obligations = []
        for vid, (_, rec) in latest_by_vid.items():
            rid = rec["receipt_id"]
            eval_res = verify_mod.evaluate_receipt_freshness(rec, phase["project_root"], plan_rev, edit_rev)
            if rec.get("result") in {"failed", "timed_out", "error"}:
                receipt_states[rid] = {"status": eval_res["status"], "layer": rec.get("layer")}
                failed_obligations.append({
                    "verification_id": vid,
                    "receipt_id": rid,
                    "layer": rec.get("layer"),
                    "result": rec.get("result"),
                })
            elif rid not in receipt_states and eval_res["fresh"]:
                receipt_states[rid] = {"status": eval_res["status"], "layer": rec.get("layer")}

        v_summary = _summarize_verification(clean, receipt_states)
        phase["checks"] = clean
        phase["verification_summary"] = v_summary
        if stale_checks:
            return {"eligible": False, "why": "stale_or_invalid_receipts", "stale_checks": stale_checks,
                    "verification_summary": v_summary}
        if missing_receipts:
            return {"eligible": False, "why": "missing_trusted_receipts", "missing_receipts": missing_receipts,
                    "verification_summary": v_summary}
        if failed_obligations:
            return {"eligible": False, "why": "verification_failed", "failed_verifications": failed_obligations,
                    "verification_summary": v_summary}
        unmet = [c["id"] for c in clean if c["status"] not in {"met", "not_applicable"}]
        if unmet or data.get("safe") is not True:
            return {"eligible": False, "why": "incomplete_or_not_safe", "unmet": unmet,
                    "verification_summary": v_summary}
        if type(data.get("has_next")) is not bool:
            raise ValueError("has_next must be a verified boolean")
        description = text_arg(data.get("summary"), "summary", 400)
        has_next = data["has_next"]
        next_action = text_arg(data.get("next_action"), "next_action") if has_next else ""
        benefit = str(data.get("benefit", "")).strip()[:240]
        allow_handoff = has_next and bool(benefit)
        phase.update(summary=description, has_next=has_next, next_action=next_action,
                     benefit=benefit, allow_handoff=allow_handoff)
        if state.get("muted"):
            phase["status"] = "continued" if has_next else "closed"
            return {"eligible": False, "why": "muted", "completed": True, "verification_summary": v_summary}
        if phase.get("offer_issued"):
            phase["status"] = "continued" if has_next else "closed"
            return {"eligible": False, "why": "already_offered", "completed": True, "verification_summary": v_summary}
        offer_choice = data.get("offer_choice")
        if offer_choice is not None and type(offer_choice) is not bool:
            raise ValueError("offer_choice must be a boolean")
        should_offer = offer_choice if offer_choice is not None else has_next
        if not should_offer:
            phase["status"] = "continued" if has_next else "closed"
            return {"eligible": False, "why": "direct_settle", "completed": True,
                    "status": phase["status"], "verification_summary": v_summary}
        choices = ["continue", "review"] if has_next else ["close", "review"]
        if allow_handoff:
            choices += ["handoff", "both"]
        options = ("继续／仅 Review／保存交接并在同项目正确目录新建、打开、核对后继续／先 Review 后交接"
                   if allow_handoff else "继续／仅 Review" if has_next else "结束／仅 Review")
        review_note = "已有 Review 记录，覆盖范围以记录为准。" if phase.get("review") else "本次尚未执行 AI Review。"
        notice = (f"阶段检查：{phase['title']}的最低标准已满足（{len(clean)}/{len(clean)}）。"
                  f"{description} {review_note}请选择：{options}。")
        offer = hashlib.sha256((state["session_id"] + ":" + phase["key"]).encode()).hexdigest()[:24]
        phase.update(status="awaiting_choice", offer_id=offer, choices=choices, offer_issued=True,
                     notice=notice, offer_turn=turn, delivered=False)
        return {"eligible": True, "offer_id": offer, "notice": notice,
                "auto_compactions": state["auto_count"], "verification_summary": v_summary}

    if action == "choose":
        note = require_human(data)
        if data.get("offer_id") != phase.get("offer_id"):
            raise ValueError("choice must identify the current offer")
        choice = data.get("choice")
        if phase["status"] != "awaiting_choice":
            if phase.get("choice") == choice:
                if choice in {"review", "both"} and data.get("review_mode", "stage") != phase.get("review_mode", "stage"):
                    raise ValueError("new Review scope requires an explicit review-start request")
                return {"authorized": False, "already_recorded": True, "status": phase["status"]}
            raise ValueError("offer already answered")
        if choice not in phase["choices"]:
            raise ValueError("choice not available for this completed stage")
        if choice in {"review", "both"}:
            mode = data.get("review_mode", "stage")
            if mode not in {"stage", "full"}:
                raise ValueError("review_mode must be stage or full")
            archive_review(phase)
            phase.pop("review_request", None)
            phase["review_mode"] = mode
        phase.update(choice=choice, approval={"turn": turn, "note": note})
        phase["status"] = {"continue": "continued", "close": "closed",
                           "review": "review_authorized", "handoff": "handoff_authorized",
                           "both": "review_then_handoff"}[choice]
        return {"authorized": True, "review": choice in {"review", "both"},
                "handoff": choice in {"handoff", "both"}, "status": phase["status"]}

    if action == "review-result":
        if phase["status"] not in {"review_authorized", "review_then_handoff"}:
            raise ValueError("Review has not been authorized or is already recorded")
        if data.get("verified") is not True:
            raise ValueError("record an actual completed review, not an intention")
        mode = phase.get("review_mode", "stage")
        if data.get("mode", mode) != mode:
            raise ValueError("review result must match the authorized scope")
        request = phase.get("review_request")
        if request and data.get("request_id") != request["id"]:
            raise ValueError("review result must match the current request_id")
        if not request and data.get("request_id") is not None:
            raise ValueError("stale direct Review result cannot replace a stage-choice Review")
        phase["review"] = {"summary": text_arg(data.get("summary"), "review summary", 600),
                           "turn": turn, "mode": mode}
        if request:
            phase["review"].update(request_id=request["id"], followup=request["followup"])
            phase["status"] = request["return_status"]
        else:
            phase["status"] = "handoff_authorized" if phase["choice"] == "both" else "reviewed"
        return {"recorded": True, "status": phase["status"]}

    if action == "handoff-progress":
        if phase["status"] not in {"handoff_authorized", "handoff_in_progress"}:
            raise ValueError("handoff not authorized, Review still pending, or already finished")
        handoff_id = text_arg(data.get("handoff_id"), "handoff_id", 80)
        status = data.get("status")
        steps = ["saved", "created", "verified", "dispatched", "started"]
        if status not in steps + ["blocked"]:
            raise ValueError("invalid handoff status")
        record = phase.get("handoff")
        if record and record["id"] != handoff_id:
            raise ValueError("reuse the existing handoff identity")
        old_rank = record.get("rank", -1) if record else -1
        rank = steps.index(status) if status != "blocked" else old_rank
        if rank < old_rank or rank > old_rank + 1:
            raise ValueError("handoff steps must be recorded in order")
        target = data.get("target_thread_id") or (record.get("target") if record else None)
        if rank >= 1:
            target = text_arg(target, "actual target_thread_id", 160)
        if record and record.get("target") and record["target"] != target:
            raise ValueError("do not create or switch to another target chat")
        evidence = text_arg(data.get("evidence"), "handoff evidence", 400)
        phase["handoff"] = {"id": handoff_id, "status": status, "rank": rank,
                            "target": target, "evidence": evidence}
        phase["status"] = "handed_off" if status == "started" else "handoff_in_progress"
        return {"recorded": True, "status": phase["status"], "handoff": phase["handoff"]}

    raise ValueError("unsupported action; old count-based prepare/evaluate are retired")


def _normalize_notice_text(text):
    text = re.sub(r"^\s*(?:#{1,6}\s+|[-*•+]\s+|\d+[.)]\s+)", "", text)
    text = text.replace("／", "/").replace("：", ":")
    return re.sub(r"[\s*`_]", "", text)


def final_contains_notice(message, notice):
    if not isinstance(message, str) or not isinstance(notice, str) or not notice.strip():
        return False
    lines, fence = [], ""
    for line in message.splitlines():
        stripped = line.lstrip()
        if fence:
            if stripped.startswith(fence) and not stripped.rstrip().strip(fence[0]):
                fence = ""
        elif stripped.startswith(">"):
            lines.append("")
        elif match := re.match(r"(?:[-*+]\s+|\d+[.)]\s+)?(\x60{3,}|~{3,})", stripped):
            fence = match.group(1)
            lines.append("")
        else:
            lines.append(line)
    expected = _normalize_notice_text(notice)
    paragraphs = re.split(r"\n\s*\n", "\n".join(lines))
    if any(_normalize_notice_text(p) == expected for p in paragraphs if p.strip()):
        return True
    return any(_normalize_notice_text(line) == expected for line in lines if line.strip())


def _classify(path, now, idle_days, max_age_days, automatic):
    state = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(state, dict) or state.get("schema", 1) != 1:
        return "skipped_corrupt"
    gate = state.get("phase_gate", {})
    count = state.get("auto_count", 0)
    if (not isinstance(gate, dict) or gate.get("version", 1) != 1 or
            not isinstance(gate.get("phases", {}), dict) or
            not any(k in state for k in ("phase_gate", "session_id", "auto_count")) or
            type(count) is not int or count < 0 or type(state.get("muted", False)) is not bool):
        return "skipped_corrupt"
    phases = gate.get("phases", {})
    if any(not isinstance(item, dict) for item in phases.values()):
        return "skipped_corrupt"
    if any(item.get("status") not in TERMINAL for item in phases.values()):
        return "kept_active"
    if gate.get("current") and gate["current"] not in phases:
        return "skipped_corrupt"
    if automatic and state.get("schema") == 1 and state.get("auto_prunable") is not True:
        return None
    days = idle_days if not phases and count == 0 and not state.get("muted") else max_age_days
    return "expired" if now - path.stat().st_mtime >= days * 86400 else None


def prune_states(root, max_age_days=30, idle_days=7, dry_run=False, limit=None, now=None, *, automatic=False):
    if any(not math.isfinite(d) or d < 0 for d in (max_age_days, idle_days)):
        raise ValueError("retention days must be finite and non-negative")
    if limit is not None and limit < 0:
        raise ValueError("limit must be non-negative")
    stats = dict(pruned=0, would_prune=0, kept_active=0, skipped_corrupt=0, dry_run=dry_run)
    now = time.time() if now is None else now
    for path in Path(root).glob("*.json"):
        if limit is not None and stats["pruned"] + stats["would_prune"] >= limit:
            break
        if path.name.startswith(".") or path.is_symlink() or not path.is_file():
            continue
        lock = path.with_suffix(".lock")
        try:
            if automatic and now - path.stat().st_mtime < min(idle_days, max_age_days) * 86400:
                continue
            decision = _classify(path, now, idle_days, max_age_days, automatic)
            if decision != "expired":
                if decision:
                    stats[decision] += 1
                continue
            if dry_run:
                stats["would_prune"] += 1
                continue
            if lock.is_symlink():
                continue
            with locked(lock, timeout=0):
                if path.is_symlink() or _classify(path, now, idle_days, max_age_days, automatic) != "expired":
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


def maybe_auto_prune(root, now=None):
    try:
        root = Path(root)
        stamp = root / PRUNE_STAMP
        now = time.time() if now is None else now
        if stamp.is_symlink() or (stamp.exists() and now - stamp.stat().st_mtime < 86400):
            return
        with locked(root / ".prune_lock", timeout=0):
            if stamp.exists() and now - stamp.stat().st_mtime < 86400:
                return
            stamp.touch()
            os.utime(stamp, (now, now))
        prune_states(root, max_age_days=30, idle_days=7, limit=50, now=now, automatic=True)
    except Exception:
        pass


def hook(state, event):
    gate = state["phase_gate"]
    name, turn = event["hook_event_name"], event.get("turn_id")
    state["coverage"] = "observed_since_hook_enabled"
    if name == "PostCompact":
        state["auto_count"] += 1
        gate["restore_pending"] = bool(gate["current"])
        return {}
    if turn and name != "Stop":
        state["active_turn_id"] = turn
    phase = gate["phases"].get(gate["current"])
    if name == "Stop":
        if (state.get("muted") or not phase or phase["status"] != "awaiting_choice" or phase.get("delivered") or
                not turn or turn != phase.get("offer_turn")):
            return {}
        if final_contains_notice(event.get("last_assistant_message"), phase["notice"]):
            phase["delivered"] = True
            phase["delivery_unknown"] = False
            gate["notice_count"] += 1
            return {}
        phase["delivery_unknown"] = True
        return {}
    restore = gate.get("restore_pending") or (name == "SessionStart" and event.get("source") in {"resume", "compact"})
    gate["restore_pending"] = False
    if not restore or not phase or phase["status"] in TERMINAL or state.get("muted"):
        return {}
    rev = phase.get("plan_revision", phase.get("revision", 1))
    context = (f"zeleader：阶段={phase['key']}(r{rev})，状态={phase['status']}，真实自动压缩={state['auto_count']}次。"
               "必要时仅读阶段状态；按既定标准与步骤推进，次数不触发提示。同阶段不重复询问，Review/交接须用户明确选择。")
    return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": context}}


def _handle_claim(state, data, session, host_name, proj_dir, turn):
    project_root = Path(text_arg(data.get("project_root"), "project_root", 1000))
    if not project_root.is_absolute() or not project_root.is_dir():
        raise ValueError("project_root must be an existing absolute directory")
    resolved_root = str(project_root.resolve())
    ledger_path = pstate.project_ledger_path(proj_dir, resolved_root)
    with pstate.file_lock(ledger_path.with_suffix(".lock")):
        ledger = pstate.read_project_ledger(ledger_path, resolved_root)
        key = data.get("phase_key") or ledger.get("current_phase")
        if not key or key not in ledger["phases"]:
            raise ValueError("target phase not found in project ledger")
        target_phase = ledger["phases"][key]
        if target_phase.get("status") in {"cancelled", "superseded"}:
            raise ValueError(f"cannot claim terminal phase with status '{target_phase.get('status')}'")
        pstate.check_optimistic_lock(
            ledger,
            target_phase,
            expected_revision=data.get("expected_revision"),
            expected_state_version=data.get("expected_state_version"),
        )
        handoff_id = data.get("handoff_id")
        handoff = target_phase.get("handoff") or {}
        via_handoff = False
        if handoff_id:
            if handoff.get("id") != handoff_id:
                raise ValueError("handoff_id does not match the recorded handoff")
            if handoff.get("rank", -1) < 3:
                raise ValueError("handoff must reach dispatched before claiming via handoff_id")
            designated_target = handoff.get("target")
            if designated_target and designated_target != session:
                raise ValueError(
                    f"handoff '{handoff_id}' is designated for target '{designated_target}', not session '{session}'"
                )
            consumed_by = handoff.get("consumed_by")
            if consumed_by:
                if consumed_by == session:
                    imported = json.loads(json.dumps(target_phase, ensure_ascii=False))
                    state["phase_gate"]["phases"][key] = imported
                    state["phase_gate"]["current"] = key
                    return {
                        "claimed": False,
                        "already_claimed": True,
                        "phase_key": key,
                        "status": imported["status"],
                        "plan_revision": imported.get("plan_revision", imported.get("revision", 1)),
                        "state_version": ledger["state_version"],
                        "ownership": imported.get("ownership"),
                        "turn": turn,
                    }
                raise ValueError(f"handoff_id '{handoff_id}' was already consumed by session '{consumed_by}'")
            via_handoff = True
            note = str(data.get("approval_note") or f"handoff takeover {handoff_id}").strip()[:240]
        else:
            note = require_human(data)

        prev_owner = (target_phase.get("ownership") or {}).get("owner_session")
        target_phase["ownership"] = {
            "owner_session": session,
            "owner_host": host_name,
            "claimed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "previous_owner": prev_owner,
            "claim_note": note,
            "via_handoff": via_handoff,
        }
        if via_handoff:
            target_phase["status"] = "active"
            target_phase["handoff"]["status"] = "started"
            target_phase["handoff"]["rank"] = 4
            target_phase["handoff"]["taken_over_by"] = session
            target_phase["handoff"]["consumed_by"] = session
        elif target_phase.get("status") in {"handoff_authorized", "handoff_in_progress"} and data.get("resume_active", True) is True:
            target_phase["status"] = "active"
        ledger["current_phase"] = key
        ledger["state_version"] += 1
        pstate.write_project_ledger(ledger_path, ledger)
        imported = json.loads(json.dumps(target_phase, ensure_ascii=False))
        state_version = ledger["state_version"]
    gate = state["phase_gate"]
    gate["phases"][key] = imported
    gate["current"] = key
    return {
        "claimed": True,
        "phase_key": key,
        "status": imported["status"],
        "plan_revision": imported.get("plan_revision", imported.get("revision", 1)),
        "state_version": state_version,
        "ownership": imported["ownership"],
        "turn": turn,
    }


def _handle_verify_two_phase(event, root, path, session, host_name, proj_dir, opts):
    """Two-phase lock-free verification: preflight under short locks -> run command unlocked -> re-verify & commit."""
    allowed_verify_states = {"active", "review_authorized", "review_then_handoff"}
    # Phase 1: Preflight check under short locks (reject ownership/CAS/duplicate receipt BEFORE side effects).
    with locked(path.with_suffix(".lock")):
        state = read_state(path, session)
        turn = event.get("turn_id") or state.get("active_turn_id")
        if event.get("turn_id") and state.get("active_turn_id") and turn != state["active_turn_id"]:
            raise ValueError("mutation must use the current host turn")
        phase = current(state, opts.get("phase_key"))
        if phase["status"] not in allowed_verify_states:
            raise ValueError("verify is only allowed during active or authorized Review states")
        _check_session_expected_revision(phase, opts)
        explicit_rid = opts.get("receipt_id")
        if explicit_rid is not None:
            clean_rid = text_arg(explicit_rid, "receipt_id", 80)
            existing_rids = {r.get("receipt_id") for r in phase.get("receipts", []) if isinstance(r, dict)}
            if clean_rid in existing_rids:
                raise ValueError(f"duplicate receipt_id: {clean_rid}")
        project_root = phase["project_root"]
        phase_key = phase["key"]
        plan_rev = phase.get("plan_revision", phase.get("revision", 1))
        edit_rev = int(phase.get("edit_revision", 0))
        pstate.preflight_project_access(
            proj_dir,
            project_root,
            phase_key,
            session_id=session,
            terminal_states=TERMINAL,
            expected_revision=opts.get("expected_revision"),
            expected_state_version=opts.get("expected_state_version"),
            allowed_statuses=allowed_verify_states,
        )

    # Phase 2: Execute command / build receipt WITHOUT holding session or project locks.
    layer = opts.get("layer", "floor")
    scope = opts.get("scope")
    command = opts.get("command")
    if command is not None:
        receipt = verify_mod.run_verification_command(
            project_root=project_root,
            command=command,
            layer=layer,
            scope=scope,
            plan_revision=plan_rev,
            edit_revision=edit_rev,
            timeout=opts.get("timeout", 60.0),
            receipt_id=opts.get("receipt_id"),
            verification_id=opts.get("verification_id"),
        )
    else:
        source = opts.get("source")
        if source == "executor_receipt":
            raise ValueError("executor_receipt cannot be self-declared without running a command")
        receipt = verify_mod.build_external_receipt(
            project_root=project_root,
            source=source,
            kind=opts.get("kind", "artifact"),
            layer=layer,
            result=opts.get("result", "unverified"),
            evidence=opts.get("evidence"),
            scope=scope,
            plan_revision=plan_rev,
            edit_revision=edit_rev,
            receipt_id=opts.get("receipt_id"),
            verification_id=opts.get("verification_id"),
        )

    # Phase 3: Re-acquire locks, re-validate revision/ownership/uniqueness, commit project ledger then session ledger.
    with locked(path.with_suffix(".lock")):
        new_session = not path.exists()
        state = read_state(path, session)
        before = json.dumps(state, sort_keys=True, ensure_ascii=False)
        phase = current(state, phase_key)
        if phase["status"] not in allowed_verify_states:
            raise pstate.ConflictError("phase state changed during verification")
        cur_rev = phase.get("plan_revision", phase.get("revision", 1))
        if cur_rev != plan_rev:
            raise pstate.ConflictError(f"plan_revision changed during verification: started {plan_rev}, now {cur_rev}")
        existing_rids = {r.get("receipt_id") for r in phase.get("receipts", []) if isinstance(r, dict)}
        if receipt["receipt_id"] in existing_rids:
            raise ValueError(f"duplicate receipt_id: {receipt['receipt_id']}")
        receipts = phase.setdefault("receipts", [])
        receipts.append(receipt)
        _trim_receipts(phase, limit=40)
        proj_meta = pstate.sync_phase_to_project(
            proj_dir,
            phase["project_root"],
            phase,
            session_id=session,
            host_name=host_name,
            terminal_states=TERMINAL,
            action="verify",
            expected_revision=opts.get("expected_revision") or plan_rev,
            expected_state_version=opts.get("expected_state_version"),
            set_current=True,
            allow_takeover=False,
        )
        phase["ownership"] = proj_meta["ownership"]
        if json.dumps(state, sort_keys=True, ensure_ascii=False) != before:
            if new_session:
                state["auto_prunable"] = True
            state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
            os.replace(temp, path)
    return {"recorded": True, "receipt": receipt, "state_version": proj_meta["state_version"]}


def process(event, root, action="hook", data=None, full=False, project_state_dir=None):
    if action not in ACTIONS:
        raise ValueError("unsupported action; old count-based prepare/evaluate are retired")
    if action == "prune":
        opts = data or {}
        return prune_states(
            root,
            max_age_days=opts.get("max_age_days", 30),
            idle_days=opts.get("idle_days", 7),
            dry_run=bool(opts.get("dry_run", False)),
        )
    proj_dir = pstate.resolve_project_state_dir(root, explicit=project_state_dir)
    if action == "project-prune":
        opts = data or {}
        return pstate.prune_project_ledgers(
            proj_dir,
            TERMINAL,
            max_age_days=opts.get("max_age_days", 60),
            dry_run=bool(opts.get("dry_run", False)),
        )
    if action == "project-status":
        opts = data or {}
        project_root = Path(text_arg(opts.get("project_root"), "project_root", 1000))
        if not project_root.is_absolute() or not project_root.is_dir():
            raise ValueError("project_root must be an existing absolute directory")
        return pstate.get_project_summary(proj_dir, project_root, full=full)
    session = text_arg(event.get("session_id"), "session_id", 256)
    name = event.get("hook_event_name")
    if action == "hook":
        if name not in EVENTS or event.get("agent_id") or event.get("agent_transcript_path"):
            return {}
        if name == "PostCompact" and event.get("trigger") != "auto":
            return {}
    path = state_path(root, session)
    if action == "status":
        state = read_state(path, session)
        return state if full else summary(state)
    if action == "hook" and not path.exists():
        if name == "Stop":
            return {}
        if name == "SessionStart" and event.get("source") in {"startup", "clear"} and not event.get("turn_id"):
            return {}
    host_name = pstate.infer_host_name(state_dir=root, script_path=__file__)
    opts = data or {}
    if action == "verify":
        return _handle_verify_two_phase(event, root, path, session, host_name, proj_dir, opts)

    wrote = False
    with locked(path.with_suffix(".lock")):
        new_session = not path.exists()
        state = read_state(path, session)
        before = json.dumps(state, sort_keys=True, ensure_ascii=False)
        if action == "hook":
            result = hook(state, event)
        elif action == "claim":
            turn = event.get("turn_id") or state.get("active_turn_id")
            if event.get("turn_id") and state.get("active_turn_id") and turn != state["active_turn_id"]:
                raise ValueError("mutation must use the current host turn")
            result = _handle_claim(state, opts, session, host_name, proj_dir, turn)
        else:
            turn = event.get("turn_id") or state.get("active_turn_id")
            if event.get("turn_id") and state.get("active_turn_id") and turn != state["active_turn_id"]:
                raise ValueError("mutation must use the current host turn")
            result = mutate(state, action, opts, turn)
            # Sync mute dismissal or cross-project superseded status back to original project ledger.
            dismissed_meta = result.pop("_sync_dismissed", None) if isinstance(result, dict) else None
            if dismissed_meta:
                pstate.sync_phase_terminal_status(
                    proj_dir,
                    dismissed_meta["project_root"],
                    dismissed_meta["phase_key"],
                    session_id=session,
                    new_status="dismissed",
                    extra_fields=dismissed_meta["extra"],
                    terminal_states=TERMINAL,
                )
            cross_sup = result.pop("_sync_cross_superseded", None) if isinstance(result, dict) else None
            if cross_sup:
                pstate.sync_phase_terminal_status(
                    proj_dir,
                    cross_sup["project_root"],
                    cross_sup["phase_key"],
                    session_id=session,
                    new_status="superseded",
                    extra_fields=cross_sup["extra"],
                    terminal_states=TERMINAL,
                )
            if action not in {"mute", "resume"}:
                gate = state["phase_gate"]
                phase = gate["phases"].get(gate["current"])
                if phase and phase.get("project_root") and Path(phase["project_root"]).is_dir():
                    changed = json.dumps(state, sort_keys=True, ensure_ascii=False) != before
                    if changed or opts.get("expected_revision") is not None or opts.get("expected_state_version") is not None:
                        proj_meta = pstate.sync_phase_to_project(
                            proj_dir,
                            phase["project_root"],
                            phase,
                            session_id=session,
                            host_name=host_name,
                            terminal_states=TERMINAL,
                            action=action,
                            expected_revision=opts.get("expected_revision"),
                            expected_state_version=opts.get("expected_state_version"),
                            set_current=True,
                            allow_takeover=False,
                            superseded_reason=opts.get("supersede_reason"),
                        )
                        phase["ownership"] = proj_meta["ownership"]
                        if isinstance(result, dict):
                            result["state_version"] = proj_meta["state_version"]
        if json.dumps(state, sort_keys=True, ensure_ascii=False) != before:
            if new_session:
                state["auto_prunable"] = True
            state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
            os.replace(temp, path)
            wrote = True
    if wrote and action == "hook":
        maybe_auto_prune(root)
    return result


def default_state_dir(script_path=None):
    """CLI --state-dir overrides ZELEADER_HOME, STAGE_PILOT_HOME, inferred host root, then ~/.codex."""
    value = os.environ.get("ZELEADER_HOME") or os.environ.get("STAGE_PILOT_HOME")
    if value:
        return Path(value).expanduser()
    resolved = Path(script_path).resolve() if script_path else Path(__file__).resolve()
    if len(resolved.parents) >= 4 and resolved.parents[2].name == "skills":
        return resolved.parents[3] / "state" / "zeleader"
    return Path.home() / ".codex" / "state" / "zeleader"


def resolve_session_id(explicit=None):
    if explicit is not None:
        return explicit
    for name in SESSION_ENV_VARS:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    return None


def _parse_bool_flag(value):
    lowered = str(value).strip().lower()
    if lowered in {"true", "1", "yes"}:
        return True
    if lowered in {"false", "0", "no"}:
        return False
    raise argparse.ArgumentTypeError("expected true or false")


def _load_request_data(args):
    if args.input_file is not None and args.json is not None:
        raise ValueError("use either --input-file or --json, not both")
    if args.input_file == "-":
        if args.action == "hook":
            raise ValueError("--input-file - cannot be used with hook action")
        data = json.loads(sys.stdin.read())
    elif args.input_file:
        data = json.loads(Path(args.input_file).read_text(encoding="utf-8-sig"))
    elif args.json is not None:
        data = json.loads(args.json)
    else:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("event and request must be JSON objects")
    direct_fields = (
        ("phase_key", args.phase_key),
        ("title", args.title),
        ("project_root", args.project_root),
        ("decision_level", args.decision_level),
        ("task", args.task),
        ("baseline", args.baseline),
        ("criteria", args.criterion),
        ("non_goals", args.non_goal),
        ("contracts", args.contract),
        ("verify_cmds", args.verify_cmd),
        ("plan_ref", args.plan_ref),
        ("steps", args.step),
        ("related_files", args.related_file),
        ("approval_note", args.approval_note),
        ("offer_id", args.offer_id),
        ("choice", args.choice),
        ("request_id", args.request_id),
        ("summary", args.summary),
        ("has_next", args.has_next),
        ("next_action", args.next_action),
        ("benefit", args.benefit),
        ("handoff_id", args.handoff_id),
        ("status", args.handoff_status),
        ("target_thread_id", args.target_thread_id),
        ("evidence", args.evidence),
        ("expected_revision", args.expected_revision),
        ("expected_state_version", args.expected_state_version),
        ("completed_steps", args.completed_step),
        ("current_step", args.current_step),
        ("next_step", args.next_step),
        ("remaining_risks", args.remaining_risk),
        ("layer", args.layer),
        ("scope", args.scope),
        ("source", args.source),
        ("kind", args.kind),
        ("result", args.result),
        ("receipt_id", args.receipt_id),
        ("verification_id", args.verification_id),
        ("timeout", args.timeout),
        ("max_age_days", args.max_age_days),
        ("idle_days", args.idle_days),
    )
    for key, value in direct_fields:
        if value is not None:
            data[key] = value
    if args.command_argv is not None:
        cmd = list(args.command_argv)
        if cmd and cmd[0] == "--":
            cmd = cmd[1:]
        if cmd:
            data["command"] = cmd
    if args.review_mode is not None:
        if args.action in {"review-start", "review-result"}:
            data["mode"] = args.review_mode
        else:
            data["review_mode"] = args.review_mode
    if args.no_offer and args.offer_choice:
        raise ValueError("use either --no-offer or --offer-choice, not both")
    if args.no_offer:
        data["offer_choice"] = False
    elif args.offer_choice:
        data["offer_choice"] = True
    for flag_key, flag_value in (
        ("confirmed", args.confirmed),
        ("human_confirmed", args.human_confirmed),
        ("followup", args.followup),
        ("safe", args.safe),
        ("verified", args.verified),
        ("edited", args.edited),
        ("require_receipts", args.require_receipts),
        ("dry_run", args.dry_run),
    ):
        if flag_value:
            data[flag_key] = True
    return data


def build_parser():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-dir", type=Path, default=default_state_dir())
    parser.add_argument("--project-state-dir", type=Path, default=None)
    parser.add_argument("--session-id", default=None)
    parser.add_argument("--turn-id")
    parser.add_argument("--action", default="hook")
    parser.add_argument("--input-file", type=str, default=None)
    parser.add_argument("--json", type=str, default=None)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--strict-exit", action="store_true")
    # High-frequency direct CLI fields (combinable with --json / --input-file)
    parser.add_argument("--phase-key")
    parser.add_argument("--title")
    parser.add_argument("--project-root")
    parser.add_argument("--decision-level", choices=sorted(DECISION_LEVELS))
    parser.add_argument("--task")
    parser.add_argument("--baseline")
    parser.add_argument("--criterion", action="append", default=None)
    parser.add_argument("--non-goal", action="append", default=None)
    parser.add_argument("--contract", action="append", default=None)
    parser.add_argument("--verify-cmd", action="append", default=None)
    parser.add_argument("--plan-ref")
    parser.add_argument("--step", action="append", default=None)
    parser.add_argument("--related-file", action="append", default=None)
    parser.add_argument("--confirmed", action="store_true")
    parser.add_argument("--human-confirmed", action="store_true")
    parser.add_argument("--approval-note")
    parser.add_argument("--offer-id")
    parser.add_argument("--choice")
    parser.add_argument("--review-mode", "--mode", dest="review_mode")
    parser.add_argument("--request-id")
    parser.add_argument("--followup", action="store_true")
    parser.add_argument("--summary")
    parser.add_argument("--safe", action="store_true")
    parser.add_argument("--verified", action="store_true")
    parser.add_argument("--has-next", type=_parse_bool_flag, default=None)
    parser.add_argument("--next-action")
    parser.add_argument("--benefit")
    parser.add_argument("--no-offer", action="store_true")
    parser.add_argument("--offer-choice", action="store_true")
    parser.add_argument("--require-receipts", action="store_true")
    # CAS / Checkpoint / Verify options
    parser.add_argument("--expected-revision", type=int, default=None)
    parser.add_argument("--expected-state-version", type=int, default=None)
    parser.add_argument("--completed-step", action="append", default=None)
    parser.add_argument("--current-step")
    parser.add_argument("--next-step")
    parser.add_argument("--remaining-risk", action="append", default=None)
    parser.add_argument("--edited", action="store_true")
    parser.add_argument("--layer", choices=sorted(verify_mod.LAYERS))
    parser.add_argument("--scope", action="append", default=None)
    parser.add_argument("--source")
    parser.add_argument("--kind")
    parser.add_argument("--result")
    parser.add_argument("--receipt-id")
    parser.add_argument("--verification-id")
    parser.add_argument("--timeout", type=float, default=None)
    # Handoff options
    parser.add_argument("--handoff-id")
    parser.add_argument("--handoff-status")
    parser.add_argument("--target-thread-id")
    parser.add_argument("--evidence")
    # Prune options
    parser.add_argument("--max-age-days", type=float, default=None)
    parser.add_argument("--idle-days", type=float, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("command_argv", nargs=argparse.REMAINDER)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.action == "hook":
            event = json.load(sys.stdin)
        else:
            event = {"session_id": resolve_session_id(args.session_id), "turn_id": args.turn_id}
        data = _load_request_data(args)
        if not isinstance(event, dict) or not isinstance(data, dict):
            raise ValueError("event and request must be JSON objects")
        result = process(
            event,
            args.state_dir,
            args.action,
            data,
            args.full,
            project_state_dir=args.project_state_dir,
        )
        print(json.dumps(result, ensure_ascii=False))
        if args.strict_exit and isinstance(result, dict):
            if args.action == "verify" and (result.get("receipt") or {}).get("result") != "passed":
                return 2
            if args.action == "complete" and not (result.get("completed") or result.get("eligible")):
                return 2
    except (ValueError, OSError, TimeoutError, TypeError, KeyError) as exc:
        if args.action == "hook":
            print(json.dumps({"systemMessage": "zeleader 状态核验失败，原记录保留：" + str(exc)[:160]}, ensure_ascii=False))
        else:
            code = "conflict" if isinstance(exc, pstate.ConflictError) else "error"
            print(json.dumps({"error": str(exc), "code": code}, ensure_ascii=False))
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
