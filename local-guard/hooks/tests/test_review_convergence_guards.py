#!/usr/bin/env python3
"""Locked RED-first acceptance tests for Anti-Drift Harness v3.2 Layer-1 review & worktree guards."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_ENV_REPO = os.environ.get("V3_EXAM_REPO_ROOT")
REPO_ROOT = Path(_ENV_REPO).resolve() if _ENV_REPO else _THIS_FILE.parents[3]
RUNTIME_GUARD = REPO_ROOT / "local-guard" / "hooks" / "runtime_guard.py"

RED_BYTES = int(1.5 * 1024 * 1024)
STRIP_ENV_KEYS = (
    "HUMAN_MAIN_OVERRIDE",
    "HUMAN_REANCHOR",
    "HUMAN_CONTRACT_UNLOCK",
    "RUNTIME_GUARD_HANDOFF_BYPASS",
    "RUNTIME_GUARD_CLEAR_LOCK",
    "RUNTIME_GUARD_SCRATCH_ENVS",
    "RUNTIME_GUARD_STATE_DIR",
    "RUNTIME_GUARD_MAX_RED_REVIEWS",
    "RUNTIME_GUARD_MAX_REVIEWS",
    "RUNTIME_GUARD_RESET_REVIEWS",
    "RUNTIME_GUARD_MAX_WORKTREES",
    "RUNTIME_GUARD_MAX_PRUNABLE_WORKTREES",
    "BASELINE_DATA_ROOT",
)


def _expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    proc = subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=Test User",
            "-c",
            "user.email=test@example.com",
            *args,
        ],
        cwd=repo,
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {args} failed in {repo}: rc={proc.returncode}, stderr={proc.stderr}")
    return proc.stdout.strip()


def _init_committed_repo(repo: Path, branch: str = "feat/work") -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", branch)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial commit")
    return _git(repo, "rev-parse", "HEAD")


def _run_hook(payload: dict, extra_env: dict[str, str] | None = None, timeout: float = 30.0) -> tuple[int, dict]:
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    for key in STRIP_ENV_KEYS:
        env.pop(key, None)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, "-B", "-O", "-X", "utf8", str(RUNTIME_GUARD)],
        input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        capture_output=True,
        env=env,
        timeout=timeout,
        check=False,
    )
    raw_out = proc.stdout.decode("utf-8", errors="replace").strip()
    try:
        parsed = json.loads(raw_out) if raw_out else {}
    except ValueError as exc:
        raise AssertionError(
            f"Hook produced invalid JSON: rc={proc.returncode}, out={raw_out!r}, err={proc.stderr!r}"
        ) from exc
    return proc.returncode, parsed


def _write_transcript(
    path: Path,
    *,
    delegates: int = 0,
    target_bytes: int | None = None,
) -> None:
    lines: list[str] = []
    idx = 0
    for i in range(delegates):
        lines.append(
            json.dumps(
                {
                    "step_index": idx,
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {
                            "name": "call_mcp_tool",
                            "args": {
                                "ServerName": "t3-code",
                                "ToolName": "delegate_task",
                                "Arguments": {"role": "implementation", "title": f"t{i}"},
                            },
                        }
                    ],
                }
            )
        )
        idx += 1
    base_text = ("\n".join(lines) + "\n") if lines else ""
    if target_bytes is not None:
        raw = base_text.encode("utf-8")
        if len(raw) < target_bytes:
            prefix = json.dumps({"step_index": idx, "type": "GENERIC", "content": ""})
            overhead = len(prefix.encode("utf-8")) + 1
            pad = max(0, target_bytes - len(raw) - overhead)
            extra = json.dumps({"step_index": idx, "type": "GENERIC", "content": "x" * pad}) + "\n"
            raw = raw + extra.encode("utf-8")
        path.write_bytes(raw)
        if path.stat().st_size != target_bytes:
            diff = target_bytes - path.stat().st_size
            if diff > 0:
                path.write_bytes(path.read_bytes() + (b" " * diff))
            elif diff < 0:
                raw2 = base_text.encode("utf-8")
                prefix = '{"step_index":999,"type":"GENERIC","content":"'
                suffix = '"}\n'
                need = target_bytes - len(raw2) - len(prefix) - len(suffix)
                _expect(need >= 0, f"Cannot size transcript to {target_bytes} bytes")
                path.write_bytes(raw2 + (prefix + ("a" * need) + suffix).encode("utf-8"))
    else:
        path.write_text(base_text or '{"step_index":0,"type":"GENERIC","content":"ok"}\n', encoding="utf-8")


def _delegate_payload(
    *,
    cwd: Path,
    art: Path,
    tp: Path,
    conv: str = "c-v32",
    tool_id: str = "tc-1",
    role: str = "review",
    isolation: str | None = "worktree",
    title: str = "Audit",
    task: str = "perform independent audit",
) -> dict:
    d_args: dict = {"role": role, "mode": "async", "title": title, "task": task}
    if isolation is not None:
        d_args["isolation"] = isolation
    return {
        "hookEventName": "PreToolUse",
        "conversationId": conv,
        "artifactDirectoryPath": str(art),
        "transcriptPath": str(tp),
        "cwd": str(cwd),
        "stepIdx": 10,
        "toolCall": {
            "id": tool_id,
            "name": "call_mcp_tool",
            "args": {"ServerName": "t3-code", "ToolName": "delegate_task", "Arguments": d_args},
        },
    }


def _pre_invocation_payload(*, cwd: Path, art: Path, tp: Path, conv: str) -> dict:
    return {
        "hookEventName": "PreInvocation",
        "conversationId": conv,
        "invocationNum": 0,
        "initialNumSteps": 10,
        "transcriptPath": str(tp),
        "artifactDirectoryPath": str(art),
        "cwd": str(cwd),
    }


class TestReviewConvergenceGuards(unittest.TestCase):
    def setUp(self) -> None:
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.art = self.sandbox / "art"
        self.art.mkdir()

    def _make_red_transcripts(self) -> list[tuple[str, Path]]:
        tp_bytes = self.sandbox / "red_bytes.jsonl"
        _write_transcript(tp_bytes, target_bytes=RED_BYTES)
        _expect(tp_bytes.stat().st_size == RED_BYTES, f"Unexpected byte size: {tp_bytes.stat().st_size}")
        tp_dels = self.sandbox / "red_dels.jsonl"
        _write_transcript(tp_dels, delegates=30)
        return [("bytes_1_5mb", tp_bytes), ("delegates_30", tp_dels)]

    def test_01_red_review_limit_exceeded_idempotency_override_and_banner(self) -> None:
        repo = self.sandbox / "repo_red"
        _init_committed_repo(repo)

        for label, tp in self._make_red_transcripts():
            with self.subTest(red_trigger=label):
                state_env = {"RUNTIME_GUARD_STATE_DIR": str(self.sandbox / f"state_red_{label}")}
                conv = f"conv-red-{label}"

                # 1st worktree review -> ALLOWED
                rc1, out1 = _run_hook(
                    _delegate_payload(cwd=repo, art=self.art, tp=tp, conv=conv, tool_id="rev-1", role="review"),
                    state_env,
                )
                _expect(rc1 == 0 and out1.get("decision") == "allow", f"1st RED review must allow: {out1}")

                # Re-checking 1st tool_call_id -> idempotent ALLOWED
                rc1_dup, out1_dup = _run_hook(
                    _delegate_payload(cwd=repo, art=self.art, tp=tp, conv=conv, tool_id="rev-1", role="review"),
                    state_env,
                )
                _expect(
                    rc1_dup == 0 and out1_dup.get("decision") == "allow",
                    f"Duplicate 1st RED review tool_call_id must be idempotent: {out1_dup}",
                )

                # 2nd worktree review with new tool_call_id -> DENIED with RED_REVIEW_LIMIT_EXCEEDED
                rc2, out2 = _run_hook(
                    _delegate_payload(cwd=repo, art=self.art, tp=tp, conv=conv, tool_id="rev-2", role="review"),
                    state_env,
                )
                _expect(
                    rc2 == 0
                    and out2.get("decision") == "deny"
                    and "RED_REVIEW_LIMIT_EXCEEDED" in str(out2.get("reason") or ""),
                    f"2nd RED review must deny with RED_REVIEW_LIMIT_EXCEEDED: {out2}",
                )

                # Override RUNTIME_GUARD_MAX_RED_REVIEWS=2 allows 2 and denies 3rd
                state_env_2 = {
                    "RUNTIME_GUARD_STATE_DIR": str(self.sandbox / f"state_red2_{label}"),
                    "RUNTIME_GUARD_MAX_RED_REVIEWS": "2",
                }
                conv2 = f"conv-red2-{label}"
                for tid in ("r2-a", "r2-b"):
                    rc_ok, out_ok = _run_hook(
                        _delegate_payload(cwd=repo, art=self.art, tp=tp, conv=conv2, tool_id=tid, role="review"),
                        state_env_2,
                    )
                    _expect(rc_ok == 0 and out_ok.get("decision") == "allow", f"Override=2 must allow {tid}: {out_ok}")
                rc_3, out_3 = _run_hook(
                    _delegate_payload(cwd=repo, art=self.art, tp=tp, conv=conv2, tool_id="r2-c", role="review"),
                    state_env_2,
                )
                _expect(
                    rc_3 == 0
                    and out_3.get("decision") == "deny"
                    and "RED_REVIEW_LIMIT_EXCEEDED" in str(out_3.get("reason") or ""),
                    f"Override=2 must deny 3rd RED review: {out_3}",
                )

                # PreInvocation RED banner indicates at most 1 final review
                rc_inv, out_inv = _run_hook(
                    _pre_invocation_payload(cwd=repo, art=self.art, tp=tp, conv=f"conv-banner-{label}"),
                    {"RUNTIME_GUARD_STATE_DIR": str(self.sandbox / f"state_banner_{label}")},
                )
                _expect(rc_inv == 0, f"PreInvocation rc={rc_inv}")
                step_msg = out_inv.get("injectSteps", [{}])[0].get("systemMessage", {})
                sys_msg = str(step_msg.get("systemMessage") or "")
                _expect("RED" in sys_msg, f"Expected RED banner, got {out_inv!r}")
                _expect(
                    re.search(r"(?:at most\s+1\b|max(?:imum)?\s+1\b|\b1\s+(?:final\s+)?review)", sys_msg, re.IGNORECASE)
                    is not None,
                    f"RED banner must state at most 1 final review allowed, got: {sys_msg!r}",
                )

    def test_02_ac1_ordering_preservation_under_red(self) -> None:
        repo = self.sandbox / "repo_ac1"
        _init_committed_repo(repo)

        for label, tp in self._make_red_transcripts():
            with self.subTest(red_trigger=label):
                state_env = {"RUNTIME_GUARD_STATE_DIR": str(self.sandbox / f"state_ac1_{label}")}
                conv = f"conv-ac1-{label}"

                rc_ok, out_ok = _run_hook(
                    _delegate_payload(
                        cwd=repo, art=self.art, tp=tp, conv=conv, tool_id="r-ok", role="review", isolation="worktree"
                    ),
                    state_env,
                )
                _expect(rc_ok == 0 and out_ok.get("decision") == "allow", f"1st RED worktree review must allow: {out_ok}")

                rc_nowt, out_nowt = _run_hook(
                    _delegate_payload(
                        cwd=repo, art=self.art, tp=tp, conv=conv, tool_id="r-nowt", role="review", isolation=None
                    ),
                    state_env,
                )
                reason = str(out_nowt.get("reason") or "")
                _expect(
                    rc_nowt == 0
                    and out_nowt.get("decision") == "deny"
                    and "WORKTREE_REQUIRED" in reason
                    and "RED_REVIEW_LIMIT_EXCEEDED" not in reason,
                    f"Non-worktree RED review after r-ok MUST deny WORKTREE_REQUIRED (not RED_REVIEW_LIMIT_EXCEEDED): {out_nowt}",
                )

    def test_03_review_loop_circuit_breaker_auto_reset_and_env_reset(self) -> None:
        repo = self.sandbox / "repo_loop"
        _init_committed_repo(repo)
        tp = self.sandbox / "small.jsonl"
        _write_transcript(tp, delegates=1)

        state_env = {"RUNTIME_GUARD_STATE_DIR": str(self.sandbox / "state_loop_default")}

        # 3 worktree reviews on same (repo, HEAD) -> ALLOWED
        for idx in (1, 2, 3):
            rc, out = _run_hook(
                _delegate_payload(cwd=repo, art=self.art, tp=tp, conv="c-loop", tool_id=f"r-{idx}", role="review"),
                state_env,
            )
            _expect(rc == 0 and out.get("decision") == "allow", f"Review round {idx}/3 must allow: {out}")

        # Duplicate tool_call_id at 3/3 stays idempotent (ALLOWED)
        rc_dup, out_dup = _run_hook(
            _delegate_payload(cwd=repo, art=self.art, tp=tp, conv="c-loop", tool_id="r-1", role="review"),
            state_env,
        )
        _expect(rc_dup == 0 and out_dup.get("decision") == "allow", f"Duplicate tool_call_id must allow: {out_dup}")

        # 4th distinct worktree review -> DENIED with REVIEW_LOOP_CIRCUIT_BREAKER
        rc4, out4 = _run_hook(
            _delegate_payload(cwd=repo, art=self.art, tp=tp, conv="c-loop", tool_id="r-4", role="review"),
            state_env,
        )
        _expect(
            rc4 == 0
            and out4.get("decision") == "deny"
            and "REVIEW_LOOP_CIRCUIT_BREAKER" in str(out4.get("reason") or ""),
            f"4th review on same HEAD must deny REVIEW_LOOP_CIRCUIT_BREAKER: {out4}",
        )

        # Advancing HEAD auto-resets counter
        (repo / "README.md").write_text("# Demo updated\n", encoding="utf-8")
        _git(repo, "add", "README.md")
        _git(repo, "commit", "-m", "advance HEAD for review reset")

        for idx in (5, 6, 7):
            rc, out = _run_hook(
                _delegate_payload(cwd=repo, art=self.art, tp=tp, conv="c-loop", tool_id=f"r-{idx}", role="review"),
                state_env,
            )
            _expect(rc == 0 and out.get("decision") == "allow", f"Post-commit review {idx} must allow: {out}")

        rc8, out8 = _run_hook(
            _delegate_payload(cwd=repo, art=self.art, tp=tp, conv="c-loop", tool_id="r-8", role="review"),
            state_env,
        )
        _expect(
            rc8 == 0
            and out8.get("decision") == "deny"
            and "REVIEW_LOOP_CIRCUIT_BREAKER" in str(out8.get("reason") or ""),
            f"4th review on new HEAD must deny REVIEW_LOOP_CIRCUIT_BREAKER: {out8}",
        )

        # RUNTIME_GUARD_RESET_REVIEWS=1 resets blocked 3/3 counter
        rc_reset, out_reset = _run_hook(
            _delegate_payload(cwd=repo, art=self.art, tp=tp, conv="c-loop", tool_id="r-8", role="review"),
            {**state_env, "RUNTIME_GUARD_RESET_REVIEWS": "1"},
        )
        _expect(
            rc_reset == 0 and out_reset.get("decision") == "allow",
            f"RUNTIME_GUARD_RESET_REVIEWS=1 must allow review: {out_reset}",
        )

        # RUNTIME_GUARD_MAX_REVIEWS=2 blocks the 3rd
        state_env_max2 = {
            "RUNTIME_GUARD_STATE_DIR": str(self.sandbox / "state_loop_max2"),
            "RUNTIME_GUARD_MAX_REVIEWS": "2",
        }
        for tid in ("m-1", "m-2"):
            rc_m, out_m = _run_hook(
                _delegate_payload(cwd=repo, art=self.art, tp=tp, conv="c-max2", tool_id=tid, role="review"),
                state_env_max2,
            )
            _expect(rc_m == 0 and out_m.get("decision") == "allow", f"MAX_REVIEWS=2 must allow {tid}: {out_m}")
        rc_m3, out_m3 = _run_hook(
            _delegate_payload(cwd=repo, art=self.art, tp=tp, conv="c-max2", tool_id="m-3", role="review"),
            state_env_max2,
        )
        _expect(
            rc_m3 == 0
            and out_m3.get("decision") == "deny"
            and "REVIEW_LOOP_CIRCUIT_BREAKER" in str(out_m3.get("reason") or ""),
            f"MAX_REVIEWS=2 must block 3rd review: {out_m3}",
        )

        # Denied review (WORKTREE_REQUIRED) MUST NOT consume a review round
        state_env_denied = {"RUNTIME_GUARD_STATE_DIR": str(self.sandbox / "state_loop_denied")}
        rc_bad, out_bad = _run_hook(
            _delegate_payload(
                cwd=repo, art=self.art, tp=tp, conv="c-den", tool_id="den-0", role="review", isolation=None
            ),
            state_env_denied,
        )
        _expect(
            rc_bad == 0
            and out_bad.get("decision") == "deny"
            and "WORKTREE_REQUIRED" in str(out_bad.get("reason") or ""),
            f"Expected WORKTREE_REQUIRED: {out_bad}",
        )
        for tid in ("den-ok-1", "den-ok-2", "den-ok-3"):
            rc_ok, out_ok = _run_hook(
                _delegate_payload(cwd=repo, art=self.art, tp=tp, conv="c-den", tool_id=tid, role="review"),
                state_env_denied,
            )
            _expect(rc_ok == 0 and out_ok.get("decision") == "allow", f"Denied review must not burn round ({tid}): {out_ok}")
        rc_over, out_over = _run_hook(
            _delegate_payload(cwd=repo, art=self.art, tp=tp, conv="c-den", tool_id="den-ok-4", role="review"),
            state_env_denied,
        )
        _expect(
            rc_over == 0
            and out_over.get("decision") == "deny"
            and "REVIEW_LOOP_CIRCUIT_BREAKER" in str(out_over.get("reason") or ""),
            f"4th valid review after non-consumed denial must block: {out_over}",
        )

    def test_04_worktree_sprawl_limit_and_no_side_effects(self) -> None:
        tp = self.sandbox / "small_sprawl.jsonl"
        _write_transcript(tp, delegates=1)

        # (A) Total worktrees >= MAX_WORKTREES (3)
        repo_total = self.sandbox / "repo_sprawl_total"
        _init_committed_repo(repo_total)
        wt1 = self.sandbox / "wt_total_1"
        wt2 = self.sandbox / "wt_total_2"
        _git(repo_total, "worktree", "add", str(wt1), "-b", "feat/wt1")
        _git(repo_total, "worktree", "add", str(wt2), "-b", "feat/wt2")

        env_total = {
            "RUNTIME_GUARD_STATE_DIR": str(self.sandbox / "state_sprawl_total"),
            "RUNTIME_GUARD_MAX_WORKTREES": "3",
            "RUNTIME_GUARD_MAX_PRUNABLE_WORKTREES": "3",
            "RUNTIME_GUARD_MAX_REVIEWS": "1",
        }
        for role, tid in (("implementation", "sp-impl-1"), ("review", "sp-rev-1")):
            rc, out = _run_hook(
                _delegate_payload(
                    cwd=repo_total, art=self.art, tp=tp, conv="c-sp-tot", tool_id=tid, role=role, isolation="worktree"
                ),
                env_total,
            )
            _expect(
                rc == 0
                and out.get("decision") == "deny"
                and "WORKTREE_SPRAWL_LIMIT" in str(out.get("reason") or ""),
                f"Total worktrees==3 must deny role={role} with WORKTREE_SPRAWL_LIMIT: {out}",
            )

        # Remove one worktree (total -> 2 < 3); verify denied calls neither held writer lock nor burned review round
        _git(repo_total, "worktree", "remove", "--force", str(wt2))
        rc_impl_ok, out_impl_ok = _run_hook(
            _delegate_payload(
                cwd=repo_total,
                art=self.art,
                tp=tp,
                conv="c-sp-tot",
                tool_id="sp-impl-after",
                role="implementation",
                isolation="worktree",
            ),
            env_total,
        )
        _expect(
            rc_impl_ok == 0 and out_impl_ok.get("decision") == "allow",
            f"WORKTREE_SPRAWL_LIMIT denial must NOT hold single-writer lock: {out_impl_ok}",
        )
        rc_rev_ok, out_rev_ok = _run_hook(
            _delegate_payload(
                cwd=repo_total,
                art=self.art,
                tp=tp,
                conv="c-sp-tot",
                tool_id="sp-rev-after",
                role="review",
                isolation="worktree",
            ),
            env_total,
        )
        _expect(
            rc_rev_ok == 0 and out_rev_ok.get("decision") == "allow",
            f"WORKTREE_SPRAWL_LIMIT denial must NOT burn a review round: {out_rev_ok}",
        )

        # (B) Prunable worktrees > MAX_PRUNABLE_WORKTREES (1)
        repo_prune = self.sandbox / "repo_sprawl_prunable"
        _init_committed_repo(repo_prune)
        wtp1 = self.sandbox / "wt_prune_1"
        wtp2 = self.sandbox / "wt_prune_2"
        _git(repo_prune, "worktree", "add", str(wtp1), "-b", "feat/wtp1")
        _git(repo_prune, "worktree", "add", str(wtp2), "-b", "feat/wtp2")
        shutil.rmtree(wtp1)
        shutil.rmtree(wtp2)

        env_prune = {
            "RUNTIME_GUARD_STATE_DIR": str(self.sandbox / "state_sprawl_prune"),
            "RUNTIME_GUARD_MAX_WORKTREES": "8",
            "RUNTIME_GUARD_MAX_PRUNABLE_WORKTREES": "1",
        }
        for role, tid in (("implementation", "pr-impl-1"), ("review", "pr-rev-1")):
            rc_p, out_p = _run_hook(
                _delegate_payload(
                    cwd=repo_prune,
                    art=self.art,
                    tp=tp,
                    conv="c-sp-pr",
                    tool_id=tid,
                    role=role,
                    isolation="worktree",
                ),
                env_prune,
            )
            _expect(
                rc_p == 0
                and out_p.get("decision") == "deny"
                and "WORKTREE_SPRAWL_LIMIT" in str(out_p.get("reason") or ""),
                f"Prunable==2 > 1 must deny role={role} with WORKTREE_SPRAWL_LIMIT: {out_p}",
            )

        # After `git worktree prune`, delegates are allowed again
        _git(repo_prune, "worktree", "prune")
        for role, tid in (("review", "pr-rev-after"), ("implementation", "pr-impl-after")):
            rc_ok, out_ok = _run_hook(
                _delegate_payload(
                    cwd=repo_prune,
                    art=self.art,
                    tp=tp,
                    conv="c-sp-pr",
                    tool_id=tid,
                    role=role,
                    isolation="worktree",
                ),
                env_prune,
            )
            _expect(
                rc_ok == 0 and out_ok.get("decision") == "allow",
                f"After git worktree prune, role={role} must allow again: {out_ok}",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
