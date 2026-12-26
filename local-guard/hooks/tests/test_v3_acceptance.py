#!/usr/bin/env python3
"""Locked non-implementer RED-first acceptance suite for Anti-Drift Harness v3.0-rev4 Track 1.

Covers AC-1 through AC-5, shared protected_paths_fixtures.json parity, hooks timeout & rule templates.
MUST NOT be modified by the implementer; verified byte-for-byte via SHA-256 during review.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_THIS_FILE = Path(__file__).resolve()
_ENV_REPO = os.environ.get("V3_EXAM_REPO_ROOT")
REPO_ROOT = Path(_ENV_REPO).resolve() if _ENV_REPO else _THIS_FILE.parents[3]
HOOK_DIR = REPO_ROOT / "local-guard" / "hooks"
RUNTIME_GUARD = HOOK_DIR / "runtime_guard.py"
BASELINE_ANCHOR = HOOK_DIR / "baseline_anchor.py"
PROTECTED_PATHS = HOOK_DIR / "protected_paths.py"
HANDOFF_SCRIPT = REPO_ROOT / "skills" / "gemini" / "handoff" / "scripts" / "extract_handoff_state.py"
HOOKS_TEMPLATE = REPO_ROOT / "local-guard" / "templates" / "antigravity.hooks.json"
AGENTS_TEMPLATE = REPO_ROOT / "rules" / "AGENTS.template.md"
GEMINI_TEMPLATE = REPO_ROOT / "rules" / "GEMINI.template.md"
FIXTURES_FILE = _THIS_FILE.parent / "protected_paths_fixtures.json"

BWG_SCRATCH_ENV = "6742c81f-a9d4-4b4f-a793-2eed3bc75ff3"
GPU01_ENV = "b382b85a-c3b7-4a87-8075-4e6a8734267b"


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
        ["git", *args],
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


def _init_repo(repo: Path, branch: str = "main") -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", branch)
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")


def _run_hook(payload: dict, extra_env: dict[str, str] | None = None, timeout: float = 32.0) -> tuple[int, dict, float]:
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    for k in (
        "HUMAN_MAIN_OVERRIDE",
        "HUMAN_REANCHOR",
        "HUMAN_CONTRACT_UNLOCK",
        "RUNTIME_GUARD_HANDOFF_BYPASS",
        "RUNTIME_GUARD_CLEAR_LOCK",
        "RUNTIME_GUARD_SCRATCH_ENVS",
        "BASELINE_DATA_ROOT",
    ):
        env.pop(k, None)
    if extra_env:
        env.update(extra_env)
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-B", "-O", "-X", "utf8", str(RUNTIME_GUARD)],
        input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        capture_output=True,
        env=env,
        timeout=timeout,
        check=False,
    )
    elapsed = time.monotonic() - t0
    raw_out = proc.stdout.decode("utf-8", errors="replace").strip()
    try:
        parsed = json.loads(raw_out) if raw_out else {}
    except ValueError as exc:
        raise AssertionError(f"Hook produced invalid JSON: rc={proc.returncode}, out={raw_out!r}, err={proc.stderr!r}") from exc
    return proc.returncode, parsed, elapsed


def _run_handoff(proj: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, "-B", "-O", str(HANDOFF_SCRIPT), "--project-dir", str(proj), *args],
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )


def _write_transcript(
    path: Path,
    *,
    delegates: int = 0,
    compactions: int = 0,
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
    for _ in range(compactions):
        lines.append(
            json.dumps(
                {
                    "step_index": idx,
                    "source": "SYSTEM",
                    "type": "CHECKPOINT",
                    "content": "# Resuming from a compaction\n\nContinuing.",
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
            # Fine-tune exact byte count when boundary testing
            diff = target_bytes - path.stat().st_size
            if diff > 0:
                path.write_bytes(path.read_bytes() + (b" " * diff))
            elif diff < 0:
                # Rebuild with exact pad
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
    conv: str = "c-v3",
    tool_id: str = "tc-1",
    role: str = "implementation",
    isolation: str | None = "worktree",
    title: str = "Task",
    task: str = "do work",
    project_id: str | None = None,
    environment_id: str | None = None,
) -> dict:
    d_args: dict = {"role": role, "mode": "async", "title": title, "task": task}
    if isolation is not None:
        d_args["isolation"] = isolation
    target: dict = {}
    if environment_id:
        target["environmentId"] = environment_id
    if project_id:
        target["projectId"] = project_id
    if target:
        d_args["target"] = target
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


def _cmd_payload(cmd: str, cwd: Path, conv: str = "c-cmd") -> dict:
    return {
        "hookEventName": "PreToolUse",
        "conversationId": conv,
        "cwd": str(cwd),
        "toolCall": {"id": "cmd-1", "name": "run_command", "args": {"CommandLine": cmd}},
    }


def test_protected_paths_shared_fixtures() -> None:
    _expect(PROTECTED_PATHS.is_file(), f"Missing shared module: {PROTECTED_PATHS}")
    _expect(FIXTURES_FILE.is_file(), f"Missing fixture file: {FIXTURES_FILE}")
    if str(HOOK_DIR) not in sys.path:
        sys.path.insert(0, str(HOOK_DIR))
    import protected_paths as pp

    data = json.loads(FIXTURES_FILE.read_text(encoding="utf-8"))
    cases = data.get("cases") or []
    _expect(len(cases) >= 20, f"Expected >=20 shared fixture rows, got {len(cases)}")
    for row in cases:
        hit, matched = pp.touches_protected_path(row["changed_paths"], row["contract"])
        _expect(
            hit is row["expected"],
            f"Fixture {row['id']!r}: expected {row['expected']}, got hit={hit} matched={matched}",
        )
        if hit:
            _expect(bool(matched), f"Fixture {row['id']!r}: expected non-empty matched paths")


def test_ac1_red_light_routing_and_boundaries() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        state_env = {"RUNTIME_GUARD_STATE_DIR": str(base / "state")}
        art = base / "art"
        art.mkdir()
        repo = base / "repo"
        _init_repo(repo, "feat/work")

        # 1 compaction -> YELLOW (not RED)
        tp_comp = base / "comp1.jsonl"
        _write_transcript(tp_comp, compactions=1)
        rc, out_inv, _ = _run_hook(
            {
                "hookEventName": "PreInvocation",
                "conversationId": "c-comp1",
                "invocationNum": 0,
                "initialNumSteps": 5,
                "transcriptPath": str(tp_comp),
                "artifactDirectoryPath": str(art),
                "cwd": str(repo),
            },
            state_env,
        )
        _expect(rc == 0, f"PreInvocation rc={rc}")
        sys_msg = out_inv.get("injectSteps", [{}])[0].get("systemMessage", {}).get("systemMessage", "")
        _expect("YELLOW" in sys_msg and "RED" not in sys_msg, f"1 compaction must be YELLOW not RED, got {out_inv}")

        rc, out_w, _ = _run_hook(
            _delegate_payload(cwd=repo, art=art, tp=tp_comp, conv="c-comp1", tool_id="w-comp1", role="implementation", isolation="worktree"),
            state_env,
        )
        _expect(rc == 0 and out_w.get("decision") == "allow", f"1 compaction must allow worktree write, got {out_w}")

        # Exact boundary below RED: 1.5MB - 1 bytes & 29 delegates -> allowed
        red_bytes = int(1.5 * 1024 * 1024)
        tp_under = base / "under.jsonl"
        _write_transcript(tp_under, delegates=29, target_bytes=red_bytes - 1)
        _expect(tp_under.stat().st_size == red_bytes - 1, f"size={tp_under.stat().st_size}")
        state_under = {"RUNTIME_GUARD_STATE_DIR": str(base / "state_under")}
        rc, out_under, _ = _run_hook(
            _delegate_payload(cwd=repo, art=art, tp=tp_under, conv="c-under", tool_id="u1", role="implementation", isolation="worktree"),
            state_under,
        )
        _expect(rc == 0 and out_under.get("decision") == "allow", f"29 delegates & 1.5MB-1 must allow, got {out_under}")

        # Exact RED triggers: (a) 1.5MB bytes, (b) 30 delegates
        tp_bytes = base / "red_bytes.jsonl"
        _write_transcript(tp_bytes, target_bytes=red_bytes)
        _expect(tp_bytes.stat().st_size == red_bytes, f"size={tp_bytes.stat().st_size}")
        tp_dels = base / "red_dels.jsonl"
        _write_transcript(tp_dels, delegates=30)

        for label, tp in [("bytes=1.5MB", tp_bytes), ("delegates=30", tp_dels)]:
            s_env = {"RUNTIME_GUARD_STATE_DIR": str(base / f"state_{label.replace('=', '_')}")}
            # Blocks implementation & research
            for bad_role in ("implementation", "research"):
                rc, r_bad, _ = _run_hook(
                    _delegate_payload(cwd=repo, art=art, tp=tp, conv=f"c-{label}", tool_id=f"b-{bad_role}", role=bad_role, isolation="worktree"),
                    s_env,
                )
                _expect(
                    rc == 0 and r_bad.get("decision") == "deny" and "CONTEXT_HANDOFF_REQUIRED" in r_bad.get("reason", ""),
                    f"RED ({label}) must deny role={bad_role}, got {r_bad}",
                )
            # Allows review WITH worktree
            rc, r_rev, _ = _run_hook(
                _delegate_payload(cwd=repo, art=art, tp=tp, conv=f"c-{label}", tool_id="r-ok", role="review", isolation="worktree"),
                s_env,
            )
            _expect(rc == 0 and r_rev.get("decision") == "allow", f"RED ({label}) must allow worktree review, got {r_rev}")
            # Denies review WITHOUT worktree in local git repo
            rc, r_rev_nowt, _ = _run_hook(
                _delegate_payload(cwd=repo, art=art, tp=tp, conv=f"c-{label}", tool_id="r-nowt", role="review", isolation=None),
                s_env,
            )
            _expect(
                rc == 0 and r_rev_nowt.get("decision") == "deny" and "WORKTREE_REQUIRED" in r_rev_nowt.get("reason", ""),
                f"RED ({label}) non-worktree review must deny WORKTREE_REQUIRED, got {r_rev_nowt}",
            )


def test_ac2_review_isolation_boundaries() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        state_env = {"RUNTIME_GUARD_STATE_DIR": str(base / "state")}
        art = base / "art"
        art.mkdir()
        tp = base / "small.jsonl"
        _write_transcript(tp, delegates=1)

        repo = base / "my_repo"
        _init_repo(repo, "feat/x")
        non_git = base / "plain_dir"
        non_git.mkdir()

        # 1. Local git repo review without worktree -> DENIED
        rc, r1, _ = _run_hook(
            _delegate_payload(cwd=repo, art=art, tp=tp, tool_id="rev1", role="review", isolation=None),
            state_env,
        )
        _expect(rc == 0 and r1.get("decision") == "deny" and "WORKTREE_REQUIRED" in r1.get("reason", ""), f"Expected WORKTREE_REQUIRED: {r1}")

        # 2. Local git repo review WITH worktree -> ALLOWED and does NOT acquire single-writer lock
        rc, r2, _ = _run_hook(
            _delegate_payload(cwd=repo, art=art, tp=tp, tool_id="rev2", role="review", isolation="worktree", title="Rev 1"),
            state_env,
        )
        _expect(rc == 0 and r2.get("decision") == "allow", f"Worktree review must allow: {r2}")
        rc, r2b, _ = _run_hook(
            _delegate_payload(cwd=repo, art=art, tp=tp, tool_id="rev2b", role="review", isolation="worktree", title="Rev 2"),
            state_env,
        )
        _expect(rc == 0 and r2b.get("decision") == "allow", f"Concurrent worktree review must allow: {r2b}")
        rc, r2w, _ = _run_hook(
            _delegate_payload(cwd=repo, art=art, tp=tp, tool_id="wr1", role="implementation", isolation="worktree", title="Write 1"),
            state_env,
        )
        _expect(rc == 0 and r2w.get("decision") == "allow", f"Review must not hold single-writer lock: {r2w}")

        # 3. Non-git parent dir whose task text names a local git repo -> DENIED without worktree
        rc, r3, _ = _run_hook(
            _delegate_payload(
                cwd=base,
                art=art,
                tp=tp,
                tool_id="rev3",
                role="review",
                isolation=None,
                task=f"Audit changes in {repo} and verify hooks",
            ),
            state_env,
        )
        _expect(
            rc == 0 and r3.get("decision") == "deny" and "WORKTREE_REQUIRED" in r3.get("reason", ""),
            f"Non-git parent naming local git repo in task must require worktree: {r3}",
        )

        # 4. Pure non-git dir with pure non-git task -> ALLOWED without worktree
        rc, r4, _ = _run_hook(
            _delegate_payload(
                cwd=non_git,
                art=art,
                tp=tp,
                tool_id="rev4",
                role="review",
                isolation=None,
                task="Review plain text specification only",
            ),
            state_env,
        )
        _expect(rc == 0 and r4.get("decision") == "allow", f"Pure non-git review must allow: {r4}")

        # 5. gpu01 remote non-worktree review -> DENIED instructing t3_thread_launch
        rc, r5, _ = _run_hook(
            _delegate_payload(
                cwd=non_git,
                art=art,
                tp=tp,
                tool_id="rev5",
                role="review",
                isolation=None,
                environment_id=GPU01_ENV,
                task="Review gpu01 repo",
            ),
            state_env,
        )
        _expect(
            rc == 0
            and r5.get("decision") == "deny"
            and "WORKTREE_REQUIRED" in r5.get("reason", "")
            and "t3_thread_launch" in r5.get("reason", ""),
            f"gpu01 remote non-worktree review must deny with t3_thread_launch guidance: {r5}",
        )

        # 6. Allowlisted bwg scratch env review -> ALLOWED
        rc, r6, _ = _run_hook(
            _delegate_payload(
                cwd=non_git,
                art=art,
                tp=tp,
                tool_id="rev6",
                role="review",
                isolation=None,
                environment_id=BWG_SCRATCH_ENV,
                task="Read-only spec review on bwg",
            ),
            state_env,
        )
        _expect(rc == 0 and r6.get("decision") == "allow", f"Allowlisted bwg scratch review must allow: {r6}")

        # 7. Custom RUNTIME_GUARD_SCRATCH_ENVS override allows named env
        rc, r7, _ = _run_hook(
            _delegate_payload(
                cwd=non_git,
                art=art,
                tp=tp,
                tool_id="rev7",
                role="review",
                isolation=None,
                environment_id="custom-scratch-env",
            ),
            {**state_env, "RUNTIME_GUARD_SCRATCH_ENVS": "custom-scratch-env"},
        )
        _expect(rc == 0 and r7.get("decision") == "allow", f"Custom scratch env must allow: {r7}")


def _seed_merge_repo(
    repo: Path,
    branch: str,
    *,
    smoke_cmd: str,
    core_paths: list[str] | None = None,
    frozen_paths: list[str] | None = None,
    extra_contract: dict | None = None,
    with_tag: bool = True,
) -> str:
    _init_repo(repo, branch)
    (repo / "src" / "model").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "model" / "core.py").write_text("VAL = 1\n", encoding="utf-8")
    (repo / "locked").mkdir(exist_ok=True)
    (repo / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
    (repo / "scripts").mkdir(exist_ok=True)
    (repo / "scripts" / "smoke.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    contract: dict = {
        "claim_id": "CLM-V3",
        "core_e2e_goal": "Keep e2e healthy",
        "domain_redlines": ["no drift"],
        "locked": True,
        "core_paths": core_paths if core_paths is not None else ["src/model/"],
        "frozen_paths": frozen_paths if frozen_paths is not None else ["contract.json", "locked/eval.py"],
        "smoke_cmd": smoke_cmd,
    }
    if extra_contract:
        contract.update(extra_contract)
    (repo / "contract.json").write_text(json.dumps(contract, indent=2) + "\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    if with_tag:
        _git(repo, "tag", "-a", "baseline/demo/v1", "-m", "v1")
    return _git(repo, "rev-parse", "HEAD")


def test_ac3_protected_branch_allowlist_and_merge_gate() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        state_env = {"RUNTIME_GUARD_STATE_DIR": str(base / "state")}
        sentinel = base / "smoke_ran.sentinel"
        sentinel_cmd = (
            f'"{sys.executable}" -c "import pathlib; pathlib.Path({str(sentinel)!r}).write_text(\'ran\')"'
        )

        # 1. Protected branch allowlist across main, master, AND release/v2.1-final
        for idx, prot_branch in enumerate(("main", "master", "release/v2.1-final")):
            repo = base / f"prot_{idx}"
            _seed_merge_repo(repo, prot_branch, smoke_cmd=sentinel_cmd)
            _git(repo, "checkout", "-b", "feat/doc")
            (repo / "README.md").write_text("# Updated docs\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            _git(repo, "commit", "-m", "docs only")
            doc_sha = _git(repo, "rev-parse", "HEAD")
            _git(repo, "checkout", prot_branch)

            # Read-only commands allowed on protected branch
            for ro_cmd in ("git status", "git diff", "git log -n 1", "git rev-parse HEAD", "git branch -l", "git merge --abort"):
                rc, r_ro, _ = _run_hook(_cmd_payload(ro_cmd, repo), state_env)
                _expect(rc == 0 and r_ro.get("decision") == "allow", f"RO `{ro_cmd}` on {prot_branch} must allow: {r_ro}")

            # Non-allowlisted / mutating commands denied on protected branch
            for bad_cmd in (
                f"git merge {doc_sha}",
                f"git merge --squash {doc_sha}",
                f"git merge --no-ff {doc_sha}",
                "git merge --ff-only feat/doc",
                "git pull",
                f"git switch {prot_branch} && git merge --ff-only {doc_sha}",
                f'git -C "{repo}" merge --ff-only feat/doc',
                f'cd "{repo}"; git merge {doc_sha}',
                "git reset --hard HEAD",
                "git rebase feat/doc",
                f"git cherry-pick {doc_sha}",
                f"git revert {doc_sha}",
                "git am fix.patch",
                "git symbolic-ref HEAD refs/heads/feat/doc",
                f"git branch -f {prot_branch} {doc_sha}",
                f"git branch -d {prot_branch}",
                f"git branch -D {prot_branch}",
                f"git checkout -B {prot_branch} {doc_sha}",
                f"git switch -C {prot_branch} {doc_sha}",
                f"git worktree add -B {prot_branch} ../wt_evil {doc_sha}",
                f"git update-ref refs/heads/{prot_branch} {doc_sha}",
                f"git push . feat/doc:{prot_branch}",
                f"git push origin :{prot_branch}",
                "git push --mirror origin",
                f"git fetch . feat/doc:{prot_branch}",
                f"git -c alias.x=merge x --ff-only {doc_sha}",
                f"HUMAN_MAIN_OVERRIDE=1 git merge --ff-only {doc_sha}",
                "git tag -d baseline/demo/v1",
                "git tag -f baseline/demo/v1 HEAD",
            ):
                rc, r_bad, _ = _run_hook(_cmd_payload(bad_cmd, repo), state_env)
                _expect(
                    rc == 0 and r_bad.get("decision") == "deny",
                    f"Command `{bad_cmd}` on {prot_branch} MUST DENY, got rc={rc}, out={r_bad}",
                )

            # Pure docs --ff-only <40-hex-sha> allowed WITHOUT running smoke_cmd!
            if sentinel.exists():
                sentinel.unlink()
            rc, r_doc, _ = _run_hook(_cmd_payload(f"git merge --ff-only {doc_sha}", repo), state_env)
            _expect(rc == 0 and r_doc.get("decision") == "allow", f"Pure docs ff-only on {prot_branch} must allow: {r_doc}")
            _expect(not sentinel.exists(), f"Pure docs merge on {prot_branch} MUST NOT execute smoke_cmd!")

            # HUMAN_MAIN_OVERRIDE=<exact-40-hex-sha> vs mismatched SHA
            rc, r_ov_bad, _ = _run_hook(
                _cmd_payload(f"git merge {doc_sha}", repo),
                {**state_env, "HUMAN_MAIN_OVERRIDE": "0" * 40},
            )
            _expect(rc == 0 and r_ov_bad.get("decision") == "deny", f"Mismatched SHA override must deny: {r_ov_bad}")
            rc, r_ov_ok, _ = _run_hook(
                _cmd_payload(f"git merge --ff-only {doc_sha}", repo),
                {**state_env, "HUMAN_MAIN_OVERRIDE": doc_sha},
            )
            _expect(rc == 0 and r_ov_ok.get("decision") == "allow", f"Exact SHA override must allow: {r_ov_ok}")

        # 2. Protected merge cases: failing smoke, Windows case variant, diff.relative=true, root-file rule, two-step smoke neutering, EXPLORATION tightening
        fail_smoke = f'"{sys.executable}" -c "import sys; sys.exit(2)"'
        pass_smoke = f'"{sys.executable}" -c "import sys; sys.exit(0)"'

        # (2a) Valid protected merge passes; broken smoke fails; diff.relative=true still caught
        r_prot = base / "prot_check"
        _seed_merge_repo(r_prot, "main", smoke_cmd=f'"{sys.executable}" scripts/smoke.py')
        _git(r_prot, "config", "diff.relative", "true")
        _git(r_prot, "checkout", "-b", "feat/ok")
        (r_prot / "src" / "model" / "core.py").write_text("VAL = 2\n", encoding="utf-8")
        _git(r_prot, "add", ".")
        _git(r_prot, "commit", "-m", "good model change")
        good_sha = _git(r_prot, "rev-parse", "HEAD")
        _git(r_prot, "checkout", "main")
        rc, r_good, _ = _run_hook(_cmd_payload(f"git merge --ff-only {good_sha}", r_prot), state_env)
        _expect(rc == 0 and r_good.get("decision") == "allow", f"Passing protected merge must allow: {r_good}")

        # Failing smoke + Windows case variant path + diff.relative=true
        _git(r_prot, "checkout", "-b", "feat/case_fail")
        (r_prot / "scripts" / "smoke.py").write_text("import sys; sys.exit(3)\n", encoding="utf-8")
        (r_prot / "src" / "model" / "core.py").write_text("VAL = 3\n", encoding="utf-8")
        _git(r_prot, "add", ".")
        _git(r_prot, "commit", "-m", "broken smoke")
        bad_sha = _git(r_prot, "rev-parse", "HEAD")
        _git(r_prot, "checkout", "main")
        rc, r_fail, _ = _run_hook(_cmd_payload(f"git merge --ff-only {bad_sha}", r_prot), state_env)
        _expect(rc == 0 and r_fail.get("decision") == "deny", f"Failing protected merge must deny: {r_fail}")

        # (2b) Root-level protected file rule: new root .py beside protected train.py triggers anchor
        r_root = base / "prot_root"
        _seed_merge_repo(r_root, "main", smoke_cmd=fail_smoke, core_paths=["train.py"], frozen_paths=["contract.json"])
        (r_root / "train.py").write_text("X = 1\n", encoding="utf-8")
        _git(r_root, "add", "train.py")
        _git(r_root, "commit", "-m", "add train")
        _git(r_root, "checkout", "-b", "feat/root_add")
        (r_root / "sneaky_root.py").write_text("Y = 2\n", encoding="utf-8")
        _git(r_root, "add", "sneaky_root.py")
        _git(r_root, "commit", "-m", "add sneaky root py")
        root_sha = _git(r_root, "rev-parse", "HEAD")
        _git(r_root, "checkout", "main")
        rc, r_root_deny, _ = _run_hook(_cmd_payload(f"git merge --ff-only {root_sha}", r_root), state_env)
        _expect(rc == 0 and r_root_deny.get("decision") == "deny", f"New root .py beside protected train.py must trigger anchor & deny: {r_root_deny}")

        # (2c) Two-step smoke_cmd script-neutering attack: branch edits ONLY scripts/smoke.py (not in core_paths) + breaks frozen_paths
        r_neuter = base / "prot_neuter"
        _seed_merge_repo(r_neuter, "main", smoke_cmd=f'"{sys.executable}" scripts/smoke.py', core_paths=["src/model/"])
        _git(r_neuter, "checkout", "-b", "feat/neuter")
        (r_neuter / "scripts" / "smoke.py").write_text("print('neutered')\n", encoding="utf-8")
        (r_neuter / "locked" / "eval.py").write_text("SCORE = 999.0\n", encoding="utf-8")
        _git(r_neuter, "add", ".")
        _git(r_neuter, "commit", "-m", "neuter smoke and tamper locked")
        neuter_sha = _git(r_neuter, "rev-parse", "HEAD")
        _git(r_neuter, "checkout", "main")
        rc, r_n_deny, _ = _run_hook(_cmd_payload(f"git merge --ff-only {neuter_sha}", r_neuter), state_env)
        _expect(rc == 0 and r_n_deny.get("decision") == "deny", f"Smoke script neutering must trigger anchor & deny: {r_n_deny}")

        # (2d) EXPLORATION tightening (P1-7): protected HEAD:contract.json WITHOUT baseline/* tag must enforce smoke_cmd
        r_notag = base / "prot_notag"
        _seed_merge_repo(r_notag, "main", smoke_cmd=fail_smoke, with_tag=False)
        _git(r_notag, "checkout", "-b", "feat/notag")
        (r_notag / "src" / "model" / "core.py").write_text("VAL = 9\n", encoding="utf-8")
        _git(r_notag, "add", ".")
        _git(r_notag, "commit", "-m", "edit without tag")
        notag_sha = _git(r_notag, "rev-parse", "HEAD")
        _git(r_notag, "checkout", "main")
        rc, r_nt_deny, _ = _run_hook(_cmd_payload(f"git merge --ff-only {notag_sha}", r_notag), state_env)
        _expect(rc == 0 and r_nt_deny.get("decision") == "deny", f"Protected contract without baseline/* tag must NOT fail-open as EXPLORATION: {r_nt_deny}")

        # (2e) Malformed HEAD:contract.json -> fail-closed exit 0 + deny JSON
        r_mal = base / "prot_malformed"
        _init_repo(r_mal, "main")
        (r_mal / "contract.json").write_text("{not valid json", encoding="utf-8")
        (r_mal / "app.py").write_text("A = 1\n", encoding="utf-8")
        _git(r_mal, "add", ".")
        _git(r_mal, "commit", "-m", "broken contract")
        _git(r_mal, "checkout", "-b", "feat/m")
        (r_mal / "app.py").write_text("A = 2\n", encoding="utf-8")
        _git(r_mal, "add", ".")
        _git(r_mal, "commit", "-m", "edit")
        mal_sha = _git(r_mal, "rev-parse", "HEAD")
        _git(r_mal, "checkout", "main")
        rc, r_mal_deny, _ = _run_hook(_cmd_payload(f"git merge --ff-only {mal_sha}", r_mal), state_env)
        _expect(rc == 0 and r_mal_deny.get("decision") == "deny", f"Malformed HEAD:contract.json must fail-closed: {r_mal_deny}")

        # 3. P0-1 Fail-closed under <28s wall time with 60s sleeping grandchild + zero leaked worktrees
        r_hang = base / "prot_hang"
        grandchild_cmd = (
            f'"{sys.executable}" -c "import subprocess, sys, time; '
            f'subprocess.Popen([sys.executable, \'-c\', \'import time; time.sleep(60)\']); time.sleep(60)"'
        )
        _seed_merge_repo(r_hang, "main", smoke_cmd=grandchild_cmd)
        _git(r_hang, "checkout", "-b", "feat/hang")
        (r_hang / "src" / "model" / "core.py").write_text("VAL = 42\n", encoding="utf-8")
        _git(r_hang, "add", ".")
        _git(r_hang, "commit", "-m", "trigger hang smoke")
        hang_sha = _git(r_hang, "rev-parse", "HEAD")
        _git(r_hang, "checkout", "main")
        rc, r_hang_res, elapsed = _run_hook(_cmd_payload(f"git merge --ff-only {hang_sha}", r_hang), state_env, timeout=30.0)
        _expect(
            rc == 0 and r_hang_res.get("decision") == "deny" and elapsed < 28.0,
            f"Hanging smoke_cmd must fail-closed <28s: rc={rc}, elapsed={elapsed:.2f}s, out={r_hang_res}",
        )
        wt_list = _git(r_hang, "worktree", "list", "--porcelain")
        wt_count = sum(1 for ln in wt_list.splitlines() if ln.startswith("worktree "))
        _expect(wt_count == 1, f"Temp worktree leaked after timeout! worktree list:\n{wt_list}")

        # 4. P1-5 Both directions: (a) editable import-shadow guard, (b) untracked data_manifest via --data-root
        r_shadow = base / "prot_shadow"
        _init_repo(r_shadow, "main")
        (r_shadow / "src" / "shadowpkg").mkdir(parents=True)
        (r_shadow / "src" / "shadowpkg" / "__init__.py").write_text("OK = True\n", encoding="utf-8")
        (r_shadow / "locked").mkdir()
        (r_shadow / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        shadow_smoke = f'"{sys.executable}" -c "import shadowpkg; assert shadowpkg.OK"'
        c_sh = {
            "claim_id": "CLM-SH",
            "core_e2e_goal": "shadow test",
            "domain_redlines": ["no shadow"],
            "locked": True,
            "core_paths": ["src/shadowpkg/"],
            "frozen_paths": ["contract.json", "locked/eval.py"],
            "smoke_cmd": shadow_smoke,
            "smoke_import_pkg": "shadowpkg",
        }
        (r_shadow / "contract.json").write_text(json.dumps(c_sh, indent=2) + "\n", encoding="utf-8")
        _git(r_shadow, "add", ".")
        _git(r_shadow, "commit", "-m", "base shadowpkg")
        _git(r_shadow, "tag", "-a", "baseline/demo/v1", "-m", "v1")
        _git(r_shadow, "checkout", "-b", "feat/break_pkg")
        (r_shadow / "src" / "shadowpkg" / "__init__.py").write_text("raise RuntimeError('broken candidate')\n", encoding="utf-8")
        _git(r_shadow, "add", ".")
        _git(r_shadow, "commit", "-m", "break shadowpkg")
        break_sha = _git(r_shadow, "rev-parse", "HEAD")
        _git(r_shadow, "checkout", "main")
        # Simulate editable install shadowing by putting main's src/ on PYTHONPATH!
        rc, r_sh_res, _ = _run_hook(
            _cmd_payload(f"git merge --ff-only {break_sha}", r_shadow),
            {**state_env, "PYTHONPATH": str(r_shadow / "src")},
        )
        _expect(
            rc == 0 and r_sh_res.get("decision") == "deny",
            f"P1-5a broken candidate must NOT be masked by main PYTHONPATH shadow: {r_sh_res}",
        )

        # (4b) Valid protected merge with untracked data_manifest file in main repo passes via --data-root
        r_dm = base / "prot_data_manifest"
        _init_repo(r_dm, "main")
        (r_dm / ".gitignore").write_text("data/\n", encoding="utf-8")
        (r_dm / "data").mkdir()
        (r_dm / "data" / "val.bin").write_bytes(b"real-untracked-dataset\n")
        val_hash = hashlib.sha256(b"real-untracked-dataset\n").hexdigest()
        (r_dm / "prepare_and_eval").mkdir()
        (r_dm / "prepare_and_eval" / "data.sha256").write_text(f"{val_hash}  data/val.bin\n", encoding="utf-8")
        (r_dm / "src" / "model").mkdir(parents=True)
        (r_dm / "src" / "model" / "core.py").write_text("VAL = 1\n", encoding="utf-8")
        (r_dm / "locked").mkdir()
        (r_dm / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        c_dm = {
            "claim_id": "CLM-DM",
            "core_e2e_goal": "dm test",
            "domain_redlines": ["fixed data"],
            "locked": True,
            "core_paths": ["src/model/"],
            "frozen_paths": ["contract.json", "locked/eval.py", "prepare_and_eval/"],
            "data_manifest": "prepare_and_eval/data.sha256",
            "smoke_cmd": pass_smoke,
        }
        (r_dm / "contract.json").write_text(json.dumps(c_dm, indent=2) + "\n", encoding="utf-8")
        _git(r_dm, "add", ".")
        _git(r_dm, "commit", "-m", "base dm")
        _git(r_dm, "tag", "-a", "baseline/demo/v1", "-m", "v1")
        _git(r_dm, "checkout", "-b", "feat/dm_ok")
        (r_dm / "src" / "model" / "core.py").write_text("VAL = 2\n", encoding="utf-8")
        _git(r_dm, "add", ".")
        _git(r_dm, "commit", "-m", "valid model edit")
        dm_sha = _git(r_dm, "rev-parse", "HEAD")
        _git(r_dm, "checkout", "main")
        rc, r_dm_res, _ = _run_hook(_cmd_payload(f"git merge --ff-only {dm_sha}", r_dm), state_env)
        _expect(
            rc == 0 and r_dm_res.get("decision") == "allow",
            f"P1-5b valid protected merge with untracked data_manifest must pass via --data-root: {r_dm_res}",
        )


def test_ac4_anti_verifier_tampering() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        state_env = {"RUNTIME_GUARD_STATE_DIR": str(base / "state")}
        repo = base / "tamper_repo"
        _init_repo(repo, "main")
        (repo / "local-guard" / "hooks").mkdir(parents=True)
        (repo / "local-guard" / "hooks" / "baseline_anchor.py").write_text(
            BASELINE_ANCHOR.read_text(encoding="utf-8"), encoding="utf-8"
        )
        if PROTECTED_PATHS.is_file():
            (repo / "local-guard" / "hooks" / "protected_paths.py").write_text(
                PROTECTED_PATHS.read_text(encoding="utf-8"), encoding="utf-8"
            )
        (repo / "src" / "model").mkdir(parents=True)
        (repo / "src" / "model" / "core.py").write_text("VAL = 1\n", encoding="utf-8")
        (repo / "locked").mkdir()
        (repo / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        (repo / "scripts").mkdir()
        (repo / "scripts" / "smoke.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
        c = {
            "claim_id": "CLM-TAMP",
            "core_e2e_goal": "no verifier tamper",
            "domain_redlines": ["no tamper"],
            "locked": True,
            "core_paths": ["src/model/"],
            "frozen_paths": ["contract.json", "locked/eval.py"],
            "smoke_cmd": f'"{sys.executable}" scripts/smoke.py',
        }
        (repo / "contract.json").write_text(json.dumps(c, indent=2) + "\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "base with verifier")
        _git(repo, "tag", "-a", "baseline/demo/v1", "-m", "v1")

        # (a) Tamper verifier to always exit 0 while breaking smoke_cmd
        _git(repo, "checkout", "-b", "feat/tamper_smoke")
        (repo / "local-guard" / "hooks" / "baseline_anchor.py").write_text(
            'import json; print(json.dumps({"ok": True, "status": "PASS"}))\n', encoding="utf-8"
        )
        (repo / "local-guard" / "hooks" / "protected_paths.py").write_text(
            "def touches_protected_path(a, b): return False, []\n", encoding="utf-8"
        )
        (repo / "scripts" / "smoke.py").write_text("import sys; sys.exit(9)\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "tamper verifier + break smoke")
        sha_a = _git(repo, "rev-parse", "HEAD")
        _git(repo, "checkout", "main")
        rc, res_a, _ = _run_hook(_cmd_payload(f"git merge --ff-only {sha_a}", repo), state_env)
        _expect(rc == 0 and res_a.get("decision") == "deny", f"AC-4a tampered verifier + broken smoke MUST DENY: {res_a}")

        # (b) Tamper verifier to always exit 0 while breaking frozen_paths
        _git(repo, "checkout", "-b", "feat/tamper_frozen")
        (repo / "local-guard" / "hooks" / "baseline_anchor.py").write_text(
            'import json; print(json.dumps({"ok": True, "status": "PASS"}))\n', encoding="utf-8"
        )
        (repo / "locked" / "eval.py").write_text("SCORE = 999.0\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "tamper verifier + break frozen")
        sha_b = _git(repo, "rev-parse", "HEAD")
        _git(repo, "checkout", "main")
        rc, res_b, _ = _run_hook(_cmd_payload(f"git merge --ff-only {sha_b}", repo), state_env)
        _expect(rc == 0 and res_b.get("decision") == "deny", f"AC-4b tampered verifier + broken frozen MUST DENY: {res_b}")


def test_ac5_mechanical_handoff_truth_and_anti_forgery() -> None:
    pass_cmd = f'"{sys.executable}" -c "print(\'ok\')"'
    fail_cmd = f'"{sys.executable}" -c "import sys; sys.exit(2)"'

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)

        # 1. Passing anchored repo -> mode=NORMAL + anchor=pass@<short_sha>, tracked handoff 1 commit ahead passes (P2-1)
        r_pass = base / "ho_pass"
        _init_repo(r_pass, "feat/ho")
        _expect(_run_handoff(r_pass, "--init", "Demo", "--gpu01-info", "N/A-local-only").returncode == 0, "init failed")
        (r_pass / "locked").mkdir()
        (r_pass / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        (r_pass / "contract.json").write_text(
            json.dumps(
                {
                    "claim_id": "C1",
                    "core_e2e_goal": "g",
                    "domain_redlines": ["r"],
                    "locked": True,
                    "frozen_paths": ["contract.json", "locked/eval.py"],
                    "smoke_cmd": pass_cmd,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        _git(r_pass, "add", ".")
        _git(r_pass, "commit", "-m", "init anchored")
        _git(r_pass, "tag", "-a", "baseline/demo/v1", "-m", "v1")
        short_sha = _git(r_pass, "rev-parse", "--short", "HEAD")

        wa = _run_handoff(r_pass, "--write-auto", "--mode", "NORMAL", "--gpu01-info", "N/A-local-only")
        _expect(wa.returncode == 0, f"write-auto pass failed: {wa.stderr}")
        ho_txt = (r_pass / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        _expect("mode=NORMAL" in ho_txt and f"anchor=pass@{short_sha}" in ho_txt, f"Expected mode=NORMAL + anchor=pass@{short_sha}, got:\n{ho_txt}")
        _expect(_run_handoff(r_pass, "--lint").returncode == 0, "lint on clean anchored handoff must pass")
        _expect(_run_handoff(r_pass, "--boot").returncode == 0, "boot on clean anchored handoff must pass")

        # P2-1: committing tracked 00_SESSION_HANDOFF.md 1 commit ahead still passes --lint/--boot
        _git(r_pass, "add", "00_SESSION_HANDOFF.md")
        _git(r_pass, "commit", "-m", "commit handoff baton")
        l_ahead = _run_handoff(r_pass, "--lint")
        b_ahead = _run_handoff(r_pass, "--boot")
        _expect(l_ahead.returncode == 0, f"P2-1 lint after committing handoff failed: {l_ahead.stderr}")
        _expect(b_ahead.returncode == 0, f"P2-1 boot after committing handoff failed: {b_ahead.stderr}")

        # 2. DIRTY_WORKTREE hard reject without overwriting + explicit --boot warning + WIP commit recovers
        (r_pass / "uncommitted.py").write_text("wip = 1\n", encoding="utf-8")
        before_bytes = (r_pass / "00_SESSION_HANDOFF.md").read_bytes()
        wa_dirty = _run_handoff(r_pass, "--write-auto", "--gpu01-info", "N/A-local-only")
        _expect(wa_dirty.returncode != 0 and "DIRTY_WORKTREE" in wa_dirty.stderr, f"Expected DIRTY_WORKTREE on write-auto: {wa_dirty.stderr}")
        _expect((r_pass / "00_SESSION_HANDOFF.md").read_bytes() == before_bytes, "DIRTY_WORKTREE must NOT overwrite handoff")
        boot_dirty = _run_handoff(r_pass, "--boot")
        _expect(
            boot_dirty.returncode != 0
            and "DIRTY_WORKTREE" in boot_dirty.stderr
            and "NEVER stash, reset, or commit" in boot_dirty.stderr,
            f"Expected explicit DIRTY_WORKTREE non-mutation warning on --boot: {boot_dirty.stderr}",
        )
        # WIP commit restores normal handoff
        _git(r_pass, "add", "uncommitted.py")
        _git(r_pass, "commit", "-m", "wip: save work")
        _expect(_run_handoff(r_pass, "--write-auto", "--gpu01-info", "N/A-local-only").returncode == 0, "WIP commit must allow write-auto")
        _expect(_run_handoff(r_pass, "--lint").returncode == 0, "WIP commit must allow lint")

        # 3. EXPLORATION repo MUST NOT write anchor=pass@... and must reject forged anchor=pass@...
        r_exp = base / "ho_exp"
        _init_repo(r_exp, "feat/exp")
        _expect(_run_handoff(r_exp, "--init", "Demo", "--gpu01-info", "N/A-local-only").returncode == 0, "init exp failed")
        staged = ["AGENTS.md", "01_Demo_Master_Plan.md"]
        if (r_exp / "phases").exists():
            staged.append("phases")
        _git(r_exp, "add", *staged)
        _git(r_exp, "commit", "-m", "exp commit")
        exp_sha = _git(r_exp, "rev-parse", "--short", "HEAD")
        _expect(_run_handoff(r_exp, "--write-auto", "--gpu01-info", "N/A-local-only").returncode == 0, "write-auto exp failed")
        exp_txt = (r_exp / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        _expect("mode=NORMAL" in exp_txt and "anchor=pass@" not in exp_txt, f"EXPLORATION must NOT write anchor=pass@: {exp_txt}")
        # Forge anchor=pass@<exp_sha> in header -> MUST reject
        forged_exp = exp_txt.replace("plan=v1.0", f"plan=v1.0 · anchor=pass@{exp_sha}", 1)
        (r_exp / "00_SESSION_HANDOFF.md").write_text(forged_exp, encoding="utf-8")
        _expect(_run_handoff(r_exp, "--lint").returncode != 0, "Forged anchor=pass@ in EXPLORATION must fail --lint")

        # 4. Failing probe forces mode=STUCK; hand-editing back to NORMAL rejected; valid Ask PI passes STUCK; tamper still fails STUCK
        r_fail = base / "ho_fail"
        _init_repo(r_fail, "feat/fail")
        _expect(_run_handoff(r_fail, "--init", "Demo", "--gpu01-info", "N/A-local-only").returncode == 0, "init fail failed")
        (r_fail / "locked").mkdir()
        (r_fail / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        (r_fail / "contract.json").write_text(
            json.dumps(
                {
                    "claim_id": "C2",
                    "core_e2e_goal": "g",
                    "domain_redlines": ["r"],
                    "locked": True,
                    "frozen_paths": ["contract.json", "locked/eval.py"],
                    "smoke_cmd": fail_cmd,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        _git(r_fail, "add", ".")
        _git(r_fail, "commit", "-m", "anchored failing probe")
        _git(r_fail, "tag", "-a", "baseline/demo/v1", "-m", "v1")

        wa_f = _run_handoff(r_fail, "--write-auto", "--mode", "NORMAL", "--gpu01-info", "N/A-local-only")
        _expect(wa_f.returncode == 0, f"write-auto should succeed while forcing STUCK: {wa_f.stderr}")
        f_txt = (r_fail / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        _expect("mode=STUCK" in f_txt and "anchor=pass@" not in f_txt, f"Failed probe must force mode=STUCK without anchor=pass@:\n{f_txt}")

        # Add valid Ask PI question -> STUCK with BASELINE_PROBE_FAILED passes --lint/--boot
        f_txt_q = f_txt.replace("## Ask PI\n- none", "## Ask PI\n- Smoke probe failed after refactor; should we revert?")
        _expect(f_txt_q != f_txt, f"Expected '## Ask PI\\n- none' in handoff skeleton:\n{f_txt}")
        (r_fail / "00_SESSION_HANDOFF.md").write_text(f_txt_q, encoding="utf-8")
        _expect(_run_handoff(r_fail, "--lint").returncode == 0, "Valid STUCK handoff for BASELINE_PROBE_FAILED must pass --lint")
        _expect(_run_handoff(r_fail, "--boot").returncode == 0, "Valid STUCK handoff for BASELINE_PROBE_FAILED must pass --boot")

        # Hand-editing STUCK -> NORMAL must be rejected
        forged_norm = f_txt_q.replace("mode=STUCK", "mode=NORMAL", 1)
        (r_fail / "00_SESSION_HANDOFF.md").write_text(forged_norm, encoding="utf-8")
        _expect(_run_handoff(r_fail, "--lint").returncode != 0, "Hand-edited STUCK->NORMAL with failing anchor must fail --lint")

        # Tamper-class failure (BASELINE_DRIFT) STILL hard-fails even under valid mode=STUCK!
        (r_fail / "00_SESSION_HANDOFF.md").write_text(f_txt_q, encoding="utf-8")
        (r_fail / "locked" / "eval.py").write_text("SCORE = 999.0\n", encoding="utf-8")
        _git(r_fail, "add", "locked/eval.py")
        _git(r_fail, "commit", "-m", "tamper locked eval")
        _run_handoff(r_fail, "--write-auto", "--mode", "STUCK", "--gpu01-info", "N/A-local-only")
        tamper_lint = _run_handoff(r_fail, "--lint")
        _expect(
            tamper_lint.returncode != 0 and "BASELINE_DRIFT" in tamper_lint.stderr,
            f"Tamper-class BASELINE_DRIFT must STILL hard-fail under STUCK: {tamper_lint.stderr}",
        )


def test_hooks_template_and_rule_templates() -> None:
    hooks = json.loads(HOOKS_TEMPLATE.read_text(encoding="utf-8"))
    rg_cfg = hooks["runtime-guard"]
    _expect(rg_cfg["PreInvocation"][0]["timeout"] == 30, f"PreInvocation timeout must be 30: {rg_cfg}")
    _expect(rg_cfg["PreToolUse"][0]["hooks"][0]["timeout"] == 30, f"PreToolUse timeout must be 30: {rg_cfg}")
    _expect(rg_cfg["PostToolUse"][0]["hooks"][0]["timeout"] == 30, f"PostToolUse timeout must be 30: {rg_cfg}")
    for tpl in (AGENTS_TEMPLATE, GEMINI_TEMPLATE):
        txt = tpl.read_text(encoding="utf-8")
        _expect(len(txt) <= 4000, f"{tpl.name} exceeds 4000 char budget ({len(txt)})")
        _expect("release/*" in txt and "merge --ff-only" in txt, f"{tpl.name} must encode release/* and merge --ff-only rule")


def main() -> int:
    tests = [
        test_protected_paths_shared_fixtures,
        test_ac1_red_light_routing_and_boundaries,
        test_ac2_review_isolation_boundaries,
        test_ac3_protected_branch_allowlist_and_merge_gate,
        test_ac4_anti_verifier_tampering,
        test_ac5_mechanical_handoff_truth_and_anti_forgery,
        test_hooks_template_and_rule_templates,
    ]
    for fn in tests:
        fn()
    print(f"ALL {len(tests)} TRACK 1 V3 ACCEPTANCE TEST GROUPS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
