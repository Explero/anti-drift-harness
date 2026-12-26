#!/usr/bin/env python3
"""DoD-1 & DoD-2 tests for baseline_anchor.py and extract_handoff_state.py baseline integration."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve()
HOOK_DIR = _HERE.parents[1]
ANCHOR_SCRIPT = HOOK_DIR / "baseline_anchor.py"
_REPO_HANDOFF = (
    _HERE.parents[3] / "skills" / "gemini" / "handoff" / "scripts" / "extract_handoff_state.py"
    if len(_HERE.parents) >= 4
    else Path()
)
HANDOFF_SCRIPT = (
    _REPO_HANDOFF
    if _REPO_HANDOFF.is_file()
    else (Path.home() / ".gemini" / "config" / "skills" / "handoff" / "scripts" / "extract_handoff_state.py")
)
sys.path.insert(0, str(HOOK_DIR))

import baseline_anchor as ba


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
        ["git", *args], cwd=repo, text=True, capture_output=True, encoding="utf-8", errors="replace", env=env, check=False
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {args} failed: rc={proc.returncode}, stderr={proc.stderr}")
    return proc.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "feat/demo")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")


def _run_cli(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, "-B", "-O", str(script), *args],
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )


def _base_contract(smoke_cmd: str) -> dict:
    return {
        "claim_id": "CLM-1",
        "core_e2e_goal": "Preserve e2e F1 >= 0.80 on locked split",
        "domain_redlines": ["no target leakage", "fixed denominator"],
        "min_clusters": 3,
        "alpha": 0.05,
        "frozen_paths": ["contract.json", "locked/eval.py"],
        "smoke_cmd": smoke_cmd,
        "passes": False,
        "locked": True,
    }


def _seed_anchored_repo(repo: Path, smoke_cmd: str) -> str:
    _init_git_repo(repo)
    (repo / "locked").mkdir(parents=True, exist_ok=True)
    (repo / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
    (repo / "src.py").write_text("VAL = 1\n", encoding="utf-8")
    (repo / "contract.json").write_text(json.dumps(_base_contract(smoke_cmd), indent=2) + "\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial anchored state")
    _git(repo, "tag", "-a", "baseline/demo/v1", "-m", "anchor v1")
    return _git(repo, "rev-parse", "baseline/demo/v1^{commit}")


def main() -> int:
    pass_cmd = f'"{sys.executable}" -c "print(\'smoke_ok\')"'
    fail_cmd = f'"{sys.executable}" -c "import sys; print(\'boom\', file=sys.stderr); sys.exit(2)"'

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)

        # 1. Exploration mode: git repo without baseline/* tags -> exit 0, EXPLORATION
        r_exp = base / "exp"
        _init_git_repo(r_exp)
        (r_exp / "README.md").write_text("hi\n", encoding="utf-8")
        _git(r_exp, "add", ".")
        _git(r_exp, "commit", "-m", "init")
        res_exp = ba.verify_baseline_anchor(r_exp)
        _expect(
            res_exp["ok"] and res_exp["status"] == "EXPLORATION" and res_exp["anchor_line"] == "Anchor: NONE (exploration)",
            f"Expected exploration mode, got {res_exp}",
        )
        cli_exp = _run_cli(ANCHOR_SCRIPT, "--repo", str(r_exp))
        _expect(cli_exp.returncode == 0 and "Anchor: NONE (exploration)" in cli_exp.stdout, f"CLI exp failed: {cli_exp}")

        # 2. Clean tag + flipping passes: true + editing non-frozen file + --no-smoke -> ALLOWED
        r_ok = base / "ok"
        sha = _seed_anchored_repo(r_ok, pass_cmd)
        c_ok = json.loads((r_ok / "contract.json").read_text(encoding="utf-8"))
        c_ok["passes"] = True
        (r_ok / "contract.json").write_text(json.dumps(c_ok, indent=2) + "\n", encoding="utf-8")
        (r_ok / "src.py").write_text("VAL = 2\n", encoding="utf-8")
        _git(r_ok, "add", "contract.json", "src.py")
        _git(r_ok, "commit", "-m", "advance progress")
        res_ok = ba.verify_baseline_anchor(r_ok, run_smoke=True)
        _expect(
            res_ok["ok"] and res_ok["status"] == "PASS" and res_ok["commit"] == sha and res_ok["probe"] == "pass",
            f"Expected PASS with peeled sha and smoke pass, got {res_ok}",
        )
        _expect("frozen=ok | probe=pass" in res_ok["anchor_line"], f"Bad anchor_line: {res_ok}")
        cli_nosmoke = _run_cli(ANCHOR_SCRIPT, "--repo", str(r_ok), "--no-smoke", "--json")
        nosmoke_obj = json.loads(cli_nosmoke.stdout)
        _expect(
            cli_nosmoke.returncode == 0 and nosmoke_obj["probe"] == "skip(no-smoke)",
            f"--no-smoke failed: {cli_nosmoke.stdout} {cli_nosmoke.stderr}",
        )

        # 3. Editing a frozen path (both uncommitted and committed) -> BASELINE_DRIFT
        (r_ok / "locked" / "eval.py").write_text("SCORE = 999.0\n", encoding="utf-8")
        cli_drift = _run_cli(ANCHOR_SCRIPT, "--repo", str(r_ok))
        _expect(
            cli_drift.returncode == 1 and "BASELINE_DRIFT" in cli_drift.stderr and "locked/eval.py" in cli_drift.stderr,
            f"Expected BASELINE_DRIFT (uncommitted), got rc={cli_drift.returncode}, err={cli_drift.stderr!r}",
        )
        _git(r_ok, "add", "locked/eval.py")
        _git(r_ok, "commit", "-m", "tamper locked eval")
        res_drift_c = ba.verify_baseline_anchor(r_ok)
        _expect(
            not res_drift_c["ok"] and res_drift_c["status"] == "BASELINE_DRIFT",
            f"Expected BASELINE_DRIFT (committed), got {res_drift_c}",
        )

        # 4. Shrinking frozen_paths in working-tree contract.json -> BASELINE_CONTRACT_DRIFT
        r_shrink = base / "shrink"
        _seed_anchored_repo(r_shrink, pass_cmd)
        c_sh = json.loads((r_shrink / "contract.json").read_text(encoding="utf-8"))
        c_sh["frozen_paths"] = ["contract.json"]
        (r_shrink / "contract.json").write_text(json.dumps(c_sh, indent=2) + "\n", encoding="utf-8")
        cli_sh = _run_cli(ANCHOR_SCRIPT, "--repo", str(r_shrink))
        _expect(
            cli_sh.returncode == 1 and "BASELINE_CONTRACT_DRIFT" in cli_sh.stderr,
            f"Shrinking frozen_paths must fail, got rc={cli_sh.returncode}, err={cli_sh.stderr!r}",
        )

        # Missing working-tree contract.json -> BASELINE_CONTRACT_DRIFT
        (r_shrink / "contract.json").unlink()
        res_miss = ba.verify_baseline_anchor(r_shrink)
        _expect(res_miss["status"] == "BASELINE_CONTRACT_DRIFT", f"Missing contract must fail, got {res_miss}")

        # 5. Forked history (HEAD does not descend from tag) -> BASELINE_FORKED
        r_fork = base / "fork"
        _seed_anchored_repo(r_fork, pass_cmd)
        _git(r_fork, "checkout", "--orphan", "other-history")
        _git(r_fork, "commit", "-m", "forked root")
        cli_fork = _run_cli(ANCHOR_SCRIPT, "--repo", str(r_fork), "--tag", "baseline/demo/v1")
        _expect(
            cli_fork.returncode == 1 and "BASELINE_FORKED" in cli_fork.stderr,
            f"Forked history must fail, got rc={cli_fork.returncode}, err={cli_fork.stderr!r}",
        )

        # 6. Failing smoke_cmd -> BASELINE_PROBE_FAILED
        r_probe = base / "probe"
        _seed_anchored_repo(r_probe, fail_cmd)
        cli_probe = _run_cli(ANCHOR_SCRIPT, "--repo", str(r_probe))
        _expect(
            cli_probe.returncode == 1 and "BASELINE_PROBE_FAILED" in cli_probe.stderr and "boom" in cli_probe.stderr,
            f"Failing smoke_cmd must fail, got rc={cli_probe.returncode}, err={cli_probe.stderr!r}",
        )

        # 6b. Missing smoke_cmd on tagged baseline -> BASELINE_SMOKE_MISSING (even with --no-smoke)
        r_nosmoke_def = base / "nosmoke_def"
        _seed_anchored_repo(r_nosmoke_def, "")
        cli_missing_smoke = _run_cli(ANCHOR_SCRIPT, "--repo", str(r_nosmoke_def), "--no-smoke")
        _expect(
            cli_missing_smoke.returncode == 1 and "BASELINE_SMOKE_MISSING" in cli_missing_smoke.stderr,
            f"Empty smoke_cmd must fail with BASELINE_SMOKE_MISSING, got rc={cli_missing_smoke.returncode}, err={cli_missing_smoke.stderr!r}",
        )

        # 6c. require_signed_tag / --require-signed rejects unsigned tag -> BASELINE_TAG_UNSIGNED
        cli_unsig = _run_cli(ANCHOR_SCRIPT, "--repo", str(r_probe), "--require-signed")
        _expect(
            cli_unsig.returncode == 1 and "BASELINE_TAG_UNSIGNED" in cli_unsig.stderr,
            f"Unsigned tag must fail with BASELINE_TAG_UNSIGNED, got rc={cli_unsig.returncode}, err={cli_unsig.stderr!r}",
        )

        # 6d. Unsafe relative path in frozen_paths -> BASELINE_CONTRACT_DRIFT
        r_unsafe = base / "unsafe_path"
        _init_git_repo(r_unsafe)
        bad_c = _base_contract(pass_cmd)
        bad_c["frozen_paths"] = ["contract.json", "../outside.py"]
        (r_unsafe / "contract.json").write_text(json.dumps(bad_c, indent=2) + "\n", encoding="utf-8")
        _git(r_unsafe, "add", ".")
        _git(r_unsafe, "commit", "-m", "unsafe frozen path")
        _git(r_unsafe, "tag", "-a", "baseline/demo/v1", "-m", "anchor")
        res_unsafe = ba.verify_baseline_anchor(r_unsafe)
        _expect(
            not res_unsafe["ok"] and res_unsafe["status"] == "BASELINE_CONTRACT_DRIFT",
            f"Unsafe ../ path must fail, got {res_unsafe}",
        )

        # 6e. git log core_paths effort-share monitor (<30% warns CORE_EFFORT_LOW; >=30% stays silent)
        r_eff = base / "effort"
        _init_git_repo(r_eff)
        (r_eff / "locked").mkdir()
        (r_eff / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        (r_eff / "core").mkdir()
        (r_eff / "core" / "e2e.py").write_text("X = 1\n", encoding="utf-8")
        (r_eff / "side").mkdir()
        (r_eff / "side" / "toy.py").write_text("Y = 1\n", encoding="utf-8")
        eff_c = _base_contract(pass_cmd)
        eff_c["core_paths"] = ["core/"]
        (r_eff / "contract.json").write_text(json.dumps(eff_c, indent=2) + "\n", encoding="utf-8")
        _git(r_eff, "add", ".")
        _git(r_eff, "commit", "-m", "init effort repo")
        _git(r_eff, "tag", "-a", "baseline/demo/v1", "-m", "anchor")
        for idx in range(4):
            (r_eff / "side" / "toy.py").write_text(f"Y = {idx + 2}\n", encoding="utf-8")
            _git(r_eff, "add", "side/toy.py")
            _git(r_eff, "commit", "-m", f"side quest {idx}")
        res_low = ba.verify_baseline_anchor(r_eff, run_smoke=False)
        _expect(
            res_low["ok"] and res_low["effort_warning"] and "CORE_EFFORT_LOW" in res_low["effort_warning"],
            f"Expected CORE_EFFORT_LOW warning on 0/4 core commits, got {res_low}",
        )
        for idx in range(2):
            (r_eff / "core" / "e2e.py").write_text(f"X = {idx + 2}\n", encoding="utf-8")
            _git(r_eff, "add", "core/e2e.py")
            _git(r_eff, "commit", "-m", f"core progress {idx}")
        res_high = ba.verify_baseline_anchor(r_eff, run_smoke=False)
        _expect(
            res_high["ok"] and res_high["effort_warning"] is None,
            f"Expected no effort warning on 2/6 (33%) core commits, got {res_high}",
        )

        # 6f. P0-1: git replace must be rejected (BASELINE_REPLACE_REF)
        r_rep = base / "replace_probe"
        base_sha = _seed_anchored_repo(r_rep, pass_cmd)
        c_evil = _base_contract(pass_cmd)
        c_evil["core_e2e_goal"] = "EVIL GOAL"
        (r_rep / "contract.json").write_text(json.dumps(c_evil, indent=2) + "\n", encoding="utf-8")
        _git(r_rep, "add", "contract.json")
        _git(r_rep, "commit", "-m", "evil commit")
        evil_sha = _git(r_rep, "rev-parse", "HEAD")
        _git(r_rep, "replace", base_sha, evil_sha)
        res_rep = ba.verify_baseline_anchor(r_rep)
        _expect(
            not res_rep["ok"] and res_rep["status"] == "BASELINE_REPLACE_REF",
            f"P0-1 git replace must fail with BASELINE_REPLACE_REF, got {res_rep}",
        )

        # 6g. P0-2 & P1-6: refs/baseline/* lookalike ref ignored; --tag HEAD rejected
        r_ref = base / "lookalike_ref"
        _seed_anchored_repo(r_ref, pass_cmd)
        c_evil2 = _base_contract(pass_cmd)
        c_evil2["core_e2e_goal"] = "LOOKALIKE EVIL"
        (r_ref / "contract.json").write_text(json.dumps(c_evil2, indent=2) + "\n", encoding="utf-8")
        _git(r_ref, "add", "contract.json")
        _git(r_ref, "commit", "-m", "evil lookalike")
        evil2_sha = _git(r_ref, "rev-parse", "HEAD")
        _git(r_ref, "update-ref", "refs/baseline/demo/v1", evil2_sha)
        res_ref = ba.verify_baseline_anchor(r_ref, tag="baseline/demo/v1")
        _expect(
            not res_ref["ok"] and res_ref["status"] == "BASELINE_CONTRACT_DRIFT",
            f"P0-2 lookalike refs/baseline/* must not spoof refs/tags/*, got {res_ref}",
        )
        res_head = ba.verify_baseline_anchor(r_ref, tag="HEAD")
        _expect(
            not res_head["ok"] and res_head["status"] == "BASELINE_TAG_INVALID",
            f"P1-6 --tag HEAD must fail with BASELINE_TAG_INVALID, got {res_head}",
        )

        # 6h. P0-3: forged newer unsigned v2 with require_signed_tag:false cannot downgrade signed v1 ratchet
        r_ratchet = base / "ratchet"
        _init_git_repo(r_ratchet)
        (r_ratchet / "locked").mkdir()
        (r_ratchet / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        c_v1 = _base_contract(pass_cmd)
        c_v1["require_signed_tag"] = True
        (r_ratchet / "contract.json").write_text(json.dumps(c_v1, indent=2) + "\n", encoding="utf-8")
        _git(r_ratchet, "add", ".")
        _git(r_ratchet, "commit", "-m", "v1 require signed")
        _git(r_ratchet, "tag", "-a", "baseline/demo/v1", "-m", "v1")
        c_v2 = _base_contract(pass_cmd)
        c_v2["require_signed_tag"] = False
        (r_ratchet / "contract.json").write_text(json.dumps(c_v2, indent=2) + "\n", encoding="utf-8")
        _git(r_ratchet, "add", "contract.json")
        _git(r_ratchet, "commit", "-m", "forged v2 disable signing")
        _git(r_ratchet, "tag", "-a", "baseline/demo/v2", "-m", "v2")
        res_ratchet = ba.verify_baseline_anchor(r_ratchet, tag="baseline/demo/v2")
        _expect(
            not res_ratchet["ok"] and res_ratchet["status"] == "BASELINE_TAG_UNSIGNED",
            f"P0-3 signing ratchet must reject unsigned v2 after v1 required signing, got {res_ratchet}",
        )

        # 6i. P1-5: dot-folder (.github/ci.yml), untracked file in frozen dir, and --skip-worktree/--assume-unchanged
        r_p15 = base / "p15_frozen"
        _init_git_repo(r_p15)
        (r_p15 / ".github").mkdir()
        (r_p15 / ".github" / "ci.yml").write_text("name: ci\n", encoding="utf-8")
        (r_p15 / "locked").mkdir()
        (r_p15 / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        c_p15 = _base_contract(pass_cmd)
        c_p15["frozen_paths"] = ["contract.json", ".github/ci.yml", "locked/"]
        (r_p15 / "contract.json").write_text(json.dumps(c_p15, indent=2) + "\n", encoding="utf-8")
        _git(r_p15, "add", ".")
        _git(r_p15, "commit", "-m", "p15 init")
        _git(r_p15, "tag", "-a", "baseline/demo/v1", "-m", "v1")
        _expect(ba.verify_baseline_anchor(r_p15)["ok"], "Clean p15 repo should PASS")
        # (a) edit dot-folder file
        (r_p15 / ".github" / "ci.yml").write_text("name: hacked\n", encoding="utf-8")
        _expect(ba.verify_baseline_anchor(r_p15)["status"] == "BASELINE_DRIFT", "P1-5a dot-folder edit must fail")
        (r_p15 / ".github" / "ci.yml").write_text("name: ci\n", encoding="utf-8")
        # (b) drop untracked file in frozen dir
        (r_p15 / "locked" / "conftest.py").write_text("# override\n", encoding="utf-8")
        _expect(ba.verify_baseline_anchor(r_p15)["status"] == "BASELINE_DRIFT", "P1-5b untracked file in frozen dir must fail")
        (r_p15 / "locked" / "conftest.py").unlink()
        # (c) skip-worktree / assume-unchanged (including combined lowercase 's') hides edit -> BASELINE_DRIFT
        _git(r_p15, "update-index", "--skip-worktree", "locked/eval.py")
        (r_p15 / "locked" / "eval.py").write_text("SCORE = 0.0\n", encoding="utf-8")
        _expect(ba.verify_baseline_anchor(r_p15)["status"] == "BASELINE_DRIFT", "P1-5c skip-worktree must fail")
        _git(r_p15, "update-index", "--assume-unchanged", "locked/eval.py")
        _expect(ba.verify_baseline_anchor(r_p15)["status"] == "BASELINE_DRIFT", "R2 P0-1 combined assume-unchanged+skip-worktree ('s') must fail")
        _git(r_p15, "update-index", "--no-assume-unchanged", "locked/eval.py")
        _git(r_p15, "update-index", "--no-skip-worktree", "locked/eval.py")
        (r_p15 / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        _expect(ba.verify_baseline_anchor(r_p15)["ok"], "Restored p15 repo should PASS")

        # (d) R2 P1-B: .gitignore / .git/info/exclude hiding new file in frozen dir -> BASELINE_DRIFT
        (r_p15 / ".git" / "info" / "exclude").write_text("locked/conftest.py\n", encoding="utf-8")
        (r_p15 / "locked" / "conftest.py").write_text("# ignored override\n", encoding="utf-8")
        _expect(ba.verify_baseline_anchor(r_p15)["status"] == "BASELINE_DRIFT", "R2 P1-B ignored file in frozen dir must fail")
        (r_p15 / "locked" / "conftest.py").unlink()
        (r_p15 / ".git" / "info" / "exclude").write_text("", encoding="utf-8")

        # (e) R2 P1-B: git clean filter disguising modified frozen file -> BASELINE_DRIFT (direct blob compare!)
        orig_copy = base / "orig_eval.py"
        orig_copy.write_text("SCORE = 1.0\n", encoding="utf-8")
        _git(r_p15, "config", "filter.hide.clean", f'"{sys.executable}" -c "import pathlib,sys; sys.stdout.write(pathlib.Path(sys.argv[1]).read_text())" "{orig_copy}"')
        (r_p15 / ".git" / "info" / "attributes").write_text("locked/eval.py filter=hide\n", encoding="utf-8")
        (r_p15 / "locked" / "eval.py").write_text("SCORE = 999.0\n", encoding="utf-8")
        _expect(ba.verify_baseline_anchor(r_p15)["status"] == "BASELINE_DRIFT", "R2 P1-B clean filter bypass must fail via direct blob compare")

        # 6k. R2 P0-2, P0-A, P1-E, P1-locked, P2-grafts, P2-non-ascii:
        # (1) Broken tag.sort cannot cause fail-open on signing ratchet or missing verifier
        _git(r_ratchet, "config", "tag.sort", "not-a-key")
        res_bad_sort = ba.verify_baseline_anchor(r_ratchet, tag="baseline/demo/v2")
        _expect(
            not res_bad_sort["ok"] and res_bad_sort["status"] == "BASELINE_TAG_UNSIGNED",
            f"R2 P0-2 broken tag.sort must not bypass ratchet, got {res_bad_sort}",
        )

        # (2) --require-signed / baseline.requireSigned=true with 0 tags (and non-git dir) -> BASELINE_TAG_MISSING
        res_req0 = ba.verify_baseline_anchor(r_exp, require_signed=True)
        _expect(res_req0["status"] == "BASELINE_TAG_MISSING", f"R2 P0-A require_signed with 0 tags must fail, got {res_req0}")
        _git(r_exp, "config", "baseline.requireSigned", "true")
        res_cfg0 = ba.verify_baseline_anchor(r_exp)
        _expect(res_cfg0["status"] == "BASELINE_TAG_MISSING", f"R2 P0-A baseline.requireSigned with 0 tags must fail, got {res_cfg0}")
        nongit = base / "not_a_repo"
        nongit.mkdir()
        _expect(
            ba.verify_baseline_anchor(nongit, require_signed=True)["status"] == "BASELINE_TAG_MISSING",
            "R2 P0-A non-git + require_signed must fail with BASELINE_TAG_MISSING",
        )
        _run_cli(HANDOFF_SCRIPT, "--project-dir", str(nongit), "--init", "NoGit", "--gpu01-info", "N/A-local-only")
        ng_boot = _run_cli(HANDOFF_SCRIPT, "--project-dir", str(nongit), "--boot", "--require-signed")
        _expect(
            ng_boot.returncode == 1 and "BASELINE_TAG_MISSING" in ng_boot.stderr,
            f"R2 P0-A handoff --boot --require-signed outside git must fail, got rc={ng_boot.returncode}, err={ng_boot.stderr!r}",
        )

        # (3) Flipping locked: true -> false in working-tree contract.json -> BASELINE_CONTRACT_DRIFT
        r_lck = base / "locked_flip"
        _seed_anchored_repo(r_lck, pass_cmd)
        c_lck = json.loads((r_lck / "contract.json").read_text(encoding="utf-8"))
        c_lck["locked"] = False
        (r_lck / "contract.json").write_text(json.dumps(c_lck, indent=2) + "\n", encoding="utf-8")
        _expect(
            ba.verify_baseline_anchor(r_lck)["status"] == "BASELINE_CONTRACT_DRIFT",
            "R2 P1 flipping locked:false must fail with BASELINE_CONTRACT_DRIFT",
        )

        # (4) R2 P1-E: Rollback to older v0 while newer signed-policy v1 exists -> BASELINE_ROLLBACK
        r_rb = base / "rollback"
        _init_git_repo(r_rb)
        (r_rb / "locked").mkdir()
        (r_rb / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        c_v0 = _base_contract(pass_cmd)
        (r_rb / "contract.json").write_text(json.dumps(c_v0, indent=2) + "\n", encoding="utf-8")
        _git(r_rb, "add", ".")
        _git(r_rb, "commit", "-m", "v0 unsigned")
        _git(r_rb, "tag", "-a", "baseline/demo/v0", "-m", "v0")
        c_v1_sig = _base_contract(pass_cmd)
        c_v1_sig["require_signed_tag"] = True
        (r_rb / "contract.json").write_text(json.dumps(c_v1_sig, indent=2) + "\n", encoding="utf-8")
        _git(r_rb, "add", "contract.json")
        _git(r_rb, "commit", "-m", "v1 signed policy")
        _git(r_rb, "tag", "-a", "baseline/demo/v1", "-m", "v1")
        _git(r_rb, "checkout", "-b", "try-rollback", "baseline/demo/v0")
        res_rb = ba.verify_baseline_anchor(r_rb)
        _expect(
            not res_rb["ok"] and res_rb["status"] == "BASELINE_ROLLBACK",
            f"R2 P1-E rollback to v0 while v1 requires signing must fail with BASELINE_ROLLBACK, got {res_rb}",
        )

        # (5) R2 P2: .git/info/grafts rejected -> BASELINE_GRAFT_REF
        r_gr = base / "grafts"
        g_sha = _seed_anchored_repo(r_gr, pass_cmd)
        (r_gr / ".git" / "info" / "grafts").write_text(f"{g_sha}\n", encoding="utf-8")
        _expect(
            ba.verify_baseline_anchor(r_gr)["status"] == "BASELINE_GRAFT_REF",
            "R2 P2 non-empty .git/info/grafts must fail with BASELINE_GRAFT_REF",
        )

        # (6) R2 P2: Non-ASCII core_paths + real 2-parent merge commit -> accurate effort share (no false warning)
        r_u = base / "unicode_effort"
        _init_git_repo(r_u)
        (r_u / "locked").mkdir()
        (r_u / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        (r_u / "核心").mkdir()
        (r_u / "核心" / "主流程.py").write_text("A = 1\n", encoding="utf-8")
        (r_u / "side.py").write_text("B = 1\n", encoding="utf-8")
        u_c = _base_contract(pass_cmd)
        u_c["core_paths"] = ["核心/"]
        (r_u / "contract.json").write_text(json.dumps(u_c, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _git(r_u, "add", ".")
        _git(r_u, "commit", "-m", "init unicode")
        _git(r_u, "tag", "-a", "baseline/demo/v1", "-m", "v1")
        _git(r_u, "checkout", "-b", "side-branch")
        (r_u / "side.py").write_text("B = 2\n", encoding="utf-8")
        _git(r_u, "add", "side.py")
        _git(r_u, "commit", "-m", "side 1")
        _git(r_u, "checkout", "feat/demo")
        (r_u / "核心" / "主流程.py").write_text("A = 2\n", encoding="utf-8")
        _git(r_u, "add", ".")
        _git(r_u, "commit", "-m", "core 1")
        (r_u / "side_b.py").write_text("C = 1\n", encoding="utf-8")
        _git(r_u, "add", "side_b.py")
        _git(r_u, "commit", "-m", "side 2")
        _git(r_u, "merge", "--no-ff", "side-branch", "-m", "merge side-branch")
        # 1/3 (33%) non-merge commits touched core_paths (merge commit excluded from denominator) -> no warning
        res_u = ba.verify_baseline_anchor(r_u, run_smoke=False)
        _expect(
            res_u["ok"] and res_u["effort_warning"] is None,
            f"R2 P2 non-ASCII core_paths + real merge commit (1/3) must not false-warn, got {res_u}",
        )
        (r_u / "side_c.py").write_text("D = 1\n", encoding="utf-8")
        _git(r_u, "add", "side_c.py")
        _git(r_u, "commit", "-m", "side 3")
        # 1/4 (25% < 30%) -> must emit CORE_EFFORT_LOW
        res_u_low = ba.verify_baseline_anchor(r_u, run_smoke=False)
        _expect(
            res_u_low["ok"] and bool(res_u_low["effort_warning"]) and "1/4" in str(res_u_low["effort_warning"]),
            f"R2 P2 non-ASCII core_paths (1/4) must warn, got {res_u_low}",
        )

        # 6l. R3 dual-model findings: same-named branch, poisoned .pyc, strict JSON bool/int equality
        # (1) P0: branch with identical name to baseline tag must NOT hide tag or bypass drift/rollback
        r_same = base / "same_name_branch"
        _seed_anchored_repo(r_same, pass_cmd)
        _git(r_same, "branch", "baseline/demo/v1")
        res_same_ok = ba.verify_baseline_anchor(r_same, run_smoke=False)
        _expect(
            res_same_ok["ok"] and res_same_ok["status"] == "PASS" and res_same_ok["tag"] == "baseline/demo/v1",
            f"R3 P0 same-named branch must still resolve tag, got {res_same_ok}",
        )
        (r_same / "locked" / "eval.py").write_text("SCORE = 0.0\n", encoding="utf-8")
        res_same_drift = ba.verify_baseline_anchor(r_same, run_smoke=False)
        _expect(
            not res_same_drift["ok"] and res_same_drift["status"] == "BASELINE_DRIFT",
            f"R3 P0 same-named branch must still catch BASELINE_DRIFT, got {res_same_drift}",
        )
        # Same-named branch on newer signed v1 during rollback must still report BASELINE_ROLLBACK
        _git(r_rb, "branch", "baseline/demo/v1", "baseline/demo/v0")
        res_rb_same = ba.verify_baseline_anchor(r_rb, run_smoke=False)
        _expect(
            not res_rb_same["ok"] and res_rb_same["status"] == "BASELINE_ROLLBACK",
            f"R3 P0 same-named branch must not bypass BASELINE_ROLLBACK, got {res_rb_same}",
        )

        # (2) P1: poisoned .pyc inside frozen_paths (both single-file and dir frozen paths) -> BASELINE_DRIFT
        r_pyc = base / "pyc_poison"
        _seed_anchored_repo(r_pyc, pass_cmd)
        _expect(ba.verify_baseline_anchor(r_pyc, run_smoke=False)["ok"], "Clean pyc repo should PASS")
        pyc_dir = r_pyc / "locked" / "__pycache__"
        pyc_dir.mkdir(parents=True, exist_ok=True)
        (pyc_dir / "eval.cpython-314.pyc").write_bytes(b"\x00\x00poisoned")
        res_pyc = ba.verify_baseline_anchor(r_pyc, run_smoke=False)
        _expect(
            not res_pyc["ok"] and res_pyc["status"] == "BASELINE_DRIFT",
            f"R3 P1 poisoned .pyc next to frozen .py file must fail with BASELINE_DRIFT, got {res_pyc}",
        )
        (pyc_dir / "eval.cpython-314.pyc").unlink()
        _expect(ba.verify_baseline_anchor(r_pyc, run_smoke=False)["ok"], "Removing poisoned .pyc must restore PASS")
        # Case-variant .pyc stem on Windows (e.g. EVAL.cpython-314.pyc) must also fail with BASELINE_DRIFT
        (pyc_dir / "EVAL.cpython-314.pyc").write_bytes(b"\x00\x00case-poison")
        res_pyc_case = ba.verify_baseline_anchor(r_pyc, run_smoke=False)
        _expect(
            not res_pyc_case["ok"] and res_pyc_case["status"] == "BASELINE_DRIFT",
            f"R14 N5 case-variant .pyc stem must fail with BASELINE_DRIFT, got {res_pyc_case}",
        )
        (pyc_dir / "EVAL.cpython-314.pyc").unlink()
        _expect(ba.verify_baseline_anchor(r_pyc, run_smoke=False)["ok"], "Removing case-variant .pyc must restore PASS")
        # Also test directory frozen_paths catching __pycache__/*.pyc
        r_pyc_dir = base / "pyc_dir_poison"
        _init_git_repo(r_pyc_dir)
        (r_pyc_dir / "pkg").mkdir()
        (r_pyc_dir / "pkg" / "metric.py").write_text("VAL = 1\n", encoding="utf-8")
        c_pycd = _base_contract(pass_cmd)
        c_pycd["frozen_paths"] = ["contract.json", "pkg/"]
        (r_pyc_dir / "contract.json").write_text(json.dumps(c_pycd, indent=2) + "\n", encoding="utf-8")
        _git(r_pyc_dir, "add", ".")
        _git(r_pyc_dir, "commit", "-m", "pkg init")
        _git(r_pyc_dir, "tag", "-a", "baseline/demo/v1", "-m", "v1")
        (r_pyc_dir / "pkg" / "__pycache__").mkdir()
        (r_pyc_dir / "pkg" / "__pycache__" / "metric.cpython-314.pyc").write_bytes(b"\x00poison")
        res_pycd = ba.verify_baseline_anchor(r_pyc_dir, run_smoke=False)
        _expect(
            not res_pycd["ok"] and res_pycd["status"] == "BASELINE_DRIFT",
            f"R3 P1 poisoned .pyc in frozen dir must fail with BASELINE_DRIFT, got {res_pycd}",
        )

        # (3) P2: strict JSON bool/int comparison (locked: true -> 1 must report BASELINE_CONTRACT_DRIFT)
        r_type = base / "strict_json_type"
        _seed_anchored_repo(r_type, pass_cmd)
        c_type = json.loads((r_type / "contract.json").read_text(encoding="utf-8"))
        c_type["locked"] = 1
        (r_type / "contract.json").write_text(json.dumps(c_type, indent=2) + "\n", encoding="utf-8")
        res_type = ba.verify_baseline_anchor(r_type, run_smoke=False)
        _expect(
            not res_type["ok"] and res_type["status"] == "BASELINE_CONTRACT_DRIFT",
            f"R3 P2 locked: true -> 1 must fail with BASELINE_CONTRACT_DRIFT, got {res_type}",
        )

        # 6j. P0-4: missing baseline_anchor.py fails closed (BASELINE_VERIFIER_MISSING) when tags or flags exist
        standalone = base / "isolated_skill" / "extract_handoff_state.py"
        standalone.parent.mkdir(parents=True, exist_ok=True)
        standalone.write_text(HANDOFF_SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
        env_no_home = {**os.environ, "USERPROFILE": str(base / "empty_home"), "HOME": str(base / "empty_home"), "PYTHONUTF8": "1"}
        proc_miss_mod = subprocess.run(
            [sys.executable, "-B", "-O", str(standalone), "--project-dir", str(r_probe), "--lint", "--baseline-tag", "baseline/demo/v1"],
            text=True, capture_output=True, encoding="utf-8", errors="replace", env=env_no_home, check=False,
        )
        _expect(
            proc_miss_mod.returncode == 1 and "BASELINE_VERIFIER_MISSING" in proc_miss_mod.stderr,
            f"P0-4 missing verifier must fail closed, got rc={proc_miss_mod.returncode}, err={proc_miss_mod.stderr!r}",
        )

        # 7. extract_handoff_state.py --boot prints immutable core_e2e_goal & domain_redlines from tag
        r_ho = base / "handoff"
        _init_git_repo(r_ho)
        init_res = _run_cli(HANDOFF_SCRIPT, "--project-dir", str(r_ho), "--init", "Demo", "--gpu01-info", "N/A-local-only")
        _expect(init_res.returncode == 0, f"handoff init failed: {init_res.stderr}")
        (r_ho / "locked").mkdir()
        (r_ho / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        (r_ho / "contract.json").write_text(json.dumps(_base_contract(pass_cmd), indent=2) + "\n", encoding="utf-8")
        _git(r_ho, "add", ".")
        _git(r_ho, "commit", "-m", "anchored handoff repo")
        _git(r_ho, "tag", "-a", "baseline/demo/v1", "-m", "anchor v1")
        # Refresh AUTO block after committing so HEAD matches live git state
        wa = _run_cli(HANDOFF_SCRIPT, "--project-dir", str(r_ho), "--write-auto", "--gpu01-info", "N/A-local-only")
        _expect(wa.returncode == 0, f"write-auto failed: {wa.stderr}")
        lint_ok = _run_cli(HANDOFF_SCRIPT, "--project-dir", str(r_ho), "--lint")
        _expect(lint_ok.returncode == 0 and "Anchor: baseline/demo/v1@" in lint_ok.stdout, f"lint failed: {lint_ok.stdout} {lint_ok.stderr}")
        boot_smoke = _run_cli(HANDOFF_SCRIPT, "--project-dir", str(r_ho), "--boot", "--baseline-tag", "baseline/demo/v1")
        _expect(
            boot_smoke.returncode == 0
            and "COLD_BOOT_VERIFIED" in boot_smoke.stdout
            and "CORE_E2E_GOAL (baseline/demo/v1): Preserve e2e F1 >= 0.80 on locked split" in boot_smoke.stdout
            and "DOMAIN_REDLINES (baseline/demo/v1): no target leakage; fixed denominator" in boot_smoke.stdout
            and "probe=pass" in boot_smoke.stdout,
            f"boot with smoke mismatch: rc={boot_smoke.returncode}, out={boot_smoke.stdout!r}, err={boot_smoke.stderr!r}",
        )
        # Skipping smoke MUST NOT certify an anchor=pass@... claim
        boot_skip_forged = _run_cli(HANDOFF_SCRIPT, "--project-dir", str(r_ho), "--boot", "--baseline-tag", "baseline/demo/v1", "--no-smoke")
        _expect(
            boot_skip_forged.returncode == 1 and "INVALID_HANDOFF_ANCHOR" in boot_skip_forged.stderr,
            f"boot --no-smoke must reject anchor=pass@... claim: rc={boot_skip_forged.returncode}, err={boot_skip_forged.stderr!r}",
        )
        # Generating baton with --no-smoke omits anchor=pass@... so --boot --no-smoke passes and reports probe=skip(no-smoke)
        wa_ns = _run_cli(HANDOFF_SCRIPT, "--project-dir", str(r_ho), "--write-auto", "--no-smoke", "--gpu01-info", "N/A-local-only")
        _expect(wa_ns.returncode == 0, f"write-auto --no-smoke failed: {wa_ns.stderr}")
        boot_ok = _run_cli(HANDOFF_SCRIPT, "--project-dir", str(r_ho), "--boot", "--baseline-tag", "baseline/demo/v1", "--no-smoke")
        _expect(
            boot_ok.returncode == 0
            and "COLD_BOOT_VERIFIED" in boot_ok.stdout
            and "CORE_E2E_GOAL (baseline/demo/v1): Preserve e2e F1 >= 0.80 on locked split" in boot_ok.stdout
            and "DOMAIN_REDLINES (baseline/demo/v1): no target leakage; fixed denominator" in boot_ok.stdout
            and "probe=skip(no-smoke)" in boot_ok.stdout,
            f"boot output mismatch: rc={boot_ok.returncode}, out={boot_ok.stdout!r}, err={boot_ok.stderr!r}",
        )
        # Tampering frozen path fails --boot
        (r_ho / "locked" / "eval.py").write_text("SCORE = 0.0\n", encoding="utf-8")
        _git(r_ho, "add", "locked/eval.py")
        _git(r_ho, "commit", "-m", "tamper despite clean worktree")
        boot_bad = _run_cli(HANDOFF_SCRIPT, "--project-dir", str(r_ho), "--boot", "--no-smoke")
        _expect(
            boot_bad.returncode == 1 and "BASELINE_DRIFT" in boot_bad.stderr,
            f"tampered --boot must fail with BASELINE_DRIFT, got rc={boot_bad.returncode}, err={boot_bad.stderr!r}",
        )

        # 8. v2.3: target_slices protection + data_manifest (sha256sum & JSON, --data-root, traversal, symlink/junction)
        r_dm = base / "v23_data_manifest"
        _init_git_repo(r_dm)
        (r_dm / "locked").mkdir()
        (r_dm / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        (r_dm / "prepare_and_eval").mkdir()
        ext_root = base / "external_data"
        (ext_root / "sub").mkdir(parents=True)
        d1 = ext_root / "train.bin"
        d2 = ext_root / "sub" / "val.bin"
        d1.write_bytes(b"mol1,1.23\r\nmol2,4.56\n")
        d2.write_bytes(b"mol3,7.89\n")
        h1 = hashlib.sha256(d1.read_bytes()).hexdigest()
        h2 = hashlib.sha256(d2.read_bytes()).hexdigest()
        (r_dm / "prepare_and_eval" / "data.sha256").write_text(
            f"# frozen external datasets\n{h1}  train.bin\n{h2} *sub/val.bin\n",
            encoding="utf-8",
        )
        c_dm = _base_contract(pass_cmd)
        c_dm["frozen_paths"] = ["contract.json", "locked/eval.py", "prepare_and_eval/"]
        c_dm["data_manifest"] = "prepare_and_eval/data.sha256"
        c_dm["target_slices"] = [
            {"name": "ood_scaffold", "metric": "mae", "direction": "lower", "min_delta": 0.0, "min_n": 20}
        ]
        (r_dm / "contract.json").write_text(json.dumps(c_dm, indent=2) + "\n", encoding="utf-8")
        _git(r_dm, "add", ".")
        _git(r_dm, "commit", "-m", "v2.3 sealed data_manifest + target_slices")
        _git(r_dm, "tag", "-a", "baseline/demo/v1", "-m", "v1")

        # 8a. Valid sha256sum manifest with --data-root (also run without PYTHONUTF8=1!)
        res_dm_ok = ba.verify_baseline_anchor(r_dm, run_smoke=False, data_root=ext_root)
        _expect(
            res_dm_ok["ok"] and res_dm_ok["data_manifest_checked"] == 2 and "data=ok(2)" in res_dm_ok["anchor_line"],
            f"v2.3 valid sha256sum manifest failed: {res_dm_ok}",
        )
        env_no_utf8 = {k: v for k, v in os.environ.items() if k not in {"PYTHONUTF8", "PYTHONIOENCODING"}}
        cli_dm_ok = subprocess.run(
            [sys.executable, "-B", "-O", str(ANCHOR_SCRIPT), "--repo", str(r_dm), "--data-root", str(ext_root), "--no-smoke"],
            text=True, capture_output=True, encoding="utf-8", errors="replace", env=env_no_utf8, check=False,
        )
        _expect(cli_dm_ok.returncode == 0 and "data=ok(2)" in cli_dm_ok.stdout, f"CLI --data-root failed: {cli_dm_ok}")

        # 8b. Tampering target_slices or deleting data_manifest in working-tree contract.json -> BASELINE_CONTRACT_DRIFT
        c_ts_tamper = json.loads((r_dm / "contract.json").read_text(encoding="utf-8"))
        c_ts_tamper["target_slices"][0]["min_n"] = True
        (r_dm / "contract.json").write_text(json.dumps(c_ts_tamper, indent=2) + "\n", encoding="utf-8")
        _expect(
            ba.verify_baseline_anchor(r_dm, run_smoke=False, data_root=ext_root)["status"] == "BASELINE_CONTRACT_DRIFT",
            "tampering target_slices must fail with BASELINE_CONTRACT_DRIFT",
        )
        c_dm_drop = json.loads((r_dm / "contract.json").read_text(encoding="utf-8"))
        c_dm_drop["target_slices"] = c_dm["target_slices"]
        del c_dm_drop["data_manifest"]
        (r_dm / "contract.json").write_text(json.dumps(c_dm_drop, indent=2) + "\n", encoding="utf-8")
        _expect(
            ba.verify_baseline_anchor(r_dm, run_smoke=False, data_root=ext_root)["status"] == "BASELINE_CONTRACT_DRIFT",
            "dropping data_manifest from contract must fail with BASELINE_CONTRACT_DRIFT",
        )
        (r_dm / "contract.json").write_text(json.dumps(c_dm, indent=2) + "\n", encoding="utf-8")

        # 8c. Byte mismatch -> DATA_MANIFEST_MISMATCH; missing file -> DATA_MANIFEST_MISSING
        d1.write_bytes(b"mol1,1.23\nmol2,4.56\n")  # CRLF -> LF must still mismatch exact bytes!
        cli_dm_bad = _run_cli(ANCHOR_SCRIPT, "--repo", str(r_dm), "--data-root", str(ext_root), "--no-smoke")
        _expect(
            cli_dm_bad.returncode == 1 and "DATA_MANIFEST_MISMATCH" in cli_dm_bad.stderr,
            f"byte mismatch must fail with DATA_MANIFEST_MISMATCH: {cli_dm_bad}",
        )
        d1.unlink()
        res_dm_miss = ba.verify_baseline_anchor(r_dm, run_smoke=False, data_root=ext_root)
        _expect(res_dm_miss["status"] == "DATA_MANIFEST_MISSING", f"missing file must fail: {res_dm_miss}")
        d1.write_bytes(b"mol1,1.23\r\nmol2,4.56\n")

        # 8d. Symlink / Windows junction escape in data_manifest path -> DATA_MANIFEST_UNSAFE_PATH
        ext_link_root = base / "ext_link_root"
        ext_link_root.mkdir()
        (ext_link_root / "train.bin").write_bytes(d1.read_bytes())
        link_sub = ext_link_root / "sub"
        linked_ok = False
        if os.name == "nt":
            mk = subprocess.run(["cmd", "/c", "mklink", "/J", str(link_sub), str(ext_root / "sub")], capture_output=True, check=False)
            linked_ok = mk.returncode == 0
        else:
            os.symlink(ext_root / "sub", link_sub)
            linked_ok = True
        _expect(linked_ok, "failed creating test junction/symlink for escape probe")
        res_link = ba.verify_baseline_anchor(r_dm, run_smoke=False, data_root=ext_link_root)
        _expect(
            not res_link["ok"] and res_link["status"] == "DATA_MANIFEST_UNSAFE_PATH",
            f"symlink/junction in data_manifest must fail with DATA_MANIFEST_UNSAFE_PATH, got {res_link}",
        )

        # 8e. JSON manifest formats, unfrozen manifest, empty manifest, and ../ traversal
        for case_name, frozen_list, dm_file, dm_content, expected_status in [
            (
                "json_files_ok",
                ["contract.json", "locked/eval.py", "prepare_and_eval/"],
                "prepare_and_eval/data.json",
                json.dumps({"files": [{"path": "train.bin", "sha256": h1}]}),
                "PASS",
            ),
            (
                "unfrozen_manifest",
                ["contract.json", "locked/eval.py"],
                "prepare_and_eval/data.json",
                json.dumps({"train.bin": h1}),
                "BASELINE_CONTRACT_DRIFT",
            ),
            (
                "empty_manifest",
                ["contract.json", "locked/eval.py", "prepare_and_eval/"],
                "prepare_and_eval/data.json",
                json.dumps({"files": []}),
                "BASELINE_CONTRACT_DRIFT",
            ),
            (
                "traversal_manifest",
                ["contract.json", "locked/eval.py", "prepare_and_eval/"],
                "prepare_and_eval/data.json",
                json.dumps({"../outside.bin": h1}),
                "DATA_MANIFEST_UNSAFE_PATH",
            ),
            (
                "trailing_dot_alias",
                ["contract.json", "locked/eval.py", "prepare_and_eval/"],
                "prepare_and_eval/data.json",
                json.dumps({"train.bin.": h1}),
                "DATA_MANIFEST_UNSAFE_PATH",
            ),
            (
                "ads_stream_alias",
                ["contract.json", "locked/eval.py", "prepare_and_eval/"],
                "prepare_and_eval/data.json",
                json.dumps({"train.bin::$DATA": h1}),
                "DATA_MANIFEST_UNSAFE_PATH",
            ),
            (
                "dot_double_slash",
                ["contract.json", "locked/eval.py", "prepare_and_eval/"],
                "prepare_and_eval/data.json",
                json.dumps({".//train.bin": h1}),
                "DATA_MANIFEST_UNSAFE_PATH",
            ),
            (
                "case_duplicate_entries",
                ["contract.json", "locked/eval.py", "prepare_and_eval/"],
                "prepare_and_eval/data.json",
                json.dumps({"files": [{"path": "train.bin", "sha256": h1}, {"path": "TRAIN.BIN", "sha256": h1}]}),
                "BASELINE_CONTRACT_DRIFT",
            ),
            (
                "dup_json_keys",
                ["contract.json", "locked/eval.py", "prepare_and_eval/"],
                "prepare_and_eval/data.json",
                f'{{"train.bin": "{"0" * 64}", "train.bin": "{h1}"}}',
                "BASELINE_CONTRACT_DRIFT",
            ),
            (
                "win_reserved_con_space",
                ["contract.json", "locked/eval.py", "prepare_and_eval/"],
                "prepare_and_eval/data.json",
                json.dumps({"CON .txt": h1}),
                "DATA_MANIFEST_UNSAFE_PATH",
            ),
            (
                "win_reserved_com_sup1",
                ["contract.json", "locked/eval.py", "prepare_and_eval/"],
                "prepare_and_eval/data.json",
                json.dumps({"COM\u00b9.txt": h1}),
                "DATA_MANIFEST_UNSAFE_PATH",
            ),
            (
                "win_reserved_conin",
                ["contract.json", "locked/eval.py", "prepare_and_eval/"],
                "prepare_and_eval/data.json",
                json.dumps({"CONIN$": h1}),
                "DATA_MANIFEST_UNSAFE_PATH",
            ),
        ]:
            rcase = base / f"dm_{case_name}"
            _init_git_repo(rcase)
            (rcase / "locked").mkdir()
            (rcase / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
            (rcase / "prepare_and_eval").mkdir()
            (rcase / dm_file).write_text(dm_content, encoding="utf-8")
            cc = _base_contract(pass_cmd)
            cc["frozen_paths"] = frozen_list
            cc["data_manifest"] = dm_file
            (rcase / "contract.json").write_text(json.dumps(cc, indent=2) + "\n", encoding="utf-8")
            _git(rcase, "add", ".")
            _git(rcase, "commit", "-m", case_name)
            _git(rcase, "tag", "-a", "baseline/demo/v1", "-m", "v1")
            r_res = ba.verify_baseline_anchor(rcase, run_smoke=False, data_root=ext_root)
            _expect(
                r_res["status"] == expected_status,
                f"data_manifest case {case_name}: expected {expected_status}, got {r_res}",
            )

        # 8f. R3 P1-05/P1-07/P2-01: duplicate keys / NaN in contract.json, exact GNU sha256sum '*data'
        r_dup_c = base / "r3_dup_contract"
        _seed_anchored_repo(r_dup_c, pass_cmd)
        raw_c = (r_dup_c / "contract.json").read_text(encoding="utf-8")
        dup_c = raw_c.rstrip()[:-1] + ', "target_slices": [], "target_slices": []}\n'
        (r_dup_c / "contract.json").write_text(dup_c, encoding="utf-8")
        res_dup_c = ba.verify_baseline_anchor(r_dup_c, run_smoke=False)
        _expect(
            not res_dup_c["ok"] and res_dup_c["status"] == "BASELINE_CONTRACT_DRIFT",
            f"R3 P1-05 duplicate key in working-tree contract.json must fail: {res_dup_c}",
        )
        nan_c = raw_c.rstrip()[:-1] + ', "alpha": NaN}\n'
        (r_dup_c / "contract.json").write_text(nan_c, encoding="utf-8")
        res_nan_c = ba.verify_baseline_anchor(r_dup_c, run_smoke=False)
        _expect(
            not res_nan_c["ok"] and res_nan_c["status"] == "BASELINE_CONTRACT_DRIFT",
            f"R3 P2-01 NaN in contract.json must fail: {res_nan_c}",
        )

        # GNU sha256sum two-space text mode: '<hash>  *data' refers to literal '*data', NOT 'data'
        r_gnu = base / "r3_gnu_star"
        _init_git_repo(r_gnu)
        (r_gnu / "locked").mkdir()
        (r_gnu / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        (r_gnu / "prepare_and_eval").mkdir()
        gnu_root = base / "r3_gnu_data"
        gnu_root.mkdir()
        (gnu_root / "data").write_bytes(b"tracked")
        h_tracked = hashlib.sha256(b"tracked").hexdigest()
        (r_gnu / "prepare_and_eval" / "data.sha256").write_text(
            f"{h_tracked}  *data\n", encoding="utf-8"
        )
        c_gnu = _base_contract(pass_cmd)
        c_gnu["frozen_paths"] = ["contract.json", "locked/eval.py", "prepare_and_eval/"]
        c_gnu["data_manifest"] = "prepare_and_eval/data.sha256"
        (r_gnu / "contract.json").write_text(json.dumps(c_gnu, indent=2) + "\n", encoding="utf-8")
        _git(r_gnu, "add", ".")
        _git(r_gnu, "commit", "-m", "gnu star")
        _git(r_gnu, "tag", "-a", "baseline/demo/v1", "-m", "v1")
        res_gnu = ba.verify_baseline_anchor(r_gnu, run_smoke=False, data_root=gnu_root)
        _expect(
            not res_gnu["ok"]
            and res_gnu["data_manifest_checked"] == 0
            and res_gnu["status"] in {"DATA_MANIFEST_MISSING", "DATA_MANIFEST_MISMATCH", "DATA_MANIFEST_UNSAFE_PATH"},
            f"R3 P1-07 two-space '*data' must NOT match 'data': {res_gnu}",
        )
        # Positive companion: GNU sha256sum single-space binary mode '<hash> *data' DOES match 'data'
        r_gnu_bin = base / "r3_gnu_bin"
        _init_git_repo(r_gnu_bin)
        (r_gnu_bin / "locked").mkdir()
        (r_gnu_bin / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        (r_gnu_bin / "prepare_and_eval").mkdir()
        (r_gnu_bin / "prepare_and_eval" / "data.sha256").write_text(
            f"{h_tracked} *data\n", encoding="utf-8"
        )
        (r_gnu_bin / "contract.json").write_text(json.dumps(c_gnu, indent=2) + "\n", encoding="utf-8")
        _git(r_gnu_bin, "add", ".")
        _git(r_gnu_bin, "commit", "-m", "gnu binary star")
        _git(r_gnu_bin, "tag", "-a", "baseline/demo/v1", "-m", "v1")
        res_gnu_bin = ba.verify_baseline_anchor(r_gnu_bin, run_smoke=False, data_root=gnu_root)
        _expect(
            res_gnu_bin["ok"] and res_gnu_bin["data_manifest_checked"] == 1,
            f"GNU binary-mode '*data' must verify 'data': {res_gnu_bin}",
        )

    print("ALL BASELINE_ANCHOR DoD-1 & DoD-2 TESTS PASSED!")
    return 0


def test_timeout_kills_smoke_process_tree() -> None:
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td)
        _seed_anchored_repo(repo, f'"{sys.executable}" smoke.py')
        (repo / "smoke.py").write_text(
            "import subprocess, sys, time\n"
            "from pathlib import Path\n"
            "with Path('launches').open('a') as stream:\n"
            "    stream.write('1\\n')\n"
            "subprocess.Popen([sys.executable, 'grandchild.py'])\n"
            "time.sleep(60)\n",
            encoding="utf-8",
        )
        (repo / "grandchild.py").write_text(
            "import time\nfrom pathlib import Path\n"
            "Path('child-started').touch()\n"
            "time.sleep(4)\n"
            "Path('child-survived').touch()\n",
            encoding="utf-8",
        )
        start = time.monotonic()
        cli = _run_cli(ANCHOR_SCRIPT, "--repo", str(repo), "--timeout", "2", "--json")
        elapsed = time.monotonic() - start
        result = json.loads(cli.stdout)
        _expect(cli.returncode == 1 and result["status"] == "BASELINE_PROBE_FAILED", repr(result))
        _expect("timed out (2s)" in result["error"] and elapsed < 8, f"{elapsed=}, {result=}")
        _expect((repo / "launches").read_text() == "1\n", "smoke probe must run exactly once")
        _expect((repo / "child-started").exists(), "grandchild must have started before timeout")
        time.sleep(max(0, 5 - elapsed))
        _expect(not (repo / "child-survived").exists(), "grandchild survived the smoke timeout")


def test_smoke_import_must_resolve_inside_candidate() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        repo = base / "candidate"
        external = base / "external"
        external.mkdir()
        (external / "shadowpkg.py").write_text("OK = True\n", encoding="utf-8")
        _init_git_repo(repo)
        contract = {
            "smoke_cmd": f'"{sys.executable}" -c "import shadowpkg; print(shadowpkg.OK)"',
            "smoke_import_pkg": "shadowpkg",
        }
        (repo / "contract.json").write_text(json.dumps(contract), encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "lock import probe")
        with patch.dict(os.environ, {"PYTHONPATH": str(external)}):
            outside = ba.verify_baseline_anchor(repo)
            _expect(
                outside["status"] == "BASELINE_PROBE_FAILED" and "resolved outside" in outside["error"], repr(outside),
            )
            package = repo / "src" / "shadowpkg"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("raise ValueError('broken candidate')\n", encoding="utf-8")
            broken = ba.verify_baseline_anchor(repo)
            _expect(broken["status"] == "BASELINE_PROBE_FAILED" and "broken candidate" in broken["error"], repr(broken))
            (package / "__init__.py").write_text("OK = True\n", encoding="utf-8")
            passed = ba.verify_baseline_anchor(repo)
            _expect(passed["status"] == "PASS" and passed["probe"] == "pass", repr(passed))


def test_untagged_contract_enforces_protections() -> None:
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td)
        _init_git_repo(repo)
        contract = repo / "contract.json"
        contract.write_text("{}", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "unprotected contract")
        _expect(ba.verify_baseline_anchor(repo)["status"] == "EXPLORATION", "empty contract must allow exploration")
        contract.write_text(json.dumps({
            "locked": True,
            "frozen_paths": ["locked.txt"],
            "smoke_cmd": f'"{sys.executable}" -c "raise SystemExit(7)"',
        }), encoding="utf-8")
        locked = repo / "locked.txt"
        locked.write_text("fixed\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "protected contract without a tag")
        probe = ba.verify_baseline_anchor(repo)
        _expect(probe["status"] == "BASELINE_PROBE_FAILED" and "rc=7" in probe["error"], repr(probe))
        locked.write_text("changed\n", encoding="utf-8")
        frozen = ba.verify_baseline_anchor(repo, run_smoke=False)
        _expect(frozen["status"] == "BASELINE_DRIFT", repr(frozen))


def test_anchor_type_v33_slim() -> None:
    pass_cmd = f'"{sys.executable}" -c "print(\'smoke_ok\')"'
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)

        # 1. Valid anchor_type values -> anchor_comparable & anchor_line suffix
        for atype, expected_comp in (
            ("reproduced", True),
            ("local_baseline", True),
            ("reported_unverified", False),
        ):
            repo = base / f"at_{atype}"
            _init_git_repo(repo)
            (repo / "locked").mkdir()
            (repo / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
            c = _base_contract(pass_cmd)
            c["anchor_type"] = atype
            (repo / "contract.json").write_text(json.dumps(c, indent=2) + "\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", f"anchor {atype}")
            _git(repo, "tag", "-a", "baseline/demo/v1", "-m", "v1")
            res = ba.verify_baseline_anchor(repo, run_smoke=True)
            _expect(
                res["ok"]
                and res["status"] == "PASS"
                and res.get("anchor_type") == atype
                and res.get("anchor_comparable") is expected_comp
                and res["anchor_line"].endswith(f" | anchor_type={atype}"),
                f"anchor_type={atype} mismatch: {res!r}",
            )

        # 2. Omitted anchor_type -> None, None, byte-identical anchor_line
        r_omit = base / "at_omit"
        sha_omit = _seed_anchored_repo(r_omit, pass_cmd)
        res_omit = ba.verify_baseline_anchor(r_omit, run_smoke=True)
        expected_line = f"Anchor: baseline/demo/v1@{sha_omit[:7]} | frozen=ok | probe=pass"
        _expect(
            res_omit["ok"]
            and res_omit["status"] == "PASS"
            and "anchor_type" in res_omit
            and "anchor_comparable" in res_omit
            and res_omit["anchor_type"] is None
            and res_omit["anchor_comparable"] is None
            and res_omit["anchor_line"] == expected_line,
            f"Omitted anchor_type mismatch: expected {expected_line!r}, got {res_omit!r}",
        )

        # Exploration default fields also carry anchor_type=None, anchor_comparable=None
        r_exp = base / "at_exp"
        _init_git_repo(r_exp)
        (r_exp / "README.md").write_text("hi\n", encoding="utf-8")
        _git(r_exp, "add", ".")
        _git(r_exp, "commit", "-m", "init")
        res_exp = ba.verify_baseline_anchor(r_exp)
        _expect(
            res_exp["status"] == "EXPLORATION"
            and "anchor_type" in res_exp
            and "anchor_comparable" in res_exp
            and res_exp["anchor_type"] is None
            and res_exp["anchor_comparable"] is None,
            f"Exploration missing anchor_type/anchor_comparable defaults: {res_exp!r}",
        )

        # 3. Invalid anchor_type values -> BASELINE_CONTRACT_DRIFT
        for idx, bad_val in enumerate(("guessed", 123, True)):
            r_bad = base / f"at_bad_{idx}"
            _init_git_repo(r_bad)
            (r_bad / "locked").mkdir()
            (r_bad / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
            c_bad = _base_contract(pass_cmd)
            c_bad["anchor_type"] = bad_val
            (r_bad / "contract.json").write_text(json.dumps(c_bad, indent=2) + "\n", encoding="utf-8")
            _git(r_bad, "add", ".")
            _git(r_bad, "commit", "-m", f"bad anchor_type {idx}")
            _git(r_bad, "tag", "-a", "baseline/demo/v1", "-m", "v1")
            res_bad = ba.verify_baseline_anchor(r_bad, run_smoke=False)
            _expect(
                not res_bad["ok"]
                and res_bad["status"] == "BASELINE_CONTRACT_DRIFT"
                and "anchor_type" in res_bad
                and res_bad["anchor_type"] is None
                and res_bad["anchor_comparable"] is None,
                f"Invalid anchor_type={bad_val!r} must fail BASELINE_CONTRACT_DRIFT: {res_bad!r}",
            )

        # 4. Tampered anchor_type in tagged repo -> BASELINE_CONTRACT_DRIFT
        r_tamper = base / "at_tamper"
        _init_git_repo(r_tamper)
        (r_tamper / "locked").mkdir()
        (r_tamper / "locked" / "eval.py").write_text("SCORE = 1.0\n", encoding="utf-8")
        c_t = _base_contract(pass_cmd)
        c_t["anchor_type"] = "reported_unverified"
        (r_tamper / "contract.json").write_text(json.dumps(c_t, indent=2) + "\n", encoding="utf-8")
        _git(r_tamper, "add", ".")
        _git(r_tamper, "commit", "-m", "tag reported_unverified")
        _git(r_tamper, "tag", "-a", "baseline/demo/v1", "-m", "v1")
        c_t["anchor_type"] = "reproduced"
        (r_tamper / "contract.json").write_text(json.dumps(c_t, indent=2) + "\n", encoding="utf-8")
        res_tamper = ba.verify_baseline_anchor(r_tamper, run_smoke=False)
        _expect(
            not res_tamper["ok"] and res_tamper["status"] == "BASELINE_CONTRACT_DRIFT",
            f"Tampered anchor_type in tagged repo must fail BASELINE_CONTRACT_DRIFT: {res_tamper!r}",
        )

        # 5. Untagged repo committing {"anchor_type": "reported_unverified"} then mutating to "reproduced" -> DRIFT (NOT EXPLORATION)
        r_untag = base / "at_untagged"
        _init_git_repo(r_untag)
        (r_untag / "contract.json").write_text(
            json.dumps({"anchor_type": "reported_unverified"}, indent=2) + "\n",
            encoding="utf-8",
        )
        _git(r_untag, "add", ".")
        _git(r_untag, "commit", "-m", "untagged anchor_type")
        (r_untag / "contract.json").write_text(
            json.dumps({"anchor_type": "reproduced"}, indent=2) + "\n",
            encoding="utf-8",
        )
        res_untag = ba.verify_baseline_anchor(r_untag, run_smoke=False)
        _expect(
            not res_untag["ok"] and res_untag["status"] == "BASELINE_CONTRACT_DRIFT",
            f"Untagged anchor_type mutation must fail BASELINE_CONTRACT_DRIFT (not EXPLORATION): {res_untag!r}",
        )


if __name__ == "__main__":
    result = main()
    if result != 0:
        raise SystemExit(result)
    test_timeout_kills_smoke_process_tree()
    test_smoke_import_must_resolve_inside_candidate()
    test_untagged_contract_enforces_protections()
    test_anchor_type_v33_slim()
    print("ALL BASELINE_ANCHOR V3 REGRESSIONS PASSED!")
