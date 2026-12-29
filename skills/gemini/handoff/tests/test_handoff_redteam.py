#!/usr/bin/env python3
"""Permanent regression test suite covering all 11 red-team bypass cases (F1-F16)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "extract_handoff_state.py"


def run_cli(proj: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--project-dir", str(proj), *args],
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )


def must_succeed(proj: Path, *args: str) -> subprocess.CompletedProcess[str]:
    r = run_cli(proj, *args)
    if r.returncode != 0:
        raise RuntimeError(f"Command {args} failed: rc={r.returncode}, stderr={r.stderr!r}")
    return r


def make_clean_project(tmp: Path, *init_args: str) -> Path:
    proj = tmp / "Proj"
    r = run_cli(proj, "--init", "Demo", "--gpu01-info", "feat/a@76219ff dirty=no", *init_args)
    if r.returncode != 0:
        raise RuntimeError(f"init failed: {r.stderr}")
    return proj


def commit_and_refresh(proj: Path, filename: str) -> None:
    subprocess.run(["git", "add", "--", filename], cwd=proj, check=True)
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
         "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "commit", "-m", "Add claim evidence"],
        cwd=proj, check=True, capture_output=True,
    )
    must_succeed(proj, "--write-auto", "--gpu01-info", "feat/a@76219ff dirty=no")


def assert_fails(proj: Path, flag: str, expected_code: str) -> None:
    r = run_cli(proj, flag)
    if r.returncode == 0 or expected_code not in r.stderr:
        raise RuntimeError(
            f"Expected {flag} to FAIL with '{expected_code}', got rc={r.returncode}, stderr={r.stderr!r}"
        )


def assert_passes(proj: Path, flag: str) -> None:
    r = run_cli(proj, flag)
    if r.returncode != 0:
        raise RuntimeError(f"Expected {flag} to PASS, got rc={r.returncode}, stderr={r.stderr!r}")


def must_replace(text: str, old: str, new: str) -> str:
    if old not in text:
        raise RuntimeError(f"Expected substring not found for replacement: {old!r}")
    out = text.replace(old, new)
    if out == text:
        raise RuntimeError(f"Replacement was a no-op for {old!r}")
    return out


def must_replace_bytes(data: bytes, old: bytes, new: bytes) -> bytes:
    if old not in data:
        raise RuntimeError(f"Expected byte sequence not found for replacement: {old!r}")
    out = data.replace(old, new)
    if out == data:
        raise RuntimeError(f"Byte replacement was a no-op for {old!r}")
    return out


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)

        # Case 0 (Positive): clean init + carry:v1.1 upgrade
        p0 = make_clean_project(base / "c0")
        assert_passes(p0, "--lint")
        assert_passes(p0, "--boot")
        p0_legacy = base / "c0_legacy"
        p0_legacy.mkdir()
        (p0_legacy / "AGENTS.md").write_text("# Legacy fixture\n", encoding="utf-8")
        (p0_legacy / "01_Demo_Master_Plan.md").write_text(
            "plan_version: 1.1\n"
            "- [x] S1 @v1.0 deps=data Clean\n"
            "- [ ] S2 @v1.0 deps=model carry:v1.1 Reuse baseline ckpt\n"
            "- [~] S3 @v1.0 deps=model Old step\n",
            encoding="utf-8",
        )
        must_succeed(p0_legacy, "--write-auto", "--gpu01-info", "feat/a@76219ff dirty=no")
        assert_passes(p0_legacy, "--lint")
        assert_passes(p0_legacy, "--boot")

        # Case 1 (F2): mode=STUCK with empty Ask PI -> MUST FAIL
        p1 = make_clean_project(base / "c1")
        must_succeed(p1, "--write-auto", "--mode", "STUCK", "--gpu01-info", "feat/a@76219ff dirty=no")
        assert_fails(p1, "--lint", "STUCK_WITHOUT_QUESTION")

        # Case 2 (F3): quoted plan_version: "v1.1" must NOT silently fallback to 1.0 -> MUST FAIL
        p2 = make_clean_project(base / "c2")
        (p2 / "01_Demo_Master_Plan.md").write_text(
            'plan_version: "v1.1"\n- [ ] S1 @v1.0 deps=model Old\n', encoding="utf-8"
        )
        assert_fails(p2, "--lint", "PLAN_VERSION_UNPARSEABLE")

        # Case 3 (F4): removing @v tag to hide stale step -> MUST FAIL
        p3 = make_clean_project(base / "c3")
        (p3 / "01_Demo_Master_Plan.md").write_text(
            "plan_version: 1.1\n- [ ] S1 deps=model Untagged old\n- [ ] S2 @v1.1 deps=model New\n",
            encoding="utf-8",
        )
        assert_fails(p3, "--lint", "UNTAGGED_STEP")

        # Case 4 (F5): using '* [ ]' or '- [-]' syntax to hide steps -> MUST FAIL
        p4 = make_clean_project(base / "c4")
        (p4 / "01_Demo_Master_Plan.md").write_text(
            "plan_version: 1.1\n* [ ] S1 @v1.0 deps=model Star bullet\n- [ ] S2 @v1.1 deps=model New\n",
            encoding="utf-8",
        )
        assert_fails(p4, "--lint", "PLAN_CHECKLIST_DRIFT")

        # Case 5 (F6a): '### subheading' or continuation line sneaking opinion into Claims -> MUST FAIL
        p5 = make_clean_project(base / "c5")
        txt = (p5 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        (p5 / "00_SESSION_HANDOFF.md").write_text(
            must_replace(txt, "## Claims\n- none", "## Claims\n- Run ok evidence=gpu01:a.log\n  \u6211\u89c9\u5f97\u53ef\u80fd\u662f\u6cc4\u6f0f"),
            encoding="utf-8",
        )
        assert_fails(p5, "--lint", "POISONED_BATON_OPINION_IN_CLAIMS")

        # Case 6 (F6b): empty 'evidence=' or 'evidence=TODO' -> MUST FAIL
        p6 = make_clean_project(base / "c6")
        txt6 = (p6 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        (p6 / "00_SESSION_HANDOFF.md").write_text(
            must_replace(txt6, "## Claims\n- none", "## Claims\n- Loss dropped evidence=TODO"),
            encoding="utf-8",
        )
        assert_fails(p6, "--lint", "UNVERIFIED_CLAIM")

        # Case 7 (F8): @v1.10 must NOT match plan_version 1.1 -> MUST FAIL
        p7 = make_clean_project(base / "c7")
        (p7 / "01_Demo_Master_Plan.md").write_text(
            "plan_version: 1.1\n- [ ] S1 @v1.10 deps=model Wrong minor\n",
            encoding="utf-8",
        )
        assert_fails(p7, "--lint", "PLAN_CHECKLIST_DRIFT")

        # Case 8 (F9): deps=data,model must be caught on version bump -> MUST FAIL
        p8 = make_clean_project(base / "c8")
        (p8 / "01_Demo_Master_Plan.md").write_text(
            "plan_version: 1.1\n- [x] S1 @v1.0 deps=data,model Multi-dep\n- [ ] S2 @v1.1 deps=model New\n",
            encoding="utf-8",
        )
        assert_fails(p8, "--lint", "PLAN_CHECKLIST_DRIFT")

        # Case 9 (F1a): AGENTS.md edited AFTER handoff -> --boot MUST catch STALE_OR_TAMPERED_AUTO_BLOCK
        p9 = make_clean_project(base / "c9", "--no-git")
        (p9 / "AGENTS.md").write_text("# Tampered after handoff!\n", encoding="utf-8")
        assert_fails(p9, "--boot", "STALE_OR_TAMPERED_AUTO_BLOCK")

        # Case 10 (F1b + F14): Git commit AFTER handoff -> --boot MUST catch stale HEAD, while clean handoff file itself doesn't trigger dirty!
        p10 = make_clean_project(base / "c10", "--no-git")
        subprocess.run(["git", "init", "-b", "main"], cwd=p10, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@t"], cwd=p10, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=p10, check=True)
        staged = ["AGENTS.md", "01_Demo_Master_Plan.md"]
        if (p10 / "phases").exists():
            staged.append("phases")
        subprocess.run(["git", "add", *staged], cwd=p10, check=True)
        subprocess.run(["git", "commit", "-m", "c1"], cwd=p10, check=True, capture_output=True)
        must_succeed(p10, "--write-auto", "--gpu01-info", "feat/a@76219ff dirty=no")
        # Untracked/modified 00_SESSION_HANDOFF.md must NOT flip dirty=yes on --boot!
        assert_passes(p10, "--boot")
        # Now make a new commit AFTER handoff -> --boot MUST catch stale HEAD!
        (p10 / "AGENTS.md").write_text("# Updated\n", encoding="utf-8")
        subprocess.run(["git", "add", "AGENTS.md"], cwd=p10, check=True)
        subprocess.run(["git", "commit", "-m", "c2"], cwd=p10, check=True, capture_output=True)
        assert_fails(p10, "--boot", "STALE_OR_TAMPERED_AUTO_BLOCK")

        # Case 11 (F13): unprobed 'probe-required' gpu01 cell -> MUST FAIL
        p11 = make_clean_project(base / "c11")
        txt11 = (p11 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        (p11 / "00_SESSION_HANDOFF.md").write_text(
            txt11.replace("feat/a@76219ff dirty=no", "probe-required"), encoding="utf-8"
        )
        assert_fails(p11, "--lint", "UNPROBED_GPU01_STATE")

        # Case 12 (Red-Team CRITICAL-2): corrupted <!-- /AUTO --> MUST fail --write-auto and preserve exact original bytes!
        p12 = make_clean_project(base / "c12")
        h12 = p12 / "00_SESSION_HANDOFF.md"
        orig12 = must_replace(
            must_replace(
                h12.read_text(encoding="utf-8"),
                "## Claims\n- none",
                "## Claims\n- Keep me evidence=gpu01:runs/r1/metrics.json",
            ),
            "<!-- /AUTO -->",
            "<!-- /BROKEN -->",
        )
        h12.write_text(orig12, encoding="utf-8")
        r12 = run_cli(p12, "--write-auto", "--gpu01-info", "feat/a@76219ff dirty=no")
        if r12.returncode == 0 or "CORRUPTED_AUTO_BLOCK" not in r12.stderr:
            raise RuntimeError(f"Expected CORRUPTED_AUTO_BLOCK failure, got rc={r12.returncode}, stderr={r12.stderr!r}")
        if h12.read_text(encoding="utf-8") != orig12:
            raise RuntimeError("Corrupted AUTO write-auto mutated original file bytes!")

        # Case 13 (Red-Team CRITICAL-1a): bare remote prefixes 'evidence=gpu01:' and 'evidence=run:' -> MUST FAIL
        for idx, bad_ev in enumerate(["gpu01:", "run:", "gpu01:TODO"], start=1):
            p13 = make_clean_project(base / f"c13_{idx}")
            txt13 = (p13 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
            (p13 / "00_SESSION_HANDOFF.md").write_text(
                must_replace(txt13, "## Claims\n- none", f"## Claims\n- Fake remote evidence={bad_ev}"),
                encoding="utf-8",
            )
            assert_fails(p13, "--lint", "INVALID_REMOTE_EVIDENCE")

        # Case 14 (Red-Team CRITICAL-1b): nonexistent Windows drive path 'Z:\_NO_SUCH_0123.log' (with and without line anchor) -> MUST FAIL
        for idx, bad_win in enumerate([r"Z:\_NO_SUCH_0123.log", r"Z:\_NO_SUCH_0123.log:L10"], start=1):
            p14 = make_clean_project(base / f"c14_{idx}")
            txt14 = (p14 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
            (p14 / "00_SESSION_HANDOFF.md").write_text(
                must_replace(txt14, "## Claims\n- none", f"## Claims\n- Fake drive evidence={bad_win}"),
                encoding="utf-8",
            )
            assert_fails(p14, "--lint", "MISSING_LOCAL_EVIDENCE")

        # Case 15 (Red-Team CRITICAL-1c): free text smuggled between <!-- /AUTO --> and ## Claims -> MUST FAIL
        p15 = make_clean_project(base / "c15")
        txt15 = (p15 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        (p15 / "00_SESSION_HANDOFF.md").write_text(
            must_replace(txt15, "<!-- /AUTO -->\n\n## Claims", "<!-- /AUTO -->\n\nREALITY: src=TODO\n\n## Claims"),
            encoding="utf-8",
        )
        assert_fails(p15, "--lint", "UNEXPECTED_TEXT_BEFORE_CLAIMS")

        # Case 16 (Red-Team MAJOR-5a): 'contest: null' must NOT match TEST_SPEC_RE -> MUST FAIL
        p16 = make_clean_project(base / "c16")
        txt16 = (p16 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        (p16 / "00_SESSION_HANDOFF.md").write_text(
            must_replace(txt16, "## Hypotheses\n- none", "## Hypotheses\n- H1 contest: null"),
            encoding="utf-8",
        )
        assert_fails(p16, "--lint", "UNTESTABLE_HYPOTHESIS")

        # Case 17 (Red-Team MAJOR-5b): mixing English or legacy 'none' with a claim must fail.
        p17 = make_clean_project(base / "c17")
        txt17 = (p17 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        for mixed_none in ("- none", "- \u65e0"):
            (p17 / "00_SESSION_HANDOFF.md").write_text(
                must_replace(
                    txt17,
                    "## Claims\n- none",
                    f"## Claims\n{mixed_none}\n- Real item evidence=gpu01:runs/r1/m.json",
                ),
                encoding="utf-8",
            )
            assert_fails(p17, "--lint", "MIXED_NONE_BULLET")

        # Case 18 (Positive): valid remote evidence + valid local relative, Windows absolute, and spaced file evidence + valid Hypothesis -> MUST PASS
        p18 = make_clean_project(base / "c18")
        abs_agents = str((p18 / "AGENTS.md").resolve())
        spaced_file = p18 / "real file.log"
        spaced_file.write_text("ok\n", encoding="utf-8")
        commit_and_refresh(p18, spaced_file.name)
        txt18 = (p18 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        txt18_claims = must_replace(
            txt18,
            "## Claims\n- none",
            f"## Claims\n- Remote ok evidence=gpu01:runs/r1/metrics.json\n- Local ok evidence=AGENTS.md:L1-L3\n- Abs ok evidence={abs_agents}:L1-L2\n- Space ok evidence={spaced_file.resolve()}",
        )
        (p18 / "00_SESSION_HANDOFF.md").write_text(
            must_replace(
                txt18_claims,
                "## Hypotheses\n- none",
                "## Hypotheses\n- H1 ring strain test: eval_holdout_split",
            ),
            encoding="utf-8",
        )
        assert_passes(p18, "--lint")
        assert_passes(p18, "--boot")

        # Case 19 (Audit P0): duplicate/late/pasted/truncated AUTO corruption MUST fail --write-auto preserving 100% original bytes!
        p19 = make_clean_project(base / "c19")
        h19 = p19 / "00_SESSION_HANDOFF.md"
        base19 = h19.read_text(encoding="utf-8")
        keep19 = must_replace(base19, "## Claims\n- none", "## Claims\n- KEEP evidence=AGENTS.md")
        open19 = base19.splitlines()[1]
        close19 = "<!-- /AUTO -->"
        bad19 = must_replace(keep19, close19, "<!-- /BROKEN -->")
        for label, payload in [
            ("duplicate", must_replace(keep19, open19, open19 + "\n" + open19)),
            ("late", bad19 + close19 + "\n"),
            ("paste", bad19 + base19),
            ("truncated", must_replace(keep19, close19, close19 + ">")),
        ]:
            h19.write_bytes(payload.encode("utf-8"))
            r19 = run_cli(p19, "--write-auto", "--gpu01-info", "feat/a@76219ff dirty=no")
            if r19.returncode == 0 or "CORRUPTED_AUTO_BLOCK" not in r19.stderr:
                raise RuntimeError(f"Case 19 ({label}) expected CORRUPTED_AUTO_BLOCK, got rc={r19.returncode}, stderr={r19.stderr!r}")
            if h19.read_bytes() != payload.encode("utf-8"):
                raise RuntimeError(f"Case 19 ({label}) mutated original bytes!")

        # Case 20 (Audit P1): uppercase remote prefixes, empty anchors, placeholder anchors -> MUST FAIL
        for idx, bad_rem in enumerate(["GPU01:", "RUN:", "gpu01::L12", "gpu01:TBD:L12", "gpu01:   "], start=1):
            p20 = make_clean_project(base / f"c20_{idx}")
            t20 = (p20 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
            (p20 / "00_SESSION_HANDOFF.md").write_text(
                must_replace(t20, "## Claims\n- none", f"## Claims\n- Bad remote evidence={bad_rem}"),
                encoding="utf-8",
            )
            assert_fails(p20, "--lint", "INVALID_REMOTE_EVIDENCE")

        # Case 21 (Audit P1): missing .txt, dir-prefix + missing spaced filename, bare dir 'sub' & '.' -> MUST FAIL
        p21 = make_clean_project(base / "c21")
        (p21 / "sub").mkdir()
        t21 = (p21 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        for bad_loc, exp_code in [
            ("__missing__.txt:L12", "MISSING_LOCAL_EVIDENCE"),
            (str((p21 / "sub absent.log").resolve()), "MISSING_LOCAL_EVIDENCE"),
            ("sub", "MISSING_LOCAL_EVIDENCE"),
            (".", "UNVERIFIED_CLAIM"),
        ]:
            (p21 / "00_SESSION_HANDOFF.md").write_text(
                must_replace(t21, "## Claims\n- none", f"## Claims\n- Missing local evidence={bad_loc}"),
                encoding="utf-8",
            )
            assert_fails(p21, "--lint", exp_code)

        # Case 22 (Audit P1): HTML comment smuggling & hidden H2 inside HTML comment -> MUST FAIL
        p22 = make_clean_project(base / "c22")
        t22 = (p22 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        for body22 in [
            t22.replace("<!-- /AUTO -->", "<!-- /AUTO -->\n<!-- REALITY: fake -->"),
            t22.replace("## Hypotheses", "<!--\n## Hypotheses"),
        ]:
            (p22 / "00_SESSION_HANDOFF.md").write_text(body22, encoding="utf-8")
            assert_fails(p22, "--lint", "FORBIDDEN_HTML_COMMENT_IN_BODY")

        # Case 23 (Audit P1): indented 4th H2 section '  ## REALITY' -> MUST FAIL
        p23 = make_clean_project(base / "c23")
        t23 = (p23 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        (p23 / "00_SESSION_HANDOFF.md").write_text(t23 + "\n  ## REALITY\n  fake\n", encoding="utf-8")
        assert_fails(p23, "--lint", "BAD_SECTIONS")

        # Case 24 (Audit P1): --max-lines > 50 override MUST FAIL hard cap
        p24 = make_clean_project(base / "c24")
        r24 = run_cli(p24, "--lint", "--max-lines", "51")
        if r24.returncode == 0 or "INVALID_MAX_LINES" not in r24.stderr:
            raise RuntimeError(f"Case 24 expected INVALID_MAX_LINES, got rc={r24.returncode}, stderr={r24.stderr!r}")

        # Case 25 (Audit edge): 'test: null.' & 'contest: holdout' -> MUST FAIL
        p25 = make_clean_project(base / "c25")
        t25 = (p25 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        for bad_spec in ["test: null.", "contest: holdout"]:
            (p25 / "00_SESSION_HANDOFF.md").write_text(
                must_replace(t25, "## Hypotheses\n- none", f"## Hypotheses\n- H1 {bad_spec}"),
                encoding="utf-8",
            )
            assert_fails(p25, "--lint", "UNTESTABLE_HYPOTHESIS")

        # Case 26 (Audit R2 P0): displaced closing marker swallowing bullet/setext/tab heading -> CORRUPTED_AUTO_BLOCK & 0 bytes changed
        p26 = make_clean_project(base / "c26")
        h26 = p26 / "00_SESSION_HANDOFF.md"
        b26 = h26.read_text(encoding="utf-8")
        cl26 = "<!-- /AUTO -->"
        for label, payload in [
            ("latebullet", must_replace(b26, cl26, "- KEEP evidence=AGENTS.md\n" + cl26)),
            ("latesetext", must_replace(b26, cl26, "Claims\n------\n- KEEP evidence=AGENTS.md\n" + cl26)),
            ("latetab", must_replace(b26, cl26, "\t## Claims\n- KEEP evidence=AGENTS.md\n" + cl26)),
        ]:
            raw26 = payload.encode("utf-8")
            h26.write_bytes(raw26)
            r26 = run_cli(p26, "--write-auto", "--gpu01-info", "feat/a@76219ff dirty=no")
            if r26.returncode == 0 or "CORRUPTED_AUTO_BLOCK" not in r26.stderr:
                raise RuntimeError(f"Case 26 ({label}) expected CORRUPTED_AUTO_BLOCK, got rc={r26.returncode}, stderr={r26.stderr!r}")
            if h26.read_bytes() != raw26:
                raise RuntimeError(f"Case 26 ({label}) mutated original bytes!")

        # Case 27 (Audit R2 P1): remote punctuation/quoted placeholders -> INVALID_REMOTE_EVIDENCE
        for idx, bad_r in enumerate(["gpu01:...", "RUN:?", "CLUSTER:...:L12", 'gpu01:"TBD"'], start=1):
            p27 = make_clean_project(base / f"c27_{idx}")
            t27 = (p27 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
            (p27 / "00_SESSION_HANDOFF.md").write_text(
                must_replace(t27, "## Claims\n- none", f"## Claims\n- Bad rem evidence={bad_r}"),
                encoding="utf-8",
            )
            assert_fails(p27, "--lint", "INVALID_REMOTE_EVIDENCE")

        # Case 28 (Audit R2 P1): Setext/nested H2/nested fence/nested bullet/H2 suffix/HTML tag -> MUST FAIL
        p28 = make_clean_project(base / "c28")
        t28 = (p28 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        for bad_body, code in [
            (must_replace(t28, "## Ask PI\n- none", "## Ask PI\n- REALITY\n  -------\n  fake"), "INVALID_LINE_IN_ASK_PI"),
            (must_replace(t28, "## Ask PI\n- none", "## Ask PI\n- Q?\n    ## REALITY\n    fake"), "INVALID_LINE_IN_ASK_PI"),
            (must_replace(t28, "## Ask PI\n- none", "## Ask PI\n- Q?\n    ```\n    fake\n    ```"), "INVALID_LINE_IN_ASK_PI"),
            (must_replace(t28, "## Claims\n- none", "## Claims\n- Root evidence=run:r1\n  - nested no ev"), "NESTED_LIST_FORBIDDEN_IN_CLAIMS"),
            (must_replace(t28, "## Claims", "## Claims###"), "BAD_SECTIONS"),
            (must_replace(t28, "## Claims\n- none", "## Claims\n- OK evidence=gpu01:r\n  <script>"), "FORBIDDEN_HTML_IN_BODY"),
        ]:
            (p28 / "00_SESSION_HANDOFF.md").write_text(bad_body, encoding="utf-8")
            assert_fails(p28, "--lint", code)

        # Case 29 (Audit R2 P1): invalid plan_version must reject --write-auto without bricking handoff
        p29 = make_clean_project(base / "c29")
        h29 = p29 / "00_SESSION_HANDOFF.md"
        orig29 = h29.read_bytes()
        plan29 = p29 / "01_Demo_Master_Plan.md"
        saved_plan29 = plan29.read_bytes()
        plan29.write_bytes(must_replace_bytes(saved_plan29, b"plan_version: 1.0", b'plan_version: "1.0"'))
        r29 = run_cli(p29, "--write-auto", "--gpu01-info", "feat/a@76219ff dirty=no")
        if r29.returncode == 0 or "INVALID_PLAN_VERSION" not in r29.stderr:
            raise RuntimeError(f"Case 29 expected INVALID_PLAN_VERSION, got rc={r29.returncode}, stderr={r29.stderr!r}")
        if h29.read_bytes() != orig29:
            raise RuntimeError("Case 29 mutated handoff bytes on invalid plan_version!")
        plan29.write_bytes(saved_plan29)
        must_succeed(p29, "--write-auto", "--gpu01-info", "feat/a@76219ff dirty=no")

        # Case 30 (Positive R2): quoted path + external line anchor, wrapped prose after local evidence, BOM & LF/CRLF preservation -> MUST PASS
        p30 = make_clean_project(base / "c30")
        (p30 / "real file.log").write_bytes(b"ok\nline2\n")
        commit_and_refresh(p30, "real file.log")
        h30 = p30 / "00_SESSION_HANDOFF.md"
        t30 = must_replace(
            h30.read_bytes().decode("utf-8"),
            "## Claims\n- none",
            '## Claims\n- Quoted anchor evidence="real file.log":L1-L2\n- Wrapped local evidence=AGENTS.md\n  confirmed by second run',
        )
        for has_bom, eol in [(False, "\n"), (True, "\r\n")]:
            raw30 = (b"\xef\xbb\xbf" if has_bom else b"") + t30.replace("\n", eol).encode("utf-8")
            h30.write_bytes(raw30)
            assert_passes(p30, "--lint")
            assert_passes(p30, "--boot")
            must_succeed(p30, "--write-auto", "--gpu01-info", "feat/a@76219ff dirty=no")
            after30 = h30.read_bytes()
            if after30.startswith(b"\xef\xbb\xbf") != has_bom:
                raise RuntimeError(f"Case 30 BOM preservation failed (expected {has_bom})")
            if (b"\r\n" in after30) != (eol == "\r\n"):
                raise RuntimeError(f"Case 30 EOL preservation failed (expected {eol!r})")

        # Case 31 (Audit R3 P1): non-UTF-8 byte in Claims tail preserved bit-for-bit on --write-auto
        p31 = make_clean_project(base / "c31")
        h31 = p31 / "00_SESSION_HANDOFF.md"
        b31 = must_replace_bytes(h31.read_bytes(), b"## Claims\n- none", b"## Claims\n- Caf\xe9 evidence=AGENTS.md")
        h31.write_bytes(b31)
        tail_before31 = b31.split(b"<!-- /AUTO -->", 1)[1]
        must_succeed(p31, "--write-auto", "--gpu01-info", "feat/a@76219ff dirty=no")
        tail_after31 = h31.read_bytes().split(b"<!-- /AUTO -->", 1)[1]
        if tail_before31 != tail_after31:
            raise RuntimeError(f"Case 31 mutated non-UTF-8 tail bytes: {len(tail_before31)} -> {len(tail_after31)}")

        # Case 32 (Audit R3 P1): bare nested '-' marker on its own line -> NESTED_LIST_FORBIDDEN_IN_CLAIMS
        p32 = make_clean_project(base / "c32")
        t32 = (p32 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        (p32 / "00_SESSION_HANDOFF.md").write_text(
            must_replace(t32, "## Claims\n- none", "## Claims\n- Root evidence=AGENTS.md\n  -\n    sneaky"),
            encoding="utf-8",
        )
        assert_fails(p32, "--lint", "NESTED_LIST_FORBIDDEN_IN_CLAIMS")

        # Case 33 (Audit R3 P1): quoted anchored remote placeholder 'gpu01:"TBD:L12"' -> INVALID_REMOTE_EVIDENCE
        p33 = make_clean_project(base / "c33")
        t33 = (p33 / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        (p33 / "00_SESSION_HANDOFF.md").write_text(
            must_replace(t33, "## Claims\n- none", '## Claims\n- Sneaky evidence=gpu01:"TBD:L12"'),
            encoding="utf-8",
        )
        assert_fails(p33, "--lint", "INVALID_REMOTE_EVIDENCE")

        # Case 34 (V2 Net-Zero Anti-Bloat Gate): enforce slim template map ceilings + negative bloat fixture
        repo_root = Path(__file__).resolve().parents[4]
        doc_budgets = {
            repo_root / "rules" / "GEMINI.template.md": 4000,
            repo_root / "rules" / "AGENTS.template.md": 4000,
        }

        def check_doc_budgets(mapping: dict[Path, int]) -> None:
            for doc_path, ceiling in mapping.items():
                if not doc_path.is_file():
                    raise RuntimeError(f"MISSING_DOC_BUDGET_TARGET: {doc_path} does not exist")
                actual = len(doc_path.read_text(encoding="utf-8"))
                if actual > ceiling:
                    raise RuntimeError(
                        f"DOC_BUDGET_EXCEEDED: {doc_path} has {actual} chars > ceiling {ceiling}"
                    )

        check_doc_budgets(doc_budgets)
        bloated = base / "bloated_SOP.md"
        bloated.write_text("x" * 101, encoding="utf-8")
        caught_bloat = False
        try:
            check_doc_budgets({bloated: 100})
        except RuntimeError as exc:
            caught_bloat = "DOC_BUDGET_EXCEEDED" in str(exc)
        if not caught_bloat:
            raise RuntimeError("Expected check_doc_budgets to fail with DOC_BUDGET_EXCEEDED on bloated doc")
        caught_missing = False
        try:
            check_doc_budgets({base / "missing_SOP.md": 100})
        except RuntimeError as exc:
            caught_missing = "MISSING_DOC_BUDGET_TARGET" in str(exc)
        if not caught_missing:
            raise RuntimeError("Expected check_doc_budgets to fail with MISSING_DOC_BUDGET_TARGET")

    print("ALL 35 RED-TEAM CASES (5 POSITIVE + 30 NEGATIVE BYPASS PROBES) PASSED!")
    return 0


def test_handoff_redteam() -> None:
    if main() != 0:
        raise RuntimeError("handoff red-team regressions failed")


if __name__ == "__main__":
    raise SystemExit(main())
