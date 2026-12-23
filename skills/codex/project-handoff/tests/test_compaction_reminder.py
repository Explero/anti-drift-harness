#!/usr/bin/env python3
"""DoD-1 & DoD-2 regression tests for tuned Codex compaction_reminder.py (INTERVAL=1 + 600KB/1.5MB + zero expkit coupling)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "compaction_reminder.py"
sys.path.insert(0, str(SCRIPT.parent))
import compaction_reminder as cr


def _expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _run_cli(
    state_dir: Path, payload: dict | None, *args: str, extra_env: dict[str, str] | None = None
) -> dict:
    env = {**os.environ, "PYTHONUTF8": "1"}
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPT), "--state-dir", str(state_dir), *args],
        input=json.dumps(payload, ensure_ascii=False) if payload is not None else "",
        text=True,
        capture_output=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"CLI failed rc={proc.returncode}, stderr={proc.stderr!r}")
    return json.loads(proc.stdout.strip() or "{}")


def main() -> int:
    _expect(cr.INTERVAL == 1, f"Expected INTERVAL=1, got {cr.INTERVAL}")
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        state_dir = base / "state"

        # 1. First automatic compaction immediately makes evaluation_due=True, even with EXPKIT_AGENT=1 (P1-04)
        _run_cli(
            state_dir,
            {"hook_event_name": "PostCompact", "trigger": "auto", "session_id": "s1", "turn_id": "t1"},
            extra_env={"EXPKIT_AGENT": "1"},
        )
        out = _run_cli(
            state_dir,
            {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "turn_id": "t2"},
            extra_env={"EXPKIT_AGENT": "1"},
        )
        ctx = out.get("hookSpecificOutput", {}).get("additionalContext", "")
        _expect("待评估" in ctx and "自动压缩1次" in ctx, f"P1-04/INTERVAL=1 failed: {out}")

        stop1 = _run_cli(
            state_dir,
            {"hook_event_name": "Stop", "session_id": "s1", "turn_id": "t2", "last_assistant_message": "done"},
            extra_env={"EXPKIT_AGENT": "1"},
        )
        _expect(stop1.get("decision") == "block", f"Expected Stop block on missing eval, got {stop1}")

        # 2. P1-05: Unnotified legacy state with next_reminder_at=3 migrates to INTERVAL=1 on load
        legacy_path = cr.state_path(state_dir, "legacy-s")
        legacy_state = cr.fresh_state("legacy-s")
        legacy_state["next_reminder_at"] = 3
        legacy_state["auto_count"] = 1
        del legacy_state["observed_transcript_bytes"]
        del legacy_state["last_size_bytes"]
        del legacy_state["yellow_warned"]
        legacy_path.parent.mkdir(parents=True, exist_ok=True)
        legacy_path.write_text(json.dumps(legacy_state), encoding="utf-8")
        out_leg = _run_cli(
            state_dir,
            {"hook_event_name": "UserPromptSubmit", "session_id": "legacy-s", "turn_id": "t1"},
        )
        _expect(
            "待评估" in out_leg.get("hookSpecificOutput", {}).get("additionalContext", ""),
            f"P1-05 legacy session should migrate to INTERVAL=1 and evaluate at auto_count=1, got {out_leg}",
        )

        # 3. P1-06a: 600KB yellow fires ONCE and dedupes on subsequent turn (no Stop block)
        warn_tp = base / "warn.jsonl"
        warn_tp.write_bytes(b"a" * (650 * 1024))
        out_w1 = _run_cli(
            state_dir,
            {"hook_event_name": "UserPromptSubmit", "session_id": "s-warn", "turn_id": "t1", "transcript_path": str(warn_tp)},
        )
        _expect("600KB黄灯" in out_w1.get("hookSpecificOutput", {}).get("additionalContext", ""), f"Expected 600KB yellow, got {out_w1}")
        out_w2 = _run_cli(
            state_dir,
            {"hook_event_name": "UserPromptSubmit", "session_id": "s-warn", "turn_id": "t2", "transcript_path": str(warn_tp)},
        )
        _expect(out_w2 == {}, f"P1-06a: 600KB yellow should not repeat on 2nd turn, got {out_w2}")
        stop_warn = _run_cli(
            state_dir,
            {"hook_event_name": "Stop", "session_id": "s-warn", "turn_id": "t2", "transcript_path": str(warn_tp)},
        )
        _expect(stop_warn == {}, f"Yellow size must not Stop-block, got {stop_warn}")

        # 4. P1-06b: 1.5MB triggers due + Stop block; after evaluate(skip, next_compaction), +600KB growth re-triggers evaluation!
        hard_tp = base / "hard.jsonl"
        hard_tp.write_bytes(b"a" * (1536 * 1024))
        out_h1 = _run_cli(
            state_dir,
            {"hook_event_name": "UserPromptSubmit", "session_id": "s-hard", "turn_id": "t1", "transcript_path": str(hard_tp)},
        )
        _expect("待评估" in out_h1.get("hookSpecificOutput", {}).get("additionalContext", ""), f"Expected 1.5MB due, got {out_h1}")
        _run_cli(
            state_dir,
            None,
            "--action",
            "evaluate",
            "--session-id",
            "s-hard",
            "--turn-id",
            "t1",
            "--outcome",
            "skip",
            "--note",
            "pure q&a",
            "--next-check",
            "next_compaction",
        )
        # Grow by +600KB -> must re-trigger evaluation & Stop block!
        hard_tp.write_bytes(b"a" * ((1536 + 600) * 1024))
        out_h2 = _run_cli(
            state_dir,
            {"hook_event_name": "UserPromptSubmit", "session_id": "s-hard", "turn_id": "t2", "transcript_path": str(hard_tp)},
        )
        _expect("待评估" in out_h2.get("hookSpecificOutput", {}).get("additionalContext", ""), f"P1-06b: +600KB growth must re-trigger due, got {out_h2}")
        stop_h2 = _run_cli(
            state_dir,
            {"hook_event_name": "Stop", "session_id": "s-hard", "turn_id": "t2", "transcript_path": str(hard_tp)},
        )
        _expect(stop_h2.get("decision") == "block", f"P1-06b: +600KB growth must Stop-block until evaluated, got {stop_h2}")

        # 5. R2 P1: Fresh session starting below 600KB on UserPromptSubmit (599KB) then crossing 1536KB by Stop MUST block!
        grow_tp = base / "grow.jsonl"
        grow_tp.write_bytes(b"a" * (599 * 1024))
        out_g1 = _run_cli(
            state_dir,
            {"hook_event_name": "UserPromptSubmit", "session_id": "s-grow", "turn_id": "t1", "transcript_path": str(grow_tp)},
        )
        _expect(out_g1 == {}, f"599KB UserPromptSubmit should stay silent, got {out_g1}")
        grow_tp.write_bytes(b"a" * (1536 * 1024))
        stop_g = _run_cli(
            state_dir,
            {"hook_event_name": "Stop", "session_id": "s-grow", "turn_id": "t1", "transcript_path": str(grow_tp)},
        )
        _expect(stop_g.get("decision") == "block", f"R2 P1: 599KB->1536KB Stop MUST block, got {stop_g}")

    print("ALL CODEX COMPACTION_REMINDER TESTS PASSED (R2 + P1-04..P1-06 + INTERVAL=1 + 600KB/1.5MB fallback)!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
