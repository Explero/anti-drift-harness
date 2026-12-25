#!/usr/bin/env python3
"""Universal Antigravity runtime guard (stdlib-only, zero exp-kit coupling).

Enforces 4 runtime invariants across scientific & software projects:
1. Two-tier context watermark handoff (PreInvocation yellow warning + PreToolUse red brake).
2. Worktree isolation for writers and reviewers and verification of protected branch merges.
3. Per-repo single-writer lock for concurrent write delegates (PreToolUse + PostToolUse).
4. Tamper protection for locked contract.json files (write_file/edit_file/run_command).

Antigravity hooks.json contract:
- Always exit 0; PreToolUse blocks ONLY via stdout {"decision": "deny", "reason": "..."}.
- PreInvocation emits strict PreInvocationHookResult JSON (injectSteps / terminationBehavior).
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

YELLOW_BYTES = 600 * 1024
YELLOW_DELEGATES = 15
YELLOW_STEPS = 120
YELLOW_COMPACTIONS = 1
RED_BYTES = int(1.5 * 1024 * 1024)
RED_DELEGATES = 30
LOCK_TTL_SECONDS = int(os.environ.get("RUNTIME_GUARD_LOCK_TTL", "1500"))
MAX_RED_REVIEWS = 1
MAX_REVIEW_ROUNDS = 3
MAX_WORKTREES = 8
MAX_PRUNABLE_WORKTREES = 3

READONLY_ROLES = frozenset({"research", "review"})
MAIN_BRANCHES = frozenset({"main", "master"})
GIT_READONLY = frozenset({
    "status", "diff", "diff-tree", "show", "show-ref", "log", "rev-parse", "rev-list",
    "ls-files", "ls-tree", "cat-file", "for-each-ref", "verify-tag", "merge-base",
    "check-ignore", "describe", "shortlog", "blame",
})
GIT_CLEANUP = frozenset({"merge", "rebase", "cherry-pick", "revert", "am"})
GIT_MERGE_PREFIX = (
    r'''git(?:\.exe)?(?:[ \t]+-C[ \t]+(?:"[^"$`%!\r\n]+"|'[^'%!\r\n]+'|[^\s"'$`%!;&|<>]+))?'''
    r"[ \t]+merge[ \t]+"
)
GIT_MERGE_RE = re.compile(GIT_MERGE_PREFIX + r"--ff-only[ \t]+([0-9a-fA-F]{40})", re.IGNORECASE)
GIT_OVERRIDE_MERGE_RE = re.compile(
    GIT_MERGE_PREFIX + r"(?:(?:--ff-only|--no-ff|--squash)[ \t]+)?([0-9a-fA-F]{40})", re.IGNORECASE,
)
GIT_MENTION_RE = re.compile(r"(?<![\w.-])git(?:\.exe)?(?![\w.-])", re.IGNORECASE)
SCRATCH_ENV = "6742c81f-a9d4-4b4f-a793-2eed3bc75ff3"
TASK_PATH_RE = re.compile(r'''(?:"([^"\r\n]+)"|'([^'\r\n]+)'|`([^`\r\n]+)`|([^\s"'\x60<>(){}\[\],;]+))''')
ABS_TASK_PATH_RE = re.compile(r'''(?<!\S)(?:[a-zA-Z]:[\\/]|\\\\|/|\.\.?[\\/])[^"'\x60<>\r\n;]{1,512}''')
GUARD_TEMP_PREFIX = "runtime-guard-merge-"
PROTECTED_CONTRACT_KEYS = frozenset(
    {
        "claim_id",
        "core_e2e_goal",
        "domain_redlines",
        "min_clusters",
        "alpha",
        "target_slices",
        "data_manifest",
        "ablation_policy",
    }
)
GIT_VALUE_OPTS = frozenset(
    {"-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix"}
)
SHELL_WRAPPERS = frozenset({"cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe", "sh", "bash"})
DELEGATE_DONE_RE = re.compile(
    r"Delegated task\s+\S+(?:\s+\(([^)\n]+)\))?\s+\[(completed|failed|cancelled|canceled|stopped|error)\]",
    re.IGNORECASE,
)
CONTRACT_READONLY_CMDS = frozenset(
    {
        "cat",
        "type",
        "head",
        "tail",
        "get-content",
        "gc",
        "select-string",
        "grep",
        "rg",
        "findstr",
        "less",
        "more",
        "ls",
        "dir",
        "gci",
        "get-childitem",
        "test-path",
        "get-filehash",
        "sha256sum",
        "wc",
        "stat",
    }
)
CHDIR_CMDS = frozenset({"cd", "chdir", "set-location", "sl", "pushd", "push-location"})
CONTRACT_GIT_MUTATE_SUBCMDS = frozenset(
    {"checkout", "restore", "apply", "am", "stash", "checkout-index", "read-tree", "reset", "rm", "mv", "bundle", "archive"}
)
CONTRACT_OUTPUT_LONG_FLAGS = frozenset(
    {
        "--output",
        "--output-file",
        "--junitxml",
        "--junit-xml",
        "--report-log",
        "--log-file",
        "--debug",
        "--override-ini",
        "--resultlog",
        "--basetemp",
    }
)
GIT_INTERNAL_RE = re.compile(r"(?:^|[\s\"'=/\\])\.git\.?(?=[\\/\s\"']|$)", re.IGNORECASE)
GIT_INTERNAL_INDIRECT_RE = re.compile(
    r"(?:--absolute-git-dir|--git-dir|--git-common-dir|--git-path|refs[/\\]tags[/\\]baseline|refs[/\\]replace|info[/\\]grafts|packed-refs"
    r"|(?:^|[\s\"'=/\\$])\.gitconfig(?=[\\/\s\"']|$)|\.config[/\\]git[/\\]config(?=[\\/\s\"']|$))",
    re.IGNORECASE,
)
DANGEROUS_GIT_CONFIG_PREFIXES = (
    "alias.",
    "filter.",
    "include.",
    "includeif.",
    "core.hookspath",
    "core.excludesfile",
    "core.attributesfile",
    "core.fsmonitor",
    "core.worktree",
    "fetch.prune",
    "gpg.",
    "baseline.",
    "tag.",
)
DANGEROUS_REMOTE_CONFIG_RE = re.compile(
    r"^remote\.[^=\s]+\.(?:fetch|push|tagopt|prune|prunetags|mirror)(?:=|\s|$)",
    re.IGNORECASE,
)
GIT_CONFIG_VALUE_OPTS = frozenset({"-f", "--file", "--blob", "--type", "--default", "--comment", "--value"})
GIT_CONFIG_RO_FLAGS = frozenset({"-l", "--list", "--get", "--get-all", "--get-regexp", "--get-urlmatch"})
GIT_CONFIG_MUT_SUBCMDS = frozenset({"set", "unset", "rename-section", "remove-section", "edit"})


def _parse_git_config_action(rest: list[str]) -> tuple[bool, bool, bool, list[str]]:
    """Return (is_readonly, has_sec_mut, has_edit, positional_args) without being tricked by option values."""
    has_ro_flag = False
    has_mut_flag = False
    has_sec_mut = False
    has_edit = False
    ro_subcmd = False
    seen_subcmd = False
    pos: list[str] = []
    after_dd = False
    j = 0
    while j < len(rest):
        t = rest[j]
        low = t.lower()
        if after_dd:
            pos.append(t)
            j += 1
            continue
        if t == "--":
            after_dd = True
            j += 1
            continue
        if not t.startswith("-"):
            if not seen_subcmd and not pos and not has_ro_flag and not has_mut_flag:
                if low in {"get", "list"}:
                    ro_subcmd = True
                    seen_subcmd = True
                    j += 1
                    continue
                if low in GIT_CONFIG_MUT_SUBCMDS:
                    has_mut_flag = True
                    seen_subcmd = True
                    if low in {"remove-section", "rename-section"}:
                        has_sec_mut = True
                    elif low == "edit":
                        has_edit = True
                    j += 1
                    continue
            pos.append(t)
            j += 1
            continue
        opt_name = low.split("=", 1)[0]
        if (
            opt_name in GIT_CONFIG_VALUE_OPTS
            or _matches_git_long_opt(t, "--comment", "--co")
            or _matches_git_long_opt(t, "--file", "--fil")
            or _matches_git_long_opt(t, "--value", "--val")
        ):
            if _matches_git_long_opt(t, "--comment", "--co"):
                has_mut_flag = True
            if "=" not in t and j + 1 < len(rest):
                j += 2
            else:
                j += 1
            continue
        if _matches_git_long_opt(t, "--remove-section", "--rem") or _matches_git_long_opt(t, "--rename-section", "--ren"):
            has_mut_flag = True
            has_sec_mut = True
        elif t == "-e" or _matches_git_long_opt(t, "--edit", "--e"):
            has_mut_flag = True
            has_edit = True
        elif (
            _matches_git_long_opt(t, "--add", "--ad")
            or _matches_git_long_opt(t, "--replace-all", "--rep")
            or _matches_git_long_opt(t, "--unset-all", "--unset-")
            or _matches_git_long_opt(t, "--unset", "--un")
        ):
            has_mut_flag = True
        elif opt_name in GIT_CONFIG_RO_FLAGS and not pos and not has_mut_flag:
            has_ro_flag = True
        j += 1
    is_ro = (ro_subcmd or has_ro_flag) and not has_mut_flag
    return is_ro, has_sec_mut, has_edit, pos
GIT_CONFIG_ENV_VARS = (
    "git_config_parameters",
    "git_config_count",
    "git_config_key_",
    "git_config_global",
    "git_config_system",
)
GIT_TAG_VALUE_OPTS = frozenset(
    {"-m", "--message", "-F", "--file", "-u", "--local-user", "--sort", "--format", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at"}
)
TERMINAL_WAIT_STATUSES = frozenset({"completed", "failed", "cancelled", "canceled", "error", "done", "succeeded"})


@contextmanager
def _file_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as fh:
        if fh.tell() == 0:
            fh.write(b"0")
            fh.flush()
        deadline = time.monotonic() + 2.0
        while True:
            try:
                if os.name == "nt":
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("runtime_guard lock timed out")
                time.sleep(0.02)
        try:
            yield
        finally:
            if os.name == "nt":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _read_json(path: Path, default: dict) -> dict:
    if not path.is_file():
        return dict(default)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else dict(default)
    except (OSError, ValueError):
        return dict(default)


def _write_json_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for attempt in range(4):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 3:
                raise
            time.sleep(0.02)


def _state_dir(payload: dict) -> Path:
    override = os.environ.get("RUNTIME_GUARD_STATE_DIR")
    if override:
        return Path(override)
    art = payload.get("artifactDirectoryPath")
    return (Path(art) / "scratch") if art else (Path(__file__).resolve().parent / ".state")


def _global_lock_file() -> Path:
    override = os.environ.get("RUNTIME_GUARD_STATE_DIR")
    return (Path(override) if override else Path(__file__).resolve().parent) / ".writer_locks.json"


def _extract_tool(tool_name: str, tool_args: dict) -> tuple[str, dict]:
    args = tool_args if isinstance(tool_args, dict) else {}
    if tool_name == "call_mcp_tool":
        tname = str(args.get("ToolName") or "")
        targs = args.get("Arguments") if isinstance(args.get("Arguments"), dict) else {}
        if tname == "tool_call":
            inner_args = targs.get("arguments")
            return str(targs.get("name") or ""), inner_args if isinstance(inner_args, dict) else {}
        return tname, targs
    if tool_name.startswith("mcp_t3-code_"):
        return tool_name[len("mcp_t3-code_") :], args
    return tool_name, args


def _scan_transcript(transcript_path: str | None, state_file: Path, conv_id: str) -> dict:
    empty = {"bytes": 0, "delegates": 0, "compactions": 0, "completed": []}
    if not transcript_path:
        return empty
    tp = Path(transcript_path)
    try:
        st = tp.stat()
    except OSError:
        return empty
    state = _read_json(state_file, {})
    cache = state.get("transcript_cache", {}).get(conv_id)
    if (
        isinstance(cache, dict)
        and cache.get("size") == st.st_size
        and cache.get("mtime_ns") == st.st_mtime_ns
    ):
        return {
            "bytes": st.st_size,
            "delegates": int(cache.get("delegates", 0)),
            "compactions": int(cache.get("compactions", 0)),
            "completed": list(cache.get("completed", [])),
        }

    delegates, compactions, completed = 0, 0, []
    try:
        with tp.open("r", encoding="utf-8-sig", errors="replace") as fh:
            for line in fh:
                if not any(
                    k in line
                    for k in ("PLANNER_RESPONSE", "CHECKPOINT", "CONTEXT_SUMMARY", "Delegated task ")
                ):
                    continue
                try:
                    obj = json.loads(line.lstrip("\ufeff"))
                except ValueError:
                    continue
                step_type = str(obj.get("type") or "")
                if step_type == "PLANNER_RESPONSE":
                    for tc in obj.get("tool_calls") or obj.get("toolCalls") or []:
                        if isinstance(tc, dict):
                            ename, _ = _extract_tool(str(tc.get("name") or ""), tc.get("args") or {})
                            if ename == "delegate_task":
                                delegates += 1
                elif step_type == "CONTEXT_SUMMARY" or (
                    step_type == "CHECKPOINT"
                    and str(obj.get("source") or "").upper() == "SYSTEM"
                    and "compaction" in str(obj.get("content") or "").lower()
                ):
                    compactions += 1
                if step_type in ("USER_INPUT", "SYSTEM_MESSAGE"):
                    content = str(obj.get("content") or "")
                    for m in DELEGATE_DONE_RE.finditer(content):
                        completed.append(
                            {"step_index": int(obj.get("step_index") or 0), "title": (m.group(1) or "").strip()}
                        )
    except OSError:
        return {**empty, "bytes": st.st_size}

    state.setdefault("transcript_cache", {})[conv_id] = {
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "delegates": delegates,
        "compactions": compactions,
        "completed": completed[-40:],
    }
    try:
        _write_json_atomic(state_file, state)
    except OSError:
        pass
    return {"bytes": st.st_size, "delegates": delegates, "compactions": compactions, "completed": completed[-40:]}


def _find_git_root(start: Path) -> Path | None:
    try:
        cur = start.resolve()
    except OSError:
        return None
    if cur.is_file():
        cur = cur.parent
    for cand in (cur, *cur.parents):
        if (cand / ".git").exists():
            return cand
    return None


def _git_branch(start: Path) -> str | None:
    root = _find_git_root(start)
    if not root:
        return None
    git_entry = root / ".git"
    git_dir = git_entry
    if git_entry.is_file():
        try:
            first = git_entry.read_text(encoding="utf-8", errors="replace").strip()
            if first.lower().startswith("gitdir:"):
                rel = first.split(":", 1)[1].strip()
                git_dir = Path(rel) if Path(rel).is_absolute() else (root / rel)
        except OSError:
            return None
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return head[16:].strip() if head.startswith("ref: refs/heads/") else None


def _normalize_win_name(name: str) -> str:
    return name.split(":", 1)[0].rstrip(". ").lower()


def _is_link_or_reparse(path: Path) -> bool:
    if path.is_symlink():
        return True
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None and isjunction(path):
        return True
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _is_locked_contract(path: Path, extra_dirs: tuple[Path, ...] = ()) -> bool:
    norm_name = _normalize_win_name(path.name)
    candidate: Path | None = None
    if norm_name == "contract.json":
        canonical = path.parent / "contract.json"
        if path.name != "contract.json" and canonical.is_file():
            candidate = canonical
        elif path.is_file():
            candidate = path
        elif canonical.is_file():
            candidate = canonical
        else:
            return False
    else:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if _normalize_win_name(resolved.name) == "contract.json" and resolved.is_file():
            candidate = resolved
        elif path.is_file():
            check_cands = [path.parent / "contract.json"]
            for ed in extra_dirs:
                check_cands.append(ed / "contract.json")
            git_root = _find_git_root(path.parent)
            if git_root is not None:
                check_cands.append(git_root / "contract.json")
            for cc in check_cands:
                if cc.is_file():
                    try:
                        if os.path.samefile(path, cc):
                            candidate = cc
                            break
                    except OSError:
                        continue
        if candidate is None:
            return False
    if not candidate.is_file():
        return False
    def _no_dups(pairs: list[tuple[str, object]]) -> dict:
        out: dict = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"dup key {k!r}")
            out[k] = v
        return out
    try:
        data = json.loads(
            candidate.read_text(encoding="utf-8-sig").lstrip("\ufeff"),
            object_pairs_hook=_no_dups,
        )
    except (OSError, ValueError):
        return True
    if not isinstance(data, dict):
        return True
    if data.get("locked") is False:
        return False
    return data.get("locked") is True or bool(PROTECTED_CONTRACT_KEYS.intersection(data.keys()))


def _tokenize_segment_with_spans(seg: str) -> list[tuple[str, int, int]]:
    """Tokenize a shell command segment with (text, start, end) spans, preserving backslashes, quotes, and empty args."""
    tokens: list[tuple[str, int, int]] = []
    cur: list[str] = []
    in_token = False
    tok_start = 0
    quote: str | None = None
    i = 0
    n = len(seg)
    while i < n:
        ch = seg[i]
        if quote is not None:
            if ch == quote:
                quote = None
            elif os.name != "nt" and ch == "\\" and quote == '"' and i + 1 < n and seg[i + 1] in {'"', "\\", "$", "`"}:
                i += 1
                cur.append(seg[i])
            else:
                cur.append(ch)
        elif ch in {'"', "'"}:
            if not in_token:
                tok_start = i
                in_token = True
            quote = ch
        elif ch.isspace():
            if in_token:
                tokens.append(("".join(cur), tok_start, i))
                cur = []
                in_token = False
        else:
            if not in_token:
                tok_start = i
                in_token = True
            cur.append(ch)
        i += 1
    if in_token:
        tokens.append(("".join(cur), tok_start, n))
    return tokens


def _tokenize_segment(seg: str) -> list[str]:
    return [t for t, _, _ in _tokenize_segment_with_spans(seg)]


def _matches_git_long_opt(tok: str, full_opt: str, min_prefix: str) -> bool:
    opt = tok.split("=", 1)[0].lower()
    return opt.startswith(min_prefix) and full_opt.startswith(opt)


def _is_output_flag(tok: str) -> bool:
    return (
        tok == "-o"
        or tok.lower() in CONTRACT_OUTPUT_LONG_FLAGS
        or _matches_git_long_opt(tok, "--output", "--o")
    )


def _output_flag_attached_value(tok: str) -> str | None:
    if tok.startswith("-o") and len(tok) > 2:
        return tok[2:]
    if "=" in tok:
        flag, val = tok.split("=", 1)
        return val if _is_output_flag(flag) else None
    return None


POSIX_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _unwrap_shell_tokens(tokens: list[str]) -> list[str]:
    depth = 0
    while tokens and depth < 16:
        idx = 0
        while idx < len(tokens) and (
            tokens[idx] == "&" or (POSIX_ENV_ASSIGN_RE.match(tokens[idx]) and idx + 1 < len(tokens))
        ):
            idx += 1
        tokens = tokens[idx:]
        if not tokens:
            return []
        exe = Path(tokens[0]).name.lower()
        if exe not in SHELL_WRAPPERS:
            return tokens
        depth += 1
        i = 1
        unwrapped = False
        while i < len(tokens):
            flag = tokens[i].lower()
            if flag in {"/c", "/k", "-c", "-command"}:
                i += 1
                if i >= len(tokens):
                    return []
                tokens = _tokenize_segment(tokens[i]) if len(tokens) == i + 1 else tokens[i:]
                unwrapped = True
                break
            if flag.startswith(("/", "-")):
                i += 1
            else:
                tokens = tokens[i:]
                unwrapped = True
                break
        if not unwrapped:
            return []
    return tokens


def _split_shell_segments(cmd: str, *, split_pipe: bool = True, posix_bs: bool | None = None) -> list[str]:
    """Split a shell command on unquoted control operators without breaking quoted text or # comments."""
    use_posix_bs = (os.name != "nt") if posix_bs is None else posix_bs
    segs: list[str] = []
    cur: list[str] = []
    quote: str | None = None
    in_comment = False
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if in_comment:
            if ch in {"\r", "\n"}:
                in_comment = False
                seg = "".join(cur).strip()
                if seg:
                    segs.append(seg)
                cur = []
            else:
                cur.append(ch)
            i += 1
            continue
        if quote is not None:
            if ch == quote:
                quote = None
            elif os.name != "nt" and ch == "\\" and quote == '"' and i + 1 < n and cmd[i + 1] in {'"', "\\", "$", "`"}:
                cur.append(ch)
                i += 1
                cur.append(cmd[i])
                i += 1
                continue
            cur.append(ch)
            i += 1
            continue
        if ch == "#" and (i == 0 or cmd[i - 1].isspace() or cmd[i - 1] in ";|&"):
            in_comment = True
            cur.append(ch)
            i += 1
            continue
        if cmd[i : i + 2] == "<#":
            end_blk = cmd.find("#>", i + 2)
            cur.append(" ")
            if end_blk == -1:
                break
            i = end_blk + 2
            continue
        if ch == "`" or (use_posix_bs and ch == "\\"):
            bs_count = 1
            j = i - 1
            while j >= 0 and cmd[j] == ch:
                bs_count += 1
                j -= 1
            if bs_count % 2 == 1:
                k = i + 1
                while k < n and cmd[k] in {" ", "\t"}:
                    k += 1
                if k < n and cmd[k] == "\r":
                    k += 1
                if k < n and cmd[k] == "\n":
                    cur.append(" ")
                    i = k + 1
                    continue
        if ch in {'"', "'"}:
            quote = ch
            cur.append(ch)
            i += 1
            continue
        two = cmd[i : i + 2]
        if two in {"&&", "||"}:
            seg = "".join(cur).strip()
            if seg:
                segs.append(seg)
            cur = []
            i += 2
            continue
        if ch in {";", "\r", "\n"} or (split_pipe and ch == "|"):
            seg = "".join(cur).strip()
            if seg:
                segs.append(seg)
            cur = []
            i += 1
            continue
        if ch == "&":
            prev_ch = cmd[i - 1] if i > 0 else ""
            next_ch = cmd[i + 1] if i + 1 < n else ""
            seg_so_far = "".join(cur).strip()
            if seg_so_far and prev_ch not in {">", "<"} and next_ch not in {">", "<"}:
                segs.append(seg_so_far)
                cur = []
                i += 1
                continue
        cur.append(ch)
        i += 1
    seg = "".join(cur).strip()
    if seg:
        segs.append(seg)
    return segs


def _expand_statements(cmd: str) -> list[list[str]]:
    """Expand a command into statement pipelines (each statement is a list of pipe-separated segments)."""
    out: list[list[str]] = []
    queue: list[tuple[str, int]] = [(s, 0) for s in _split_shell_segments(cmd, split_pipe=False)]
    while queue:
        stmt, depth = queue.pop(0)
        stages = _split_shell_segments(stmt, split_pipe=True)
        if len(stages) == 1:
            seg = stages[0]
            spans = _tokenize_segment_with_spans(seg)
            idx = 0
            while idx < len(spans) and (
                spans[idx][0] == "&" or (POSIX_ENV_ASSIGN_RE.match(spans[idx][0]) and idx + 1 < len(spans))
            ):
                idx += 1
            spans = spans[idx:]
            if not spans:
                continue
            exe = Path(spans[0][0]).name.lower()
            if exe in SHELL_WRAPPERS and depth < 16:
                i = 1
                inner = ""
                while i < len(spans):
                    flag = spans[i][0].lower()
                    if flag in {"/c", "/k", "-c", "-command"}:
                        rest_spans = spans[i + 1 :]
                        if rest_spans:
                            inner = rest_spans[0][0] if len(rest_spans) == 1 else seg[rest_spans[0][1] :]
                        break
                    if flag.startswith(("/", "-")):
                        i += 1
                    else:
                        rest_spans = spans[i:]
                        inner = rest_spans[0][0] if len(rest_spans) == 1 else seg[rest_spans[0][1] :]
                        break
                if inner:
                    sub_posix = exe in {"sh", "bash"}
                    sub_stmts = [(s, depth + 1) for s in _split_shell_segments(inner, split_pipe=False, posix_bs=sub_posix)]
                    queue = sub_stmts + queue
                continue
        if stages:
            out.append(stages)
    return out


def _expand_segments(cmd: str) -> list[str]:
    """Flatten expanded statements into executable segments."""
    return [seg for stages in _expand_statements(cmd) for seg in stages]


def _parse_git_subcommand(tokens: list[str], cur_dir: Path) -> tuple[Path, str, list[str]] | None:
    if not tokens or Path(tokens[0]).name.lower() not in {"git", "git.exe"}:
        return None
    git_dir = cur_dir
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        low_tok = tok.lower()
        if tok == "-C" and i + 1 < len(tokens):
            p = Path(tokens[i + 1])
            git_dir = p if p.is_absolute() else (git_dir / p)
            i += 2
        elif tok.startswith("-C") and len(tok) > 2:
            p = Path(tok[2:])
            git_dir = p if p.is_absolute() else (git_dir / p)
            i += 1
        elif (
            "=" not in tok
            and (low_tok in GIT_VALUE_OPTS or _matches_git_long_opt(tok, "--config-env", "--con"))
            and i + 1 < len(tokens)
        ):
            i += 2
        elif tok.startswith("-"):
            i += 1
        else:
            return git_dir, low_tok, tokens[i + 1 :]
    return None


def _is_dangerous_git_config_key(val: str) -> bool:
    low = val.strip().lower()
    return any(low.startswith(p) for p in DANGEROUS_GIT_CONFIG_PREFIXES) or bool(DANGEROUS_REMOTE_CONFIG_RE.match(low))


def _has_dangerous_git_inline_config(tokens: list[str]) -> bool:
    for idx, tok in enumerate(tokens):
        low = tok.lower()
        if (
            (low == "-c" or _matches_git_long_opt(tok, "--config-env", "--con"))
            and "=" not in tok
            and idx + 1 < len(tokens)
            and _is_dangerous_git_config_key(tokens[idx + 1])
        ):
            return True
        if low.startswith("-c") and len(low) > 2 and _is_dangerous_git_config_key(low[2:]):
            return True
        if "=" in tok and _matches_git_long_opt(tok, "--config-env", "--con") and _is_dangerous_git_config_key(tok.split("=", 1)[1]):
            return True
    return False


GIT_INTERNAL_CHILD_NAMES = frozenset({"head", "refs", "config", "hooks", "objects", "packed-refs", "grafts", "info"})


def _token_matches_git_internal(tok: str) -> bool:
    vals = [tok]
    if "=" in tok:
        vals.append(tok.split("=", 1)[1])
    for v in vals:
        parts = [part.rstrip(". ").lower() for part in re.split(r"[\\/]+", v.strip("\"'")) if part.rstrip(". ")]
        for idx, p in enumerate(parts):
            if p == ".git":
                return True
            if p != "*" and any(ch in p for ch in "*?[") and fnmatch.fnmatchcase(".git", p):
                return True
            if p == "*" and any(nxt in GIT_INTERNAL_CHILD_NAMES for nxt in parts[idx + 1 :]):
                return True
    return False


def _is_git_internal_path(p: Path) -> bool:
    def _matches(path_obj: Path) -> bool:
        parts = [_normalize_win_name(part) for part in path_obj.parts]
        if ".git" in parts:
            return True
        if any(part != "*" and any(ch in part for ch in "*?[") and fnmatch.fnmatchcase(".git", part) for part in parts):
            return True
        if _normalize_win_name(path_obj.name) == ".gitconfig":
            return True
        return len(parts) >= 3 and tuple(parts[-3:]) == (".config", "git", "config")

    if _matches(p):
        return True
    try:
        return _matches(p.resolve())
    except OSError:
        return False


def _parse_chdir_segment(tokens: list[str]) -> str | None:
    if not tokens:
        return None
    first = tokens[0].lower()
    if first in CHDIR_CMDS:
        for t in tokens[1:]:
            low = t.lower()
            if low.startswith("-") or low == "/d":
                continue
            return t
        return None
    for prefix in ("cd", "chdir"):
        if first.startswith(prefix) and len(tokens[0]) > len(prefix) and tokens[0][len(prefix)] in {".", "\\", "/"}:
            return tokens[0][len(prefix) :]
    return None


def _is_readonly_stage(raw_seg: str, toks: list[str], cur_dir: Path, in_git_dir: bool) -> bool:
    if not toks:
        return True
    if "=" in toks[0] or toks[0].startswith("$"):
        return False
    head = Path(toks[0]).name.lower()
    has_redir = any(op in raw_seg for op in (">", ">>"))
    writes_out = any(
        (
            (att := _output_flag_attached_value(t)) is not None
            and (in_git_dir or GIT_INTERNAL_RE.search(att) or GIT_INTERNAL_INDIRECT_RE.search(att) or _token_matches_git_internal(att))
        )
        or (
            _is_output_flag(t)
            and i + 1 < len(toks)
            and (
                in_git_dir
                or GIT_INTERNAL_RE.search(toks[i + 1])
                or GIT_INTERNAL_INDIRECT_RE.search(toks[i + 1])
                or _token_matches_git_internal(toks[i + 1])
            )
        )
        for i, t in enumerate(toks)
    )
    if has_redir or writes_out:
        return False
    git_ro_subs = {"status", "diff", "show", "show-ref", "log", "rev-parse", "ls-files", "cat-file", "for-each-ref", "verify-tag", "merge-base", "check-ignore"}
    parsed_git = _parse_git_subcommand(toks, cur_dir)
    if parsed_git is not None:
        git_sub, git_rest = parsed_git[1], [t.lower() for t in parsed_git[2]]
        if git_sub == "bundle" and "create" in git_rest:
            return False
        return (not in_git_dir) or (git_sub in git_ro_subs)
    return head in CONTRACT_READONLY_CMDS and ")." not in raw_seg and "::" not in raw_seg


def _check_git_internals_command(cmd: str, cwd: Path | None = None) -> str | None:
    if os.environ.get("HUMAN_REANCHOR") == "1":
        return None
    low_cmd = cmd.lower()
    if any(k in low_cmd for k in GIT_CONFIG_ENV_VARS):
        return "BASELINE_TAG_PROTECTED: Refusing GIT_CONFIG_* environment override. Fix: run plain git commands or set HUMAN_REANCHOR=1."
    cur_dir = cwd or Path.cwd()
    for stages in _expand_statements(cmd):
        stage_toks = [_unwrap_shell_tokens(_tokenize_segment(s)) for s in stages]
        if len(stages) == 1:
            dest = _parse_chdir_segment(stage_toks[0])
            if dest:
                p = Path(dest)
                cur_dir = p if p.is_absolute() else (cur_dir / p)
                continue
        in_git_dir = _is_git_internal_path(cur_dir)
        tainted = in_git_dir or any(
            bool(GIT_INTERNAL_RE.search(raw_seg))
            or bool(GIT_INTERNAL_INDIRECT_RE.search(raw_seg))
            or any(_token_matches_git_internal(t) for t in toks)
            for raw_seg, toks in zip(stages, stage_toks, strict=True)
        )
        if not tainted:
            continue
        for raw_seg, toks in zip(stages, stage_toks, strict=True):
            if not _is_readonly_stage(raw_seg, toks, cur_dir, in_git_dir):
                return (
                    "GIT_INTERNAL_PROTECTED: Refusing shell write/delete targeting .git/ internals or git config files. "
                    "Fix: use sanctioned git commands or ask a human with HUMAN_REANCHOR=1."
                )
    return None


def _glob_matches_baseline_tag(pattern: str) -> bool:
    p = pattern.strip().lstrip("+").lower()
    if not p or p.startswith("^") or not any(ch in p for ch in "*?["):
        return False
    first_wild = min(p.index(ch) for ch in "*?[" if ch in p)
    lit_prefix = p[:first_wild]
    return any(
        ns.startswith(lit_prefix) or lit_prefix.startswith(ns)
        for ns in ("refs/tags/baseline/", "tags/baseline/", "baseline/")
    )


def _refspec_touches_baseline_glob(refspec: str) -> bool:
    raw = refspec.strip()
    if not raw or raw.startswith("^"):
        return False
    target = raw.split(":", 1)[1] if ":" in raw else raw
    return _glob_matches_baseline_tag(target)


def _is_baseline_ref(ref: str) -> bool:
    raw = ref.strip().lstrip("+").lower()
    if raw.startswith("^"):
        return False
    parts = [raw]
    if ":" in raw:
        src, dst = raw.split(":", 1)
        parts.extend([src.lstrip("+"), dst.lstrip("+")])
    for p in parts:
        clean = p.removeprefix("refs/tags/").removeprefix("tags/").removeprefix("refs/")
        if clean.startswith("baseline/") or clean == "baseline":
            return True
    return False


DANGEROUS_CONFIG_SECTIONS = frozenset({"alias", "filter", "include", "includeif", "core", "fetch", "gpg", "baseline", "tag"})


def _check_baseline_tag_command(cmd: str, cwd: Path) -> str | None:
    if os.environ.get("HUMAN_REANCHOR") == "1":
        return None
    cur_dir = cwd
    for raw_seg in _expand_segments(cmd):
        tokens = _unwrap_shell_tokens(_tokenize_segment(raw_seg))
        if not tokens:
            continue
        dest = _parse_chdir_segment(tokens)
        if dest:
            p = Path(dest)
            cur_dir = p if p.is_absolute() else (cur_dir / p)
            continue
        parsed = _parse_git_subcommand(tokens, cur_dir)
        if not parsed:
            continue
        git_dir, sub, rest = parsed
        if _has_dangerous_git_inline_config(tokens):
            return (
                f"BASELINE_TAG_PROTECTED: Refusing inline git config override (alias/filter/include/baseline/remote) in {git_dir}. "
                "Fix: run explicit git subcommands without inline config overrides."
            )
        low_rest = [t.lower() for t in rest]
        blocked = False
        if any("refs/tags/baseline/" in t or "refs/baseline/" in t or "tags/baseline/" in t for t in low_rest) and sub not in {
            "show", "show-ref", "log", "diff", "rev-parse", "verify-tag", "cat-file", "for-each-ref", "ls-remote", "merge-base"
        }:
            blocked = True
        elif sub == "config":
            is_ro, has_sec_mut, has_edit, cfg_pos = _parse_git_config_action(rest)
            low_pos = [t.lower() for t in cfg_pos]
            if not is_ro and (
                has_edit
                or any(_is_dangerous_git_config_key(t) for t in low_pos)
                or (
                    has_sec_mut
                    and any(t in DANGEROUS_CONFIG_SECTIONS or t.startswith("remote.") for t in low_pos)
                )
            ):
                blocked = True
        elif sub in {"fetch", "pull"}:
            has_tags = any(
                t == "-t"
                or _matches_git_long_opt(t, "--tags", "--t")
                or (t.startswith("-") and not t.startswith("--") and "t" in t[1:])
                for t in rest
            )
            has_force = any(
                t == "-f"
                or _matches_git_long_opt(t, "--force", "--f")
                or (t.startswith("-") and not t.startswith("--") and "f" in t[1:])
                for t in rest
            )
            has_prune_tags = any(
                _matches_git_long_opt(t, "--prune-tags", "--prune-")
                or (t.startswith("-") and not t.startswith("--") and "P" in t[1:])
                for t in rest
            )
            ref_candidates = [
                r.split("=", 1)[1] if (r.startswith("-") and "=" in r) else r
                for r in rest
                if (not r.startswith("-")) or ("=" in r)
            ]
            has_tag_glob = any(_refspec_touches_baseline_glob(r) for r in ref_candidates)
            has_base_ref = any(_is_baseline_ref(r) for r in ref_candidates)
            blocked = (has_tags and has_force) or has_prune_tags or has_tag_glob or has_base_ref
        elif sub == "replace":
            readonly_rep = any(t == "-l" or _matches_git_long_opt(t, "--list", "--l") for t in rest) and not any(
                t in {"-d", "-f", "-e", "-g"}
                or _matches_git_long_opt(t, "--delete", "--d")
                or _matches_git_long_opt(t, "--force", "--f")
                or _matches_git_long_opt(t, "--edit", "--e")
                or _matches_git_long_opt(t, "--graft", "--g")
                or _matches_git_long_opt(t, "--convert-graft-file", "--co")
                for t in rest
            )
            blocked = not readonly_rep
        elif sub == "tag":
            readonly_tag = False
            mutating_tag = False
            pos: list[str] = []
            j = 0
            after_dd = False
            while j < len(rest):
                t = rest[j]
                low_t = t.lower()
                if after_dd:
                    pos.append(t)
                elif t == "--":
                    after_dd = True
                elif (
                    t in GIT_TAG_VALUE_OPTS
                    or _matches_git_long_opt(t, "--message", "--mes")
                    or _matches_git_long_opt(t, "--file", "--fi")
                    or _matches_git_long_opt(t, "--local-user", "--lo")
                ) and "=" not in t and j + 1 < len(rest):
                    if (
                        t in {"-m", "-F", "-u"}
                        or _matches_git_long_opt(t, "--message", "--mes")
                        or _matches_git_long_opt(t, "--file", "--fi")
                        or _matches_git_long_opt(t, "--local-user", "--lo")
                    ):
                        mutating_tag = True
                    j += 1
                elif (
                    low_t in {"-d", "-f", "-a", "-s"}
                    or _matches_git_long_opt(t, "--delete", "--d")
                    or _matches_git_long_opt(t, "--force", "--f")
                    or _matches_git_long_opt(t, "--annotate", "--a")
                    or _matches_git_long_opt(t, "--sign", "--s")
                    or _matches_git_long_opt(t, "--message", "--mes")
                    or _matches_git_long_opt(t, "--file", "--fi")
                    or _matches_git_long_opt(t, "--local-user", "--lo")
                    or (t.startswith("-") and not t.startswith("--") and any(ch in t[1:] for ch in "dfasumF"))
                ):
                    mutating_tag = True
                elif (
                    low_t in {"-l", "-v"}
                    or _matches_git_long_opt(t, "--list", "--li")
                    or _matches_git_long_opt(t, "--verify", "--v")
                    or re.fullmatch(r"-(?:[lv]+|n\d*)", t)
                ):
                    readonly_tag = True
                elif not t.startswith("-"):
                    pos.append(t)
                j += 1
            blocked = (mutating_tag or not readonly_tag) and any(_is_baseline_ref(r) for r in pos)
        elif sub == "remote":
            blocked = any(
                _matches_git_long_opt(t, "--mirror", "--m")
                for t in rest
            )
        elif sub == "update-ref":
            blocked = any(_matches_git_long_opt(t, "--stdin", "--s") for t in rest) or any(
                "refs/tags/baseline/" in t or "refs/baseline/" in t or "tags/baseline/" in t for t in low_rest
            )
        elif sub == "push":
            pos = [t for t in rest if not t.startswith("-")]
            refs = pos[1:] if len(pos) >= 2 else pos
            has_bulk = any(
                _matches_git_long_opt(t, "--mirror", "--m")
                or _matches_git_long_opt(t, "--prune", "--pr")
                or _matches_git_long_opt(t, "--tags", "--t")
                or _matches_git_long_opt(t, "--follow-tags", "--fol")
                for t in rest
            )
            has_tag_glob = any(_refspec_touches_baseline_glob(r) for r in refs)
            blocked = has_bulk or has_tag_glob or any(_is_baseline_ref(r) for r in pos)
        if blocked:
            return (
                f"BASELINE_TAG_PROTECTED: Refusing mutating operation on protected baseline/*, replace, or git-config rules in {git_dir}. "
                "Fix: only a human may cut/update baseline/* tags after inspecting raw diffs with HUMAN_REANCHOR=1."
            )
    return None


def _is_protected_branch(branch: str | None) -> bool:
    if branch is None:
        return False
    name = branch.casefold().removeprefix("refs/heads/")
    return name in MAIN_BRANCHES or name.startswith("release/")


def _git_readonly(sub: str, rest: list[str]) -> bool:
    if _writes_contract_via_output_flag(rest):
        return False
    if sub in GIT_READONLY:
        return True
    if sub == "stash":
        return rest[:1] in (["list"], ["show"])
    if sub == "worktree":
        return rest[:1] == ["list"]
    if sub == "config":
        return _parse_git_config_action(rest)[0]
    if sub == "remote":
        return not rest or rest in (["-v"], ["--verbose"]) or (
            rest[0] in {"get-url", "show"} and not any(t.startswith("--add") for t in rest)
        )
    if sub in {"branch", "tag"}:
        if not rest:
            return True
        if sub == "branch" and rest in (["--show-current"], ["-a"], ["-r"], ["-v"], ["-vv"]):
            return True
        # Listing or verifying tags always uses an explicit read-only mode.
        return rest[0] in {"-l", "--list", "--contains", "--no-contains", "--merged", "--no-merged"} or (
            sub == "tag" and (rest[0] in {"-v", "--verify"} or re.fullmatch(r"-n[0-9]*", rest[0]))
        )
    return False


def _targets_protected_branch(sub: str, rest: list[str], branch: str | None) -> bool:
    if sub == "symbolic-ref":
        pos = [arg for arg in rest if not arg.startswith("-")]
        return len(pos) >= 2 or "-d" in rest or "--delete" in rest
    if sub == "update-ref":
        # update-ref --stdin can name any ref.
        return "--stdin" in rest or any(
            _is_protected_branch(t) or t == "HEAD" and _is_protected_branch(branch) for t in rest
        )
    if sub == "branch":
        return not _git_readonly(sub, rest) and any(
            _is_protected_branch(t) or (t.startswith("-") and "=" in t and _is_protected_branch(t.split("=", 1)[1]))
            for t in rest
        )
    if sub in {"checkout", "switch", "worktree"}:
        if sub == "worktree" and rest[:1] != ["add"]:
            return False
        for i, arg in enumerate(rest):
            if arg == "--":
                break
            flags = ("-b", "-B") if sub != "switch" else ("-c", "-C", "--create", "--force-create")
            for flag in flags:
                if arg == flag and i + 1 < len(rest) and _is_protected_branch(rest[i + 1]):
                    return True
                if arg.startswith(flag) and arg != flag and _is_protected_branch(arg[len(flag):].lstrip("=")):
                    return True
        return False
    if sub not in {"push", "fetch", "pull"}:
        return False
    if any(_matches_git_long_opt(t, "--mirror", "--mi") or t == "--all" for t in rest):
        return True
    for arg in rest:
        if arg.startswith("-") and not arg.startswith("--repo="):
            continue
        if ":" in arg:
            dst = arg.rsplit(":", 1)[1].lstrip("+")
        elif sub == "push":
            dst = arg.lstrip("+")
        else:
            continue
        if _is_protected_branch(dst) or dst == "HEAD" and _is_protected_branch(branch):
            return True
        if "*" in dst:
            prefix = dst.removeprefix("refs/heads/").split("*", 1)[0].casefold()
            if any(name.startswith(prefix) for name in (*MAIN_BRANCHES, "release/")):
                return True
    return sub == "push" and any(arg in {":", "+:"} for arg in rest)


def _git_merge_hint(repo: Path, sha: str, data_root: Path, worktree: Path) -> str:
    quote = subprocess.list2cmdline if os.name == "nt" else shlex.join
    verifier = Path(__file__).resolve().with_name("baseline_anchor.py")
    verify = quote([sys.executable, "-B", str(verifier), "--repo", str(worktree), "--data-root", str(data_root), "--timeout", "120", "--json"])
    checkout = quote(["git", "-C", str(repo), "worktree", "add", "--detach", str(worktree), sha])
    merge = quote(["git", "-C", str(repo), "merge", "--ff-only", sha])
    return f"Human terminal: {checkout}; run {verify}; if it passes, run {merge}"


def _contract_declares_protection(contract: dict | None) -> bool:
    if not isinstance(contract, dict):
        return False
    smoke_cmd = contract.get("smoke_cmd")
    return bool(
        contract.get("locked") is True
        or contract.get("frozen_paths")
        or contract.get("core_paths")
        or (isinstance(smoke_cmd, str) and smoke_cmd.strip())
    )


def _verify_protected_merge(repo: Path, sha: str, deadline: float) -> str | None:
    from baseline_anchor import _parse_json_obj, _run_process_tree, _validate_contract
    from protected_paths import touches_protected_path

    repo = repo.resolve()
    env = {k: v for k, v in os.environ.items() if k not in {
        "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_NAMESPACE",
        "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    }}
    git_cmd = [
        "git", "-c", "core.hooksPath=/dev/null", "-c", "core.quotePath=false",
        "--no-replace-objects",
    ]
    data_root = Path(os.environ.get("BASELINE_DATA_ROOT") or repo).resolve()
    worktree = Path(tempfile.gettempdir()) / f"{GUARD_TEMP_PREFIX}manual-{sha[:12]}" / "checkout"

    def budget(reserve: float = 5.0) -> float:
        remaining = min(20.0, deadline - time.monotonic() - reserve)
        if remaining <= 0:
            raise TimeoutError("protected merge verification exceeded its hook budget")
        return remaining

    def git(*args: str, reserve: float = 5.0) -> bytes:
        result = _run_process_tree([*git_cmd, *args], cwd=repo, env=env, timeout=budget(reserve))
        if result.returncode:
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            raise ValueError(f"git {args[0]} failed: {detail}")
        return result.stdout

    try:
        records = git("worktree", "list", "--porcelain", "-z").split(b"\0")
        worktrees = [Path(os.fsdecode(r[9:])) for r in records if r.startswith(b"worktree ")]
        if not os.environ.get("BASELINE_DATA_ROOT") and worktrees:
            data_root = worktrees[0].resolve()
        temp_root = Path(tempfile.gettempdir()).resolve()
        for stale in worktrees:
            run_dir = stale.parent
            if (
                stale.name == "checkout" and run_dir.parent == temp_root
                and run_dir.name.startswith(GUARD_TEMP_PREFIX)
                and (not run_dir.exists() or time.time() - run_dir.stat().st_mtime > 60)
            ):
                git("worktree", "remove", "--force", "--force", str(stale))
                shutil.rmtree(run_dir, ignore_errors=True)
                git("worktree", "prune")

        head = git("rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
        git("merge-base", "--is-ancestor", head, sha)
        entry = git("ls-tree", "-z", head, "--", "contract.json")
        contract = None
        if entry:
            if not entry.startswith((b"100644 blob ", b"100755 blob ")):
                raise ValueError("HEAD:contract.json must be a regular tracked file")
            contract, error = _parse_json_obj(git("show", f"{head}:contract.json").decode("utf-8-sig"), "HEAD:contract.json")
            if error or contract is None:
                raise ValueError(error or "invalid HEAD:contract.json")
            if error := _validate_contract(contract):
                raise ValueError(f"HEAD:contract.json: {error}")
        changed = git("diff-tree", "-r", "-z", "--no-renames", "--name-only", head, sha)
        protected, _ = touches_protected_path([os.fsdecode(p) for p in changed.split(b"\0") if p], contract)
        if not protected:
            return None

        run_dir = Path(tempfile.mkdtemp(prefix=GUARD_TEMP_PREFIX))
        worktree = run_dir / "checkout"
        checkout_started = False
        verify_failure: str | None = None
        try:
            verifier = run_dir / "verifier"
            verifier.mkdir()
            for name in ("baseline_anchor.py", "protected_paths.py"):
                paths = (f"local-guard/hooks/{name}", name)
                tracked = git("ls-tree", "-z", head, "--", *paths)
                contents = (Path(__file__).resolve().parent / name).read_bytes() if not tracked else None
                for path in paths:
                    if any(rec.endswith(b"\t" + path.encode()) for rec in tracked.split(b"\0")):
                        contents = git("show", f"{head}:{path}")
                        break
                if contents is None:
                    raise ValueError(f"cannot extract {name} from integration HEAD")
                (verifier / name).write_bytes(contents)

            checkout_started = True
            git("worktree", "add", "--detach", str(worktree), sha, reserve=9)
            child_env = {**env, "PYTHONPATH": os.pathsep.join(
                [str(worktree / "src"), str(worktree), *([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])],
            )}
            # The verifier imports only stdlib and its trusted siblings. The smoke
            # process inherits the candidate-first PYTHONPATH separately.
            bootstrap = (
                "import runpy, sys; from pathlib import Path; sys.argv.pop(0); "
                "sys.path.insert(0, str(Path(sys.argv[0]).parent)); runpy.run_path(sys.argv[0], run_name='__main__')"
            )
            child_budget = budget(9)
            smoke_timeout = int(child_budget - 5)
            if smoke_timeout < 1:
                raise TimeoutError("insufficient time to start the baseline verifier")
            anchor_bytes = (verifier / "baseline_anchor.py").read_bytes()
            args = [
                sys.executable, "-I", "-S", "-B", "-c", bootstrap, str(verifier / "baseline_anchor.py"),
                "--repo", str(worktree), "--data-root", str(data_root), "--json",
            ]
            if b'"--timeout"' in anchor_bytes or b"'--timeout'" in anchor_bytes:
                args.extend(["--timeout", str(smoke_timeout)])
            if contract is not None and (
                b'"--integration-base"' in anchor_bytes or b"'--integration-base'" in anchor_bytes
            ):
                args.extend(["--integration-base", head])
            result = _run_process_tree(args, cwd=worktree, env=child_env, timeout=child_budget)
            report = json.loads(result.stdout)
            protected_contract = _contract_declares_protection(contract)
            allowed_statuses = {"PASS"} if protected_contract else {"PASS", "EXPLORATION"}
            smoke_required = bool(
                protected_contract
                and isinstance((contract or {}).get("smoke_cmd"), str)
                and (contract or {})["smoke_cmd"].strip()
            )
            if (
                result.returncode != 0
                or report.get("ok") is not True
                or report.get("status") not in allowed_statuses
                or (smoke_required and report.get("probe") != "pass")
            ):
                reason = report.get("error") or (
                    f"baseline verifier returned status={report.get('status')!r}, probe={report.get('probe')!r} "
                    f"for protected integration contract (exit={result.returncode})"
                )
                if "timed out" in reason:
                    reason += f". {_git_merge_hint(repo, sha, data_root, worktree)}"
                verify_failure = reason
        finally:
            cleanup_timeout = max(0.2, min(2.0, deadline - time.monotonic()))
            still_registered = False
            if checkout_started:
                removed = False
                try:
                    rec_proc = _run_process_tree(
                        [*git_cmd, "worktree", "list", "--porcelain", "-z"],
                        cwd=repo, env=env, timeout=cleanup_timeout,
                    )
                    records = rec_proc.stdout.split(b"\0") if rec_proc.returncode == 0 else []
                    if any(r.startswith(b"worktree ") and Path(os.fsdecode(r[9:])) == worktree for r in records):
                        rm_proc = _run_process_tree(
                            [*git_cmd, "worktree", "remove", "--force", "--force", str(worktree)],
                            cwd=repo, env=env, timeout=max(0.2, min(2.0, deadline - time.monotonic())),
                        )
                        removed = rm_proc.returncode == 0
                except (OSError, ValueError, subprocess.TimeoutExpired, TimeoutError):
                    pass
                if not removed:
                    try:
                        rm2 = _run_process_tree(
                            [*git_cmd, "worktree", "remove", "--force", "--force", str(worktree)],
                            cwd=repo, env=env, timeout=max(0.2, min(2.0, deadline - time.monotonic())),
                        )
                        removed = rm2.returncode == 0
                    except (OSError, ValueError, subprocess.TimeoutExpired, TimeoutError):
                        pass
            shutil.rmtree(run_dir, ignore_errors=True)
            if run_dir.exists():
                time.sleep(0.05)
                shutil.rmtree(run_dir, ignore_errors=True)
            if checkout_started:
                try:
                    _run_process_tree(
                        [*git_cmd, "worktree", "prune"],
                        cwd=repo, env=env, timeout=max(0.2, min(1.0, deadline - time.monotonic())),
                    )
                except (OSError, ValueError, subprocess.TimeoutExpired, TimeoutError):
                    pass
                if not removed:
                    try:
                        chk = _run_process_tree(
                            [*git_cmd, "worktree", "list", "--porcelain", "-z"],
                            cwd=repo, env=env, timeout=max(0.2, min(1.0, deadline - time.monotonic())),
                        )
                        if chk.returncode == 0:
                            still_registered = any(
                                r.startswith(b"worktree ") and Path(os.fsdecode(r[9:])) == worktree
                                for r in chk.stdout.split(b"\0")
                            )
                        else:
                            still_registered = True
                    except (OSError, ValueError, subprocess.TimeoutExpired, TimeoutError):
                        still_registered = True
        if verify_failure:
            return verify_failure
        if run_dir.exists() or still_registered:
            return f"CLEANUP_INCOMPLETE: temporary verification worktree could not be fully removed ({run_dir})."
        return None
    except (subprocess.TimeoutExpired, TimeoutError) as exc:
        return f"Verification timed out: {exc}. {_git_merge_hint(repo, sha, data_root, worktree)}"


def _check_git_main_command(cmd: str, cwd: Path, deadline: float) -> str | None:
    override = os.environ.get("HUMAN_MAIN_OVERRIDE", "")
    if override == "1":
        return None
    standalone = GIT_MERGE_RE.fullmatch(cmd.strip())
    explicit_override = GIT_OVERRIDE_MERGE_RE.fullmatch(cmd.strip()) if override else None
    cur_dir = cwd
    simulated = {}
    segments = _expand_segments(cmd)
    for raw_seg in segments:
        tokens = _unwrap_shell_tokens(_tokenize_segment(raw_seg))
        dest = _parse_chdir_segment(tokens)
        if dest:
            candidate = cur_dir / dest
            if candidate.is_dir():
                cur_dir = candidate
            continue
        parsed = _parse_git_subcommand(tokens, cur_dir)
        if not parsed:
            root = _find_git_root(cur_dir)
            branch = simulated.get(root) or _git_branch(cur_dir)
            if _is_protected_branch(branch) and GIT_MENTION_RE.search(raw_seg):
                return f"MAIN_BRANCH_PROTECTED: Cannot safely parse Git command on '{branch}'."
            continue
        git_dir, sub, rest = parsed
        root = _find_git_root(git_dir)
        branch = simulated.get(root) or _git_branch(git_dir)
        if _git_readonly(sub, rest) or (sub in GIT_CLEANUP and rest in (["--abort"], ["--quit"])):
            continue
        reason = (
            f"MAIN_BRANCH_PROTECTED: Refusing git {sub} on or targeting a protected branch in {git_dir}. "
            "Use a feature worktree or a standalone git merge --ff-only <40-hex-sha>."
        )
        if _has_dangerous_git_inline_config(tokens) or _targets_protected_branch(sub, rest, branch):
            return reason
        if _is_protected_branch(branch):
            if explicit_override and override.casefold() == explicit_override[1].casefold():
                continue
            if not standalone or root is None:
                return reason
            try:
                failure = _verify_protected_merge(root, standalone[1], deadline)
            except (OSError, ValueError) as exc:
                failure = str(exc)
            if failure:
                return f"MAIN_BRANCH_PROTECTED: {failure}"
        elif sub in {"switch", "checkout"} and root is not None and "--" not in rest:
            if len(rest) == 1 or (rest and rest[0] in {"-b", "-B", "-c", "-C", "--create", "--force-create"}):
                target = rest[0] if len(rest) == 1 else rest[1]
                if _is_protected_branch(target):
                    simulated[root] = target
                elif target in {"-", "@{-1}"} and len(segments) > 1:
                    return reason
            elif len(segments) > 1:
                # A checkout with options can change branch implicitly (e.g. tracking a remote).
                # Only simulate branch transitions whose destination is clear.
                return reason
    return None


def _trusted_hook_dirs() -> set[Path]:
    return {
        Path(__file__).resolve().parent,
        (Path.home() / ".gemini" / "config" / "hooks").resolve(),
    }


def _is_python_updater_call(tokens: list[str], cur_dir: Path) -> bool:
    trusted_dirs = _trusted_hook_dirs()
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        low = tok.lower()
        if low in {"-x", "-w", "--check-hash-based-pycs"}:
            i += 2
            continue
        if low in {"-c", "-m", "--", "-"} or low.startswith(("-c", "-m")):
            return False
        if tok.startswith("-"):
            i += 1
            continue
        p = Path(tok)
        resolved = (p if p.is_absolute() else (cur_dir / p)).resolve()
        return resolved.name.lower() == "update_contract_status.py" and resolved.parent in trusted_dirs
    return False


def _writes_contract_via_output_flag(tokens: list[str]) -> bool:
    targets = ("contract.json", "update_contract_status.py")
    for idx, tok in enumerate(tokens):
        att = _output_flag_attached_value(tok)
        if att is not None and any(k in att.lower() for k in targets):
            return True
        if _is_output_flag(tok) and idx + 1 < len(tokens) and any(k in tokens[idx + 1].lower() for k in targets):
            return True
    return False


def _has_broad_or_contract_pathspec(items: list[str], cur_dir: Path | None = None) -> bool:
    contract_dirs: list[Path] = []
    if cur_dir is not None:
        for base in (cur_dir, _find_git_root(cur_dir)):
            if base and _is_locked_contract(base / "contract.json"):
                try:
                    contract_dirs.append(base.resolve())
                except OSError:
                    pass
    for raw in items:
        t = raw.strip("\"'")
        if not t:
            return True
        check = t
        if check.startswith(":("):
            if ")" not in check:
                return True
            magic = check[2 : check.index(")")].lower()
            magic_parts = [p.strip() for p in magic.split(",") if p.strip()]
            if any(m not in {"top", "literal", "icase", "glob"} for m in magic_parts):
                return True
            check = check.split(")", 1)[1]
            if not check:
                return True
        elif check.startswith(":"):
            idx = 1
            short_magic: set[str] = set()
            while idx < len(check) and check[idx] in {"/", "!", "^"}:
                short_magic.add(check[idx])
                idx += 1
            if idx < len(check) and check[idx] == ":":
                idx += 1
            if "!" in short_magic or "^" in short_magic:
                return True
            check = check[idx:]
            if not check:
                return True
        norm = check.replace("\\", "/")
        if (
            norm in {":", ".", "./", "..", "../", "/"}
            or ".." in Path(norm).parts
            or any(ch in norm for ch in "*?[")
            or "contract.json" in norm.lower()
        ):
            return True
        if cur_dir is not None:
            try:
                p = Path(check)
                resolved = (p if p.is_absolute() else (cur_dir / p)).resolve()
                if resolved.is_dir() and (
                    any(cd == resolved or resolved in cd.parents for cd in contract_dirs)
                    or _is_locked_contract(resolved / "contract.json")
                ):
                    return True
            except OSError:
                pass
    return False


def _is_git_broad_contract_mutator(sub: str, rest: list[str], git_dir: Path | None = None) -> bool:
    low_rest = [t.lower() for t in rest]
    if sub == "stash":
        first_pos = next((t.lower() for t in rest if not t.startswith("-")), "")
        return first_pos not in {"list", "show"}
    if sub in {"apply", "am", "checkout-index", "read-tree"}:
        return True
    if sub == "bundle":
        return "create" in low_rest and any("contract.json" in t for t in low_rest)
    if sub == "archive":
        return _writes_contract_via_output_flag(rest)
    if sub in {"rm", "mv"}:
        pos = [t for t in rest if not t.startswith("-")]
        return (not pos) or _has_broad_or_contract_pathspec(pos, git_dir)
    if sub == "reset":
        return any(
            _matches_git_long_opt(t, "--hard", "--h")
            or _matches_git_long_opt(t, "--merge", "--me")
            or _matches_git_long_opt(t, "--keep", "--k")
            for t in rest
        )
    if sub == "restore":
        if any(t.startswith("--path") for t in low_rest):
            return True
        pos = []
        j = 0
        while j < len(rest):
            t = rest[j]
            if t == "--":
                pos.extend(rest[j + 1 :])
                break
            if (t == "-s" or (_matches_git_long_opt(t, "--source", "--so") and "=" not in t)) and j + 1 < len(rest):
                j += 2
                continue
            if not t.startswith("-"):
                pos.append(t)
            j += 1
        return (not pos) or _has_broad_or_contract_pathspec(pos, git_dir)
    if sub == "checkout":
        if any(t.startswith("--path") for t in low_rest):
            return True
        if "--" in rest:
            after = rest[rest.index("--") + 1 :]
            return (not after) or _has_broad_or_contract_pathspec(after, git_dir)
        pos = []
        j = 0
        while j < len(rest):
            t = rest[j]
            if t.lower() in {"-b", "-B", "--orphan"} and j + 1 < len(rest):
                j += 2
                continue
            if not t.startswith("-"):
                pos.append(t)
            j += 1
        # `git checkout <rev> <pathspec>` (without `--`) has >= 2 positional args; or explicit contract.json
        return (len(pos) >= 2 and _has_broad_or_contract_pathspec(pos[1:], git_dir)) or _has_broad_or_contract_pathspec(pos, git_dir)
    return False


def _is_python_module_call(tokens: list[str], module_name: str) -> bool:
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        low = tok.lower()
        if low in {"-x", "-w", "--check-hash-based-pycs"}:
            i += 2
            continue
        if low == "-m" and i + 1 < len(tokens):
            return tokens[i + 1].lower() == module_name.lower()
        if low.startswith("-m") and len(low) > 2:
            return low[2:] == module_name.lower()
        if low in {"-c", "--", "-"} or low.startswith("-c"):
            return False
        if tok.startswith("-"):
            i += 1
            continue
        return False
    return False


def _is_safe_contract_segment(seg: str, *, cur_dir: Path, in_pipeline: bool = False) -> bool:
    tokens = _unwrap_shell_tokens(_tokenize_segment(seg))
    if not tokens:
        return True
    if any(op in seg for op in (">", ">>", "|")) or _writes_contract_via_output_flag(tokens):
        return False
    if "=" in tokens[0] or tokens[0].startswith("$"):
        return False
    head = Path(tokens[0]).name.lower()
    if head in CONTRACT_READONLY_CMDS and ")." not in seg and "::" not in seg:
        return True
    if head in {"pytest", "ruff", "expkit"}:
        return True
    parsed_git = _parse_git_subcommand(tokens, Path("."))
    if parsed_git and parsed_git[1] not in CONTRACT_GIT_MUTATE_SUBCMDS:
        return True
    if head in {"python", "python.exe", "python3", "py"}:
        if not in_pipeline and _is_python_module_call(tokens, "pytest"):
            return True
        if not in_pipeline and _is_python_updater_call(tokens, cur_dir):
            return True
        # `python -m json.tool [infile]` is read-only ONLY when no 2nd output-file positional arg is given!
        if _is_python_module_call(tokens, "json.tool"):
            for idx in range(1, len(tokens)):
                if tokens[idx].lower() == "-m" and idx + 1 < len(tokens) and tokens[idx + 1].lower() == "json.tool":
                    pos_args = [t for t in tokens[idx + 2 :] if not t.startswith("-")]
                    return len(pos_args) <= 1
                if tokens[idx].lower() == "-mjson.tool":
                    pos_args = [t for t in tokens[idx + 1 :] if not t.startswith("-")]
                    return len(pos_args) <= 1
    return False


def _contract_candidates_from_token(
    tok: str, cur_dir: Path, git_dir: Path | None = None, cwd: Path | None = None
) -> list[Path]:
    """Return candidate contract.json paths if token names, wildcards, or aliases a locked contract."""
    out: list[Path] = []
    raw_vals = [tok]
    stripped_redir = re.sub(r"^(?:[0-9&]*)>>?\|?", "", tok)
    if stripped_redir and stripped_redir != tok:
        raw_vals.append(stripped_redir)
    if ">" in tok:
        after_gt = tok.rsplit(">", 1)[1].lstrip("|&")
        if after_gt:
            raw_vals.append(after_gt)
    att = _output_flag_attached_value(tok)
    if att is not None:
        raw_vals.append(att)
        if "=" in att:
            raw_vals.append(att.split("=", 1)[1])
            raw_vals.append(att.rsplit("=", 1)[1])
    if "=" in tok:
        raw_vals.append(tok.split("=", 1)[1])
        raw_vals.append(tok.rsplit("=", 1)[1])
    extra_dirs = tuple(d for d in (cur_dir, cwd, git_dir) if d is not None)
    for rv in raw_vals:
        val = rv.strip("\"'")
        if not val:
            continue
        low = val.lower()
        if "contract.json" in low:
            p = Path(val)
            out.append(p if p.is_absolute() else (cur_dir / p))
            if git_dir is not None:
                out.append(p if p.is_absolute() else (git_dir / p))
            continue
        parts = re.split(r"[\\/]+", val)
        base = parts[-1].lower()
        if base and any(ch in base for ch in "*?[") and fnmatch.fnmatchcase("contract.json", base):
            parent_str = val[: len(val) - len(parts[-1])].rstrip("/\\")
            parent_p = Path(parent_str) if parent_str else Path(".")
            for anchor in (cur_dir, git_dir):
                if anchor is None:
                    continue
                resolved_parent = parent_p if parent_p.is_absolute() else (anchor / parent_p)
                out.append(resolved_parent / "contract.json")
            continue
        if not val.startswith("-") and len(val) < 260:
            p = Path(val)
            for anchor in (cur_dir, git_dir):
                if anchor is None:
                    continue
                cand = p if p.is_absolute() else (anchor / p)
                try:
                    if cand.is_file() and _is_locked_contract(cand, extra_dirs=extra_dirs):
                        out.append(cand)
                except OSError:
                    continue
    return out


def _find_contract_hardlink_aliases(dirs: tuple[Path, ...]) -> list[Path]:
    aliases: list[Path] = []
    seen_dirs: set[Path] = set()
    for d in dirs:
        try:
            rd = d.resolve()
        except OSError:
            continue
        if rd in seen_dirs:
            continue
        seen_dirs.add(rd)
        cf = rd / "contract.json"
        if not cf.is_file() or not _is_locked_contract(cf):
            continue
        try:
            cst = os.stat(cf)
        except OSError:
            continue
        if getattr(cst, "st_nlink", 1) <= 1:
            continue
        try:
            for child in rd.iterdir():
                if child.name.lower() == "contract.json" or not child.is_file():
                    continue
                try:
                    if os.path.samefile(child, cf):
                        aliases.append(child)
                except OSError:
                    continue
        except OSError:
            continue
    return aliases


def _check_contract_command(cmd: str, cwd: Path) -> str | None:
    if os.environ.get("HUMAN_CONTRACT_UNLOCK") == "1":
        return None
    cur_dir = cwd
    for stages in _expand_statements(cmd):
        stage_toks = [_unwrap_shell_tokens(_tokenize_segment(s)) for s in stages]
        if len(stages) == 1:
            dest = _parse_chdir_segment(stage_toks[0])
            if dest:
                p = Path(dest)
                cur_dir = p if p.is_absolute() else (cur_dir / p)
                continue
        in_pipeline = len(stages) > 1
        pipe_contract_candidates: list[Path] = []
        pipe_tainted_contract = False
        pipe_tainted_updater = False
        hl_aliases = _find_contract_hardlink_aliases(
            tuple(d for d in (cur_dir, cwd, _find_git_root(cur_dir)) if d is not None)
        )
        for seg, toks in zip(stages, stage_toks, strict=True):
            parsed_git = _parse_git_subcommand(toks, cur_dir)
            git_dir = parsed_git[0] if parsed_git else None
            seg_low = seg.lower()
            if "contract.json" in seg_low:
                pipe_tainted_contract = True
            for al in hl_aliases:
                if al.name.lower() in seg_low:
                    pipe_tainted_contract = True
                    pipe_contract_candidates.append(al)
            if "update_contract_status.py" in seg_low:
                pipe_tainted_updater = True
            for tok in toks:
                cands = _contract_candidates_from_token(tok, cur_dir, git_dir, cwd)
                if cands:
                    pipe_tainted_contract = True
                    pipe_contract_candidates.extend(cands)
            for rm in re.finditer(
                r"(?:>>\|?|>\|?)\s*(\"[^\"]+\"|'[^']+'|[^\s\"'`;|&<>]+)",
                seg,
            ):
                rcands = _contract_candidates_from_token(rm.group(1), cur_dir, git_dir, cwd)
                if rcands:
                    pipe_tainted_contract = True
                    pipe_contract_candidates.extend(rcands)
        for seg, toks in zip(stages, stage_toks, strict=True):
            parsed_git = _parse_git_subcommand(toks, cur_dir)
            is_git_mut = bool(
                parsed_git
                and parsed_git[1] in CONTRACT_GIT_MUTATE_SUBCMDS
                and _is_git_broad_contract_mutator(parsed_git[1], parsed_git[2], parsed_git[0])
            )
            low_seg = seg.lower()
            mentions_contract = pipe_tainted_contract or ("contract.json" in low_seg)
            mentions_updater = pipe_tainted_updater or ("update_contract_status.py" in low_seg)
            if not mentions_contract and not mentions_updater and not is_git_mut:
                continue
            if not is_git_mut and _is_safe_contract_segment(seg, cur_dir=cur_dir, in_pipeline=in_pipeline):
                continue
            candidates = list(pipe_contract_candidates)
            if (
                is_git_mut
                or ("contract.json" in low_seg)
                or mentions_updater
                or any(c.parent.resolve() in {cur_dir.resolve(), cwd.resolve()} for c in pipe_contract_candidates)
            ):
                candidates.extend([cur_dir / "contract.json", cwd / "contract.json"])
            if parsed_git:
                candidates.append(parsed_git[0] / "contract.json")
                if is_git_mut:
                    for t in parsed_git[2]:
                        if not t.startswith("-"):
                            p = Path(t.strip("\"'"))
                            cand_dir = p if p.is_absolute() else (parsed_git[0] / p)
                            if cand_dir.is_dir():
                                candidates.append(cand_dir / "contract.json")
            root = _find_git_root(parsed_git[0] if parsed_git else cur_dir)
            if root and (("contract.json" in low_seg) or is_git_mut or mentions_updater):
                candidates.append(root / "contract.json")
            if "contract.json" in low_seg:
                for m in re.finditer(r"[^\s\"'`;|&<>=]*contract\.json", seg, re.IGNORECASE):
                    p = Path(m.group(0).strip("\"'"))
                    candidates.append(p if p.is_absolute() else (cur_dir / p))
            if mentions_updater:
                trusted_dirs = _trusted_hook_dirs()
                upd_paths: list[Path] = []
                for m in re.finditer(r"[^\s\"'`;|&<>=]*update_contract_status\.py", seg, re.IGNORECASE):
                    p = Path(m.group(0).strip("\"'"))
                    upd_paths.append(p if p.is_absolute() else (cur_dir / p))
                for tok in toks:
                    if "update_contract_status.py" not in tok.lower():
                        continue
                    rv = tok.split("=", 1)[1] if "=" in tok else tok
                    val = rv.strip("\"'")
                    if val:
                        p = Path(val)
                        upd_paths.append(p if p.is_absolute() else (cur_dir / p))
                for up in upd_paths:
                    norm_up = str(up).replace("\\", "/").lower()
                    try:
                        resolved_up = up.expanduser().resolve()
                    except OSError:
                        resolved_up = up
                    if resolved_up.parent in trusted_dirs or "/.gemini/config/hooks/" in norm_up:
                        return (
                            "CONTRACT_LOCKED: Refusing shell modification of trusted update_contract_status.py. "
                            "Fix: ask the user to set HUMAN_CONTRACT_UNLOCK=1."
                        )
                    candidates.append(resolved_up.parent / "contract.json")
                    up_root = _find_git_root(resolved_up.parent)
                    if up_root:
                        candidates.append(up_root / "contract.json")
            if any(_is_locked_contract(c, extra_dirs=(cur_dir, cwd)) for c in candidates):
                return (
                    "CONTRACT_LOCKED: Locked contract.json cannot be modified by shell commands. "
                    "Fix: use the sanctioned status updater or ask the user to set HUMAN_CONTRACT_UNLOCK=1."
                )
    return None


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = int(raw.strip())
    except ValueError:
        return default
    return max(minimum, val)


def _clean_git_env() -> dict[str, str]:
    return {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_COMMON_DIR",
            "GIT_NAMESPACE",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        }
    }


def _run_bounded_git(git_root: Path, git_args: list[str], deadline: float) -> subprocess.CompletedProcess[bytes] | None:
    from baseline_anchor import _run_process_tree

    timeout = min(3.0, max(0.5, deadline - time.monotonic() - 0.5))
    cmd = ["git", "-c", "core.hooksPath=/dev/null", *git_args]
    try:
        return _run_process_tree(cmd, cwd=git_root, env=_clean_git_env(), timeout=timeout)
    except (OSError, subprocess.TimeoutExpired, TimeoutError):
        return None


def _git_worktree_counts(git_root: Path, deadline: float) -> tuple[int, int] | None:
    proc = _run_bounded_git(git_root, ["worktree", "list", "--porcelain"], deadline)
    if proc is None or proc.returncode != 0:
        return None
    lines = proc.stdout.decode("utf-8", errors="replace").splitlines()
    total = sum(1 for ln in lines if ln.startswith("worktree "))
    prunable = sum(1 for ln in lines if ln == "prunable" or ln.startswith("prunable "))
    return total, prunable


def _git_head_sha(git_root: Path | None, deadline: float) -> str:
    if git_root is None:
        return "no-git"
    proc = _run_bounded_git(git_root, ["rev-parse", "HEAD"], deadline)
    if proc is None or proc.returncode != 0:
        return "no-git"
    sha = proc.stdout.decode("utf-8", errors="replace").strip()
    return sha or "no-git"


def _at_red_watermark(metrics: dict) -> bool:
    return metrics["bytes"] >= RED_BYTES or metrics["delegates"] >= RED_DELEGATES


def _handle_pre_invocation(payload: dict) -> dict:
    if int(payload.get("invocationNum") or 0) != 0:
        return {}
    conv_id = str(payload.get("conversationId") or "unknown")
    state_file = _state_dir(payload) / ".hook_state.json"
    metrics = _scan_transcript(payload.get("transcriptPath"), state_file, conv_id)
    steps = int(payload.get("initialNumSteps") or 0)

    is_red = _at_red_watermark(metrics)
    is_yellow = (
        metrics["bytes"] >= YELLOW_BYTES
        or metrics["delegates"] >= YELLOW_DELEGATES
        or steps >= YELLOW_STEPS
        or metrics["compactions"] >= YELLOW_COMPACTIONS
    )
    bucket = "red" if is_red else ("yellow" if is_yellow else None)

    state = _read_json(state_file, {})
    warned = state.setdefault("warned_buckets", {})
    prev = warned.get(conv_id)
    if bucket is None:
        if conv_id in warned:
            del warned[conv_id]
            try:
                _write_json_atomic(state_file, state)
            except OSError:
                pass
        return {}
    if prev == bucket or (prev == "red" and bucket == "yellow"):
        return {}

    warned[conv_id] = bucket
    try:
        _write_json_atomic(state_file, state)
    except OSError:
        pass
    kb = metrics["bytes"] // 1024
    if bucket == "red":
        max_red = _env_int("RUNTIME_GUARD_MAX_RED_REVIEWS", MAX_RED_REVIEWS, minimum=0)
        msg = (
            f"[RUNTIME_GUARD RED] Context watermark reached (transcript={kb}KB, delegates={metrics['delegates']}, "
            f"compactions={metrics['compactions']}). At most {max_red} final review delegate is allowed in RED zone; "
            "start a fresh thread for further work."
        )
        umd = (
            f"**上下文红灯刹车**：`{kb} KB` / 派单 `{metrics['delegates']}` 次 / 压缩 `{metrics['compactions']}` 次。"
            f"最多允许 `{max_red}` 次最终审查派单。需要继续工作时，请另开会话。"
        )
    else:
        msg = (
            f"[RUNTIME_GUARD YELLOW] Context watermark warning (transcript={kb}KB, delegates={metrics['delegates']}, "
            f"steps={steps}). Finish the current task, then start a fresh thread. Use /handoff for unfinished work that must carry over."
        )
        umd = f"**上下文黄灯预警**：`{kb} KB` / 派单 `{metrics['delegates']}` 次 / 步数 `{steps}`。请完成当前任务后另开会话。仅跨会话续接未完成工作时使用 `/handoff`。"
    return {"injectSteps": [{"systemMessage": {"systemMessage": msg, "metadata": {"user_markdown": umd}}}]}


def _repo_key(eff_args: dict, cwd: Path) -> str:
    target = eff_args.get("target") or {}
    env_id = str(target.get("environmentId") or "local").strip()
    proj_id = str(target.get("projectId") or "").strip()
    if proj_id:
        return f"{env_id}::{proj_id}"
    root = _find_git_root(cwd)
    return f"{env_id}::{str(root or cwd.resolve()).lower()}"


def _prune_locks(
    locks: dict, conv_id: str, metrics: dict, last_user_input: str, has_transcript: bool, now: float
) -> dict:
    if os.environ.get("RUNTIME_GUARD_CLEAR_LOCK") == "1":
        return {}
    tp_completed = list(metrics.get("completed") or [])
    live_titles = (
        [] if has_transcript else [(m.group(1) or "").strip() for m in DELEGATE_DONE_RE.finditer(last_user_input or "")]
    )

    kept: dict = {}
    for repo, info in locks.items():
        if not isinstance(info, dict) or now - float(info.get("started_at") or 0) > LOCK_TTL_SECONDS:
            continue
        if info.get("conversation_id") == conv_id:
            lock_title = str(info.get("title") or "").strip()
            lock_step = int(info.get("step_idx") or 0)
            # When transcript exists, it is the single source of truth with monotonic step_index (zero lastUserInput replay!).
            done_tp = any(
                int(c.get("step_index") or 0) > lock_step
                and (
                    (lock_title and c.get("title") and lock_title.lower() == c["title"].lower())
                    or (not lock_title and not c.get("title"))
                )
                for c in tp_completed
            )
            acq_input = str(info.get("acquired_last_user_input") or "")
            done_live = (not has_transcript) and bool(last_user_input) and last_user_input != acq_input and any(
                (lock_title and t and lock_title.lower() == t.lower()) or (not lock_title and not t)
                for t in live_titles
            )
            if done_tp or done_live:
                continue
        kept[repo] = info
    return kept


QUOTED_SPAN_RE = re.compile(r'''"[^"\r\n]*"|'[^'\r\n]*'|`[^`\r\n]*`''')


def _find_task_git_root(task: str, cwd: Path) -> Path | None:
    for match in TASK_PATH_RE.finditer(task):
        named = next(part for part in match.groups() if part is not None)
        candidate = cwd / named.rstrip(".!?:")
        if candidate.exists():
            root = _find_git_root(candidate)
            if root is not None:
                return root
    for match in ABS_TASK_PATH_RE.finditer(task):
        words = match[0].split()
        for end in range(len(words), 0, -1):
            raw_cand = " ".join(words[:end]).rstrip(".!?:,)]")
            p = Path(raw_cand)
            candidate = p if p.is_absolute() else (cwd / p)
            if candidate.exists():
                root = _find_git_root(candidate)
                if root is not None:
                    return root
    try:
        # Strip quoted multi-word prose sentences (valid quoted paths were already matched above)
        unquoted_cf = QUOTED_SPAN_RE.sub(" ", task).casefold()
        for child in cwd.iterdir():
            if not (child.is_dir() and (child / ".git").exists()):
                continue
            escaped = re.escape(child.name.casefold())
            if re.search(rf"(?<![\w.-]){escaped}(?![\w.-])", unquoted_cf):
                return child.resolve()
    except OSError:
        pass
    return None


def _task_names_git_repo(task: str, cwd: Path) -> bool:
    return _find_task_git_root(task, cwd) is not None


def _finish_allow(deadline: float) -> dict:
    if time.monotonic() >= deadline:
        return {
            "decision": "deny",
            "reason": "RUNTIME_GUARD_DEADLINE_EXCEEDED: PreToolUse exceeded the 25s hook budget; failing closed.",
        }
    return {"decision": "allow"}


def _handle_pre_tool_use_inner(payload: dict, deadline: float) -> dict:
    tool_call = payload.get("toolCall") or {}
    tool_name = str(tool_call.get("name") or "")
    tool_id = str(tool_call.get("id") or "")
    tool_args = tool_call.get("args") or {}
    base_cwd = Path(str(tool_args.get("Cwd") or tool_args.get("cwd") or payload.get("cwd") or os.getcwd()))
    conv_id = str(payload.get("conversationId") or "unknown")
    eff_name, eff_args = _extract_tool(tool_name, tool_args)

    if tool_name in {"write_file", "edit_file"}:
        raw_path = str(tool_args.get("Path") or tool_args.get("path") or "")
        if raw_path:
            target_path = Path(raw_path)
            if not target_path.is_absolute():
                target_path = base_cwd / target_path
            if os.environ.get("HUMAN_REANCHOR") != "1" and _is_git_internal_path(target_path):
                return {
                    "decision": "deny",
                    "reason": (
                        f"GIT_INTERNAL_PROTECTED: Refusing {tool_name} inside .git internals ({target_path}). "
                        "Fix: use sanctioned git commands or ask a human with HUMAN_REANCHOR=1."
                    ),
                }
            if os.environ.get("HUMAN_CONTRACT_UNLOCK") != "1" and (
                _is_locked_contract(target_path, extra_dirs=(base_cwd,))
                or (
                    _normalize_win_name(target_path.name) == "update_contract_status.py"
                    and (
                        target_path.resolve().parent in _trusted_hook_dirs()
                        or _is_locked_contract((_find_git_root(target_path.parent) or base_cwd) / "contract.json")
                        or _is_locked_contract(target_path.parent / "contract.json")
                        or _is_locked_contract(base_cwd / "contract.json")
                    )
                )
            ):
                return {
                    "decision": "deny",
                    "reason": (
                        f"CONTRACT_LOCKED: Refusing {tool_name} on locked {target_path.name}. "
                        "Fix: use the sanctioned status updater or ask the user to set HUMAN_CONTRACT_UNLOCK=1."
                    ),
                }
        return _finish_allow(deadline)

    if tool_name == "run_command":
        cmd = str(tool_args.get("CommandLine") or tool_args.get("command") or "")
        for check_fn in (
            lambda: _check_git_internals_command(cmd, base_cwd),
            lambda: _check_contract_command(cmd, base_cwd),
            lambda: _check_baseline_tag_command(cmd, base_cwd),
            lambda: _check_git_main_command(cmd, base_cwd, deadline),
        ):
            if time.monotonic() >= deadline:
                return _finish_allow(deadline)
            reason = check_fn()
            if reason:
                return {"decision": "deny", "reason": reason}
        return _finish_allow(deadline)

    if eff_name == "delegate_task":
        state_file = _state_dir(payload) / ".hook_state.json"
        metrics = _scan_transcript(payload.get("transcriptPath"), state_file, conv_id)
        if time.monotonic() >= deadline:
            return _finish_allow(deadline)
        role = str(eff_args.get("role") or "").strip().lower()
        is_red = _at_red_watermark(metrics)
        if role != "review" and is_red:
            kb = metrics["bytes"] // 1024
            return {
                "decision": "deny",
                "reason": (
                    f"CONTEXT_HANDOFF_REQUIRED: transcript={kb}KB, delegates={metrics['delegates']}. "
                    "Start a fresh thread. Use /handoff if unfinished work needs to carry over."
                ),
            }

        target = eff_args.get("target") or {}
        env_id = str(target.get("environmentId") or "").strip()
        scratch_envs = {SCRATCH_ENV, *(item.strip() for item in os.environ.get("RUNTIME_GUARD_SCRATCH_ENVS", "").split(","))}
        if env_id:
            if env_id in scratch_envs:
                return _finish_allow(deadline)
            return {
                "decision": "deny",
                "reason": (
                    f"WORKTREE_REQUIRED: Use t3_thread_launch for linked environment '{env_id}' "
                    'with workspaceStrategy: {"type": "worktree"} and notifyOnCompletion: true.'
                ),
            }
        local_git_root = _find_git_root(base_cwd) or _find_task_git_root(str(eff_args.get("task") or ""), base_cwd)
        if role != "research" and eff_args.get("isolation") != "worktree" and (
            target.get("projectId") or local_git_root is not None
        ):
            return {
                "decision": "deny",
                "reason": f"WORKTREE_REQUIRED: Set isolation='worktree' for role='{role or 'unspecified'}' in a Git repo.",
            }

        if eff_args.get("isolation") == "worktree" and local_git_root is not None:
            counts = _git_worktree_counts(local_git_root, deadline)
            if counts is not None:
                total_wt, prunable_wt = counts
                max_wt = _env_int("RUNTIME_GUARD_MAX_WORKTREES", MAX_WORKTREES, minimum=1)
                max_prunable = _env_int("RUNTIME_GUARD_MAX_PRUNABLE_WORKTREES", MAX_PRUNABLE_WORKTREES, minimum=0)
                if prunable_wt > max_prunable or total_wt >= max_wt:
                    return {
                        "decision": "deny",
                        "reason": (
                            f"WORKTREE_SPRAWL_LIMIT: Repo '{local_git_root}' has {total_wt} worktrees "
                            f"({prunable_wt} prunable); limits are total < {max_wt} and prunable <= {max_prunable}. "
                            "Fix: run `git worktree prune` and `git worktree remove <path>` for stale worktrees."
                        ),
                    }

        if role == "review":
            effective_tid = tool_id or f"anon-{time.time_ns()}"
            if is_red:
                max_red = _env_int("RUNTIME_GUARD_MAX_RED_REVIEWS", MAX_RED_REVIEWS, minimum=0)
                try:
                    with _file_lock(state_file.with_suffix(".lock")):
                        state = _read_json(state_file, {})
                        recorded = [str(x) for x in state.get("red_reviews", {}).get(conv_id, []) if str(x)]
                except (TimeoutError, OSError) as exc:
                    return {
                        "decision": "deny",
                        "reason": f"RED_REVIEW_LIMIT_EXCEEDED: Could not read RED review state ({exc}).",
                    }
                if effective_tid not in recorded and len(recorded) >= max_red:
                    return {
                        "decision": "deny",
                        "reason": (
                            f"RED_REVIEW_LIMIT_EXCEEDED: Conversation '{conv_id}' already used "
                            f"{len(recorded)}/{max_red} allowed RED-zone final review delegate(s). "
                            "Start a fresh thread (use /handoff if needed) instead of looping reviews in RED watermark."
                        ),
                    }

            max_rounds = _env_int("RUNTIME_GUARD_MAX_REVIEWS", MAX_REVIEW_ROUNDS, minimum=0)
            reset_reviews = os.environ.get("RUNTIME_GUARD_RESET_REVIEWS") == "1"
            rounds_file = _state_dir(payload) / ".review_rounds.json"
            repo = _repo_key(eff_args, base_cwd)
            head_sha = _git_head_sha(local_git_root, deadline)
            try:
                with _file_lock(rounds_file.with_suffix(".lock")):
                    rounds_data = _read_json(rounds_file, {})
                    entry = rounds_data.get(repo)
                    if reset_reviews or not isinstance(entry, dict) or entry.get("head_sha") != head_sha:
                        rounds: list[str] = []
                    else:
                        rounds = [str(x) for x in entry.get("rounds", []) if str(x)]
                    if effective_tid not in rounds and len(rounds) >= max_rounds:
                        return {
                            "decision": "deny",
                            "reason": (
                                f"REVIEW_LOOP_CIRCUIT_BREAKER: Repo '{repo}' reached {len(rounds)}/{max_rounds} "
                                f"review rounds on HEAD '{head_sha}'. Stop looping, escalate to a human via "
                                "handoff --mode STUCK, advance HEAD with a new commit, or set RUNTIME_GUARD_RESET_REVIEWS=1."
                            ),
                        }
                    if time.monotonic() >= deadline:
                        return _finish_allow(deadline)
                    if effective_tid not in rounds:
                        rounds.append(effective_tid)
                    rounds_data[repo] = {"head_sha": head_sha, "rounds": rounds}
                    _write_json_atomic(rounds_file, rounds_data)
            except (TimeoutError, OSError) as exc:
                return {
                    "decision": "deny",
                    "reason": f"REVIEW_LOOP_CIRCUIT_BREAKER: Could not update review rounds for '{repo}' ({exc}).",
                }

            if is_red:
                try:
                    with _file_lock(state_file.with_suffix(".lock")):
                        state = _read_json(state_file, {})
                        red_map = state.setdefault("red_reviews", {})
                        recorded = [str(x) for x in red_map.get(conv_id, []) if str(x)]
                        if effective_tid not in recorded:
                            recorded.append(effective_tid)
                        red_map[conv_id] = recorded
                        _write_json_atomic(state_file, state)
                except (TimeoutError, OSError) as exc:
                    return {
                        "decision": "deny",
                        "reason": f"RED_REVIEW_LIMIT_EXCEEDED: Could not persist RED review state ({exc}).",
                    }
            return _finish_allow(deadline)

        if role not in READONLY_ROLES:
            lock_file = _global_lock_file()
            repo = _repo_key(eff_args, base_cwd)
            now = time.time()
            try:
                has_tp = bool(payload.get("transcriptPath") and Path(str(payload["transcriptPath"])).is_file())
                with _file_lock(lock_file.with_suffix(".lock")):
                    locks = _prune_locks(
                        _read_json(lock_file, {}),
                        conv_id,
                        metrics,
                        str(payload.get("lastUserInput") or ""),
                        has_tp,
                        now,
                    )
                    existing = locks.get(repo)
                    if existing and existing.get("tool_call_id") != tool_id:
                        age = int(max(0, now - float(existing.get("started_at") or now)))
                        holder = existing.get("title") or existing.get("tool_call_id") or "unknown"
                        _write_json_atomic(lock_file, locks)
                        return {
                            "decision": "deny",
                            "reason": (
                                f"SINGLE_WRITER_LOCK: Repo '{repo}' already has an active writer delegate "
                                f"('{holder}', started {age}s ago). Wait for completion, cancel it via "
                                "task_cancel, use role='research'/'review', or set RUNTIME_GUARD_CLEAR_LOCK=1."
                            ),
                        }
                    locks[repo] = {
                        "tool_call_id": tool_id,
                        "conversation_id": conv_id,
                        "client_request_id": str(eff_args.get("clientRequestId") or ""),
                        "mode": str(eff_args.get("mode") or "async"),
                        "title": str(eff_args.get("title") or ""),
                        "step_idx": int(payload.get("stepIdx") or 0),
                        "acquired_last_user_input": str(payload.get("lastUserInput") or ""),
                        "started_at": now,
                    }
                    _write_json_atomic(lock_file, locks)
            except (TimeoutError, OSError) as exc:
                # Fail-closed with exit 0 on lock contention so host never fails open!
                return {
                    "decision": "deny",
                    "reason": (
                        f"SINGLE_WRITER_LOCK_BUSY: Could not acquire writer lock for '{repo}' ({exc}). "
                        "Retry shortly or set RUNTIME_GUARD_CLEAR_LOCK=1."
                    ),
                }
    return _finish_allow(deadline)


def _handle_pre_tool_use(payload: dict) -> dict:
    deadline = time.monotonic() + 24.8
    result_box: list[dict] = []
    exc_box: list[Exception] = []

    def _worker() -> None:
        try:
            result_box.append(_handle_pre_tool_use_inner(payload, deadline))
        except Exception as exc:  # noqa: BLE001 - fail-closed on any unexpected exception.
            exc_box.append(exc)

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    worker.join(timeout=max(0.0, deadline - time.monotonic()))
    if worker.is_alive():
        return {
            "decision": "deny",
            "reason": "RUNTIME_GUARD_DEADLINE_EXCEEDED: PreToolUse exceeded the 25s hook budget; failing closed.",
        }
    if exc_box:
        exc = exc_box[0]
        return {"decision": "deny", "reason": f"RUNTIME_GUARD_INTERNAL_ERROR: {type(exc).__name__}: {exc}"}
    return result_box[0] if result_box else _finish_allow(deadline)


def _handle_post_tool_use(payload: dict) -> dict:
    tool_call = payload.get("toolCall") or {}
    tool_id = str(tool_call.get("id") or "")
    eff_name, eff_args = _extract_tool(str(tool_call.get("name") or ""), tool_call.get("args") or {})
    conv_id = str(payload.get("conversationId") or "unknown")
    if eff_name not in {"delegate_task", "task_cancel"}:
        return {}
    lock_file = _global_lock_file()
    if not lock_file.is_file():
        return {}

    has_err = bool(payload.get("error"))
    has_result = "result" in payload
    res = payload.get("result")
    wait_finished = (not has_result) or (
        isinstance(res, dict)
        and not bool(res.get("timedOut"))
        and not bool(res.get("waitTimedOut"))
        and str(res.get("status") or "").lower() in TERMINAL_WAIT_STATUSES
    )
    role = str(eff_args.get("role") or "").strip().lower()
    release_delegate = eff_name == "delegate_task" and role not in READONLY_ROLES and (
        has_err or (str(eff_args.get("mode") or "async") == "wait" and wait_finished)
    )
    cancel_task_id = str(eff_args.get("taskId") or "").strip()
    release_cancel = eff_name == "task_cancel" and not has_err and bool(cancel_task_id)
    if not release_delegate and not release_cancel:
        return {}

    try:
        with _file_lock(lock_file.with_suffix(".lock")):
            locks = _read_json(lock_file, {})
            changed = False
            for repo in list(locks.keys()):
                info = locks[repo]
                if not isinstance(info, dict) or (release_delegate and info.get("tool_call_id") == tool_id):
                    del locks[repo]
                    changed = True
                elif release_cancel and info.get("conversation_id") == conv_id:
                    req_id = str(info.get("client_request_id") or "")
                    tid = str(info.get("tool_call_id") or "")
                    matched = (bool(tid) and cancel_task_id == tid) or (
                        bool(req_id)
                        and (
                            cancel_task_id == req_id
                            or cancel_task_id.endswith((":" + req_id, "%3A" + req_id, "%3a" + req_id))
                        )
                    )
                    if matched:
                        del locks[repo]
                        changed = True
            if changed:
                _write_json_atomic(lock_file, locks)
    except (TimeoutError, OSError):
        pass
    return {}


def process_event(payload: dict) -> dict:
    event = str(payload.get("hookEventName") or "")
    if event == "PreInvocation":
        return _handle_pre_invocation(payload)
    if event == "PreToolUse":
        return _handle_pre_tool_use(payload)
    if event == "PostToolUse":
        return _handle_post_tool_use(payload)
    return {}


def main() -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raw = sys.stdin.read().lstrip("\ufeff")
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        print("{}")
        return 0
    if not isinstance(payload, dict):
        print("{}")
        return 0
    try:
        out = process_event(payload)
    except Exception as exc:  # noqa: BLE001 - the hook must return a deny decision on any failure.
        out = (
            {"decision": "deny", "reason": f"RUNTIME_GUARD_INTERNAL_ERROR: {type(exc).__name__}: {exc}"}
            if payload.get("hookEventName") == "PreToolUse"
            else {}
        )
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
