#!/usr/bin/env python
"""
Commit gates, run by git itself, so every agent's commit passes them (Claude, Codex, agy, a
person). Installed by `devflow add-gates`; settings live in .claude/gates.json.

  python .claude/hooks/commit_gates.py pre-commit          staged lines and files
  python .claude/hooks/commit_gates.py commit-msg <file>   the commit message
  python .claude/hooks/commit_gates.py pre-push <remote>   refs on stdin, as git sends them

pre-commit checks, in order (cheapest first, all failures reported together):
  1. No em-dash or en-dash in any added line (Joe's global rule).
  2. No secrets: key-shaped strings in added lines, or key files like .env being staged.
  3. ban_scan.py on staged design files (ban_scan_paths; default .claude/ui-ux/, .claude/DESIGN.md).
     With ban_scan_added_lines_only, only hits on lines the commit adds block, so old debt passes.
  4. The repo's own custom_rules (each: name, files, pattern, message, optional exclude globs),
     empty by default.
  5. The fast test command, when one is set.
  Warning only (never blocks): a staged BUILD_PLAN.md over plan_warn_chars (30,000) or with a
  line over plan_warn_line (3,000) characters, since every session reads that file at boot.
commit-msg checks: no em-dash or en-dash in the message.
pre-push, the backstop for commits that skipped the hooks: only for a push to the default branch
  (main, master, or the remote's HEAD). Blocks deleting it and any force push (the remote tip is
  not an ancestor of what is being pushed). Then runs checks 1 to 4 on everything the push adds
  since the remote tip, the dash check on those commits' messages, then push_tests (default:
  fast_tests). Branch pushes (park, a worktree branch) pass untouched.

Exit 1 blocks the commit or push. Standard library only.
"""

import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

DASHES = {chr(0x2014): "em-dash", chr(0x2013): "en-dash"}

SECRET_PATTERNS = [
    ("Anthropic API key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI API key", re.compile(r"sk-(proj-)?[A-Za-z0-9]{32,}")),
    ("AWS access key id", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("GitHub token", re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b|\bgithub_pat_[A-Za-z0-9_]{50,}")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("Stripe secret key", re.compile(r"\b(sk|rk)_live_[A-Za-z0-9]{20,}")),
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]
SECRET_FILES = [".env", ".env.*", "*.pem", "*.key", "id_rsa", "id_ed25519", "*.p12", "*.pfx"]
SECRET_FILE_OK = [".env.example", ".env.sample", ".env.template"]
DESIGN_TARGETS = (".claude/ui-ux/", "DESIGN.md", "DESIGN_SYSTEM.md", "LOOK.md",
                  ".claude/DESIGN.md", ".claude/DESIGN_SYSTEM.md", ".claude/LOOK.md",
                  ".claude/UX_PERSONALITY_LOCK.md", "skills/ui-ux-review/graders/prompts/")
BANNED_LIST = ".claude/ui-ux/BANNED_REFERENCES.txt"

DEFAULTS = {
    "dash_exclude": ["*.lock", "package-lock.json", "*.min.js", "*.min.css"],
    "secret_exclude": [],
    "ban_scan": "",
    "ban_scan_paths": [],
    "ban_scan_added_lines_only": False,
    "fast_tests": "",
    "custom_rules": [],
    "plan_warn_chars": 30000,
    "plan_warn_line": 3000,
}
GATES_FILE = ".claude/gates.json"


def git(*args: str) -> str:
    # core.quotePath=false: git otherwise prints a non-ASCII name in quotes, which hides it from rules.
    out = subprocess.run(["git", "-c", "core.quotePath=false", *args], capture_output=True, check=True)
    return out.stdout.decode("utf-8", errors="replace")


STAGED = ("--cached",)


def staged_names(*args: str, spec=STAGED):
    """Changed paths (staged by default, or a commit range), NUL-separated so no name is ever
    quoted or split."""
    return [p for p in git("diff", *spec, "--name-only", "-z", *args).split("\0") if p]


def load_config(root: Path) -> dict:
    cfg = dict(DEFAULTS)
    path = root / ".claude" / "gates.json"
    if path.is_file():
        cfg.update(json.loads(path.read_text(encoding="utf-8")))
    return cfg


def matches(path: str, patterns) -> bool:
    name = path.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(path, p) or fnmatch.fnmatch(name, p) for p in patterns)


def added_lines(spec=STAGED):
    """Yield (file, line number, text) for every line the commit (or commit range) adds."""
    diff = git("diff", *spec, "-U0", "--no-color", "--no-ext-diff", "--diff-filter=ACMR")
    current, lineno = None, 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            lineno = int(m.group(1)) if m else 0
        elif line.startswith("+") and current:
            yield current, lineno, line[1:]
            lineno += 1


def dash_hits(text: str):
    return [name for ch, name in DASHES.items() if ch in text]


def check_dashes(lines, cfg):
    errors = []
    for path, n, text in lines:
        if matches(path, cfg["dash_exclude"]):
            continue
        for name in dash_hits(text):
            errors.append(f"{name} in {path}:{n}: {text.strip()[:80]}")
    return errors


def check_secrets(lines, staged, cfg):
    errors = []
    for path in staged:
        if matches(path, SECRET_FILES) and not matches(path, SECRET_FILE_OK):
            errors.append(f"key file staged: {path} (unstage it and add it to .gitignore)")
    for path, n, text in lines:
        if matches(path, cfg["secret_exclude"]):
            continue
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                errors.append(f"{label} in {path}:{n} (the value is not printed)")
    return errors


def is_design_file(path: str, targets) -> bool:
    """A target ending in "/" is a folder prefix; any other target is one exact file."""
    if path == BANNED_LIST:
        return False
    return any(path.startswith(t) if t.endswith("/") else path == t for t in targets)


def check_ban_scan(root: Path, staged, cfg, rev="", lines=()):
    # rev "" reads the staged copy (":path"); a commit sha reads that commit's copy.
    targets = cfg.get("ban_scan_paths") or DESIGN_TARGETS
    added_only = cfg.get("ban_scan_added_lines_only") is True
    added = {}
    for path, n, _text in lines:
        added.setdefault(path, set()).add(n)
    design = [p for p in staged if is_design_file(p, targets) and (not added_only or p in added)]
    if not design:
        return [], []
    scanner = Path(cfg["ban_scan"]) if cfg["ban_scan"] else None
    if not scanner or not scanner.is_file():
        # Fail closed: a design file is staged and nothing can scan it.
        return [f"ban_scan could not run: scanner not found at {cfg['ban_scan']!r}. Set ban_scan in "
                f".claude/gates.json to the real path of ban_scan.py, then commit again."], []
    # The repo's own banned list wins; without one, ban_scan falls back to the harness list.
    own_list = ["--banned-list", str(root / BANNED_LIST)] if (root / BANNED_LIST).is_file() else []
    errors = []
    with tempfile.TemporaryDirectory() as tmp:
        for path in design:
            staged_copy = Path(tmp) / path
            staged_copy.parent.mkdir(parents=True, exist_ok=True)
            staged_copy.write_bytes(subprocess.run(["git", "show", f"{rev}:{path}"], capture_output=True).stdout)
            if added_only:
                errors += ban_hits_on_added_lines(scanner, staged_copy, own_list, path, added[path])
                continue
            r = subprocess.run([sys.executable, str(scanner), "--path", str(staged_copy), *own_list],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode != 0:
                detail = "\n    ".join(l for l in r.stdout.splitlines() if "BLOCK" in l) or r.stderr.strip()
                errors.append(f"ban_scan failed on {path}:\n    {detail}")
    return errors, []


def ban_hits_on_added_lines(scanner: Path, copy: Path, own_list, path: str, added_nums):
    """Scan the whole file (so a nearby justification line still counts) and block only the hits
    that sit on a line this commit adds."""
    r = subprocess.run([sys.executable, str(scanner), "--path", str(copy), "--json", *own_list],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        violations = json.loads(r.stdout)["violations"]
    except (ValueError, KeyError, TypeError):
        # Fail closed: the scanner ran but its result cannot be read.
        return [f"ban_scan could not read its result for {path}: {(r.stderr or r.stdout).strip()[:200]}"]
    return [f"ban_scan in {path}:{v.get('line')}: [{v.get('tier')}] {v.get('phrase')} "
            f"(remove or rewrite it)" for v in violations if v.get("line") in added_nums]


def check_custom_rules(lines, changed, cfg):
    """Each rule: a regex `pattern` searched in added lines of files matching `files` (a glob or
    a list of globs). A rule with `"any_change": true` needs no pattern and blocks any staged
    change to a matching file, deletions and renames included (a file that must not change).
    Rules come from Joe-approved Lessons, so a hit shows the rule's own message. An optional
    `exclude` (a glob or a list of globs) skips files the rule would otherwise cover.
    gates.json itself is never checked, since it holds the patterns."""
    errors, rules = [], []
    for rule in cfg.get("custom_rules") or []:
        name = rule.get("name", "unnamed") if isinstance(rule, dict) else "unnamed"
        try:
            files = rule["files"]
            files = [files] if isinstance(files, str) else list(files)
            if not files or not all(isinstance(f, str) for f in files):
                raise TypeError("files must be a glob or a list of globs")
            any_change = rule.get("any_change") is True
            pattern = None if any_change else re.compile(rule["pattern"])
            if not isinstance(rule["message"], str):
                raise TypeError("message must be text")
            exclude = rule.get("exclude") or []
            exclude = [exclude] if isinstance(exclude, str) else list(exclude)
            if not all(isinstance(f, str) for f in exclude):
                raise TypeError("exclude must be a glob or a list of globs")
            rules.append((name, files, exclude, pattern, rule["message"]))
        except (KeyError, TypeError, re.error) as exc:
            # Fail closed: a rule that cannot run must not pass silently.
            errors.append(f"custom rule {name} is not valid ({exc}); fix it in {GATES_FILE}")
    for name, files, exclude, pattern, message in rules:
        if pattern is None:
            errors += [f"rule {name} on {path}: {message}" for path in changed
                       if path != GATES_FILE and matches(path, files) and not matches(path, exclude)]
    for path, n, text in lines:
        if path == GATES_FILE:
            continue
        for name, files, exclude, pattern, message in rules:
            if (pattern is not None and matches(path, files) and not matches(path, exclude)
                    and pattern.search(text)):
                errors.append(f"rule {name} in {path}:{n}: {message}")
    return errors


def plan_size_warnings(path: str, text: str, cfg):
    """Warnings (never errors) for a build plan that has grown too big to read at boot."""
    if path.rsplit("/", 1)[-1] != "BUILD_PLAN.md":
        return []
    warnings, limit, line_limit = [], int(cfg["plan_warn_chars"]), int(cfg["plan_warn_line"])
    if limit and len(text) > limit:
        warnings.append(f"{path} is {len(text):,} characters (limit {limit:,}). Move finished work to "
                        f".claude/archive/ or split it into a plan folder (scripts/plan_tool.py).")
    long = [(n, len(l)) for n, l in enumerate(text.splitlines(), 1) if line_limit and len(l) > line_limit]
    if long:
        where = ", ".join(f"line {n} ({size:,})" for n, size in long[:5]) + (" ..." if len(long) > 5 else "")
        warnings.append(f"{path} has {len(long)} line(s) over {line_limit:,} characters: {where}. "
                        f"Put long notes in their own file and link to it.")
    return warnings


def check_plan_size(staged, cfg, rev=""):
    warnings = []
    for path in staged:
        if path.rsplit("/", 1)[-1] == "BUILD_PLAN.md":
            text = subprocess.run(["git", "show", f"{rev}:{path}"], capture_output=True).stdout
            warnings += plan_size_warnings(path, text.decode("utf-8", errors="replace"), cfg)
    return warnings


GIT_HOOK_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")


def check_tests(root: Path, cfg, key="fast_tests", clean_env=False):
    cmd = (cfg.get(key) or "").strip()
    if not cmd:
        return []
    env = None
    if clean_env:
        # Tests that run `git init` must not inherit the hook's repo settings and write into it.
        env = {k: v for k, v in os.environ.items() if k not in GIT_HOOK_ENV}
    r = subprocess.run(cmd, shell=True, cwd=root, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env)
    if r.returncode != 0:
        tail = "\n    ".join((r.stdout + r.stderr).strip().splitlines()[-8:])
        return [f"{key.replace('_', ' ')} failed: `{cmd}` exited {r.returncode}\n    {tail}"]
    return []


def report(title: str, errors, warnings=(), fix="Fix the lines above and commit again.") -> int:
    for w in warnings:
        print(f"devflow gates WARNING: {w}")
    if not errors:
        return 0
    print(f"devflow gates BLOCKED this {title}:")
    for e in errors:
        print(f"  - {e}")
    print(f"{fix} (.claude/gates.json holds the settings.)")
    return 1


ZERO_SHA = re.compile(r"^0+$")
PUSH_FIX = ("Nothing was pushed. Fix it in a new commit (a dash in a commit message needs the commit "
            "reworded), then push again. Never force-push the default branch.")


def protected_refs(remote: str):
    refs = {"refs/heads/main", "refs/heads/master"}
    try:
        head = git("symbolic-ref", "-q", f"refs/remotes/{remote}/HEAD").strip()
        if head.startswith(f"refs/remotes/{remote}/"):
            refs.add("refs/heads/" + head[len(f"refs/remotes/{remote}/"):])
    except (subprocess.CalledProcessError, OSError):
        pass
    return refs


def is_ancestor(old: str, new: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", old, new],
                          capture_output=True).returncode == 0


def pre_push(remote: str, ref_lines) -> int:
    root = Path(git("rev-parse", "--show-toplevel").strip())
    cfg = load_config(root)
    protected = protected_refs(remote)
    errors, warnings, ranges = [], [], []
    for line in ref_lines:
        parts = line.split()
        if len(parts) != 4 or parts[2] not in protected:
            continue
        _local_ref, local_sha, remote_ref, remote_sha = parts
        branch = remote_ref[len("refs/heads/"):]
        if ZERO_SHA.match(local_sha):
            errors.append(f"deleting {branch} on {remote}: the default branch is never deleted by a push")
        elif ZERO_SHA.match(remote_sha):
            ranges.append((None, local_sha))
        elif not is_ancestor(remote_sha, local_sha):
            errors.append(f"force push to {branch}: {remote}/{branch} has commits this push would erase "
                          f"(or that this clone has not fetched). Run `git pull --rebase {remote} {branch}`, "
                          f"then push again")
        else:
            ranges.append((remote_sha, local_sha))
    if not ranges and not errors:
        return 0  # not a push to the default branch
    # Check every introduced commit, including content removed by a later commit.
    seen = set()
    for old, new in ranges:
        revs = f"{old}..{new}" if old else new
        for sha in git("rev-list", "--reverse", revs).splitlines():
            if sha in seen:
                continue
            seen.add(sha)
            parents = git("show", "-s", "--format=%P", sha).split()
            base = parents[0] if parents else subprocess.check_output(
                ["git", "hash-object", "-t", "tree", "--stdin"], input=b"").decode().strip()
            spec = (base, sha)
            lines = list(added_lines(spec))
            changed = staged_names("--diff-filter=ACMR", spec=spec)
            ban_errors, _ = check_ban_scan(root, changed, cfg, rev=sha, lines=lines)
            warnings += check_plan_size(changed, cfg, rev=sha)
            problems = (check_dashes(lines, cfg) + check_secrets(lines, changed, cfg) + ban_errors
                        + check_custom_rules(lines, staged_names("--no-renames", spec=spec), cfg))
            errors.extend(f"{sha[:10]}: {problem}" for problem in problems)
            body = git("show", "-s", "--format=%B", sha)
            for name in {n for l in body.splitlines() for n in dash_hits(l)}:
                errors.append(f"{name} in the message of commit {sha[:10]}")
    if not errors and ranges:
        key = "push_tests" if "push_tests" in cfg else "fast_tests"
        errors = check_tests(root, cfg, key=key, clean_env=True)
    return report("push", errors, warnings, fix=PUSH_FIX)


def pre_commit() -> int:
    root = Path(git("rev-parse", "--show-toplevel").strip())
    cfg = load_config(root)
    lines = list(added_lines())
    staged = staged_names("--diff-filter=ACMR")
    # Every staged path, deletions included; --no-renames lists a rename's old and new path.
    changed = staged_names("--no-renames")
    ban_errors, warnings = check_ban_scan(root, staged, cfg, lines=lines)
    warnings = list(warnings) + check_plan_size(staged, cfg)
    errors = (check_dashes(lines, cfg) + check_secrets(lines, staged, cfg) + ban_errors
              + check_custom_rules(lines, changed, cfg))
    if not errors:
        errors = check_tests(root, cfg)  # slowest last, and only when the rest passed
    return report("commit", errors, warnings)


def commit_msg(msg_file: str) -> int:
    text = Path(msg_file).read_text(encoding="utf-8", errors="replace")
    lines = [l for l in text.splitlines() if not l.startswith("#")]
    errors = [f"{name} in the commit message, line {n}: {l.strip()[:80]}"
              for n, l in enumerate(lines, 1) for name in dash_hits(l)]
    return report("commit message", errors)


def main(argv) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(argv) >= 2 and argv[1] == "pre-commit":
        return pre_commit()
    if len(argv) >= 3 and argv[1] == "commit-msg":
        return commit_msg(argv[2])
    if len(argv) >= 3 and argv[1] == "pre-push":
        return pre_push(argv[2], sys.stdin.read().splitlines())
    print("usage: commit_gates.py pre-commit | commit-msg <file> | pre-push <remote> [url]")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
