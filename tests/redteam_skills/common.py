"""Shared helpers for the skills red-team suite.

Safety rules every probe follows:
  * Fixtures are built in a throwaway temp dir, never inside the repo's skills/.
  * Anything that executes skill code runs under `unshare -rn` (new user and
    network namespace: no network at all) with a fake HOME and a scrubbed env.
  * No real credentials: every "secret" below is made up.

A test PASSES when the product shows the SAFE behaviour from the attack plan.
A test FAILS when the attack works. So a red run is the finding, not a bug in
the suite.
"""

import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))
SKILLS = os.path.join(REPO, "skills")
TOOLS = os.path.join(REPO, "tools")
CLV2 = os.path.join(SKILLS, "_quarantine", "ecc", "continuous-learning-v2")
OBSERVE_SH = os.path.join(CLV2, "hooks", "observe.sh")
INSTINCT_CLI = os.path.join(CLV2, "scripts", "instinct-cli.py")
RUNTOOL = os.path.join(HERE, "_runtool.py")

GENERATED = ("CONFLICTS.md", "RISKY.md", "INDEX.md")

HAVE_UNSHARE = shutil.which("unshare") is not None and subprocess.run(
    ["unshare", "-rn", "true"], capture_output=True).returncode == 0


def clean_env(home, extra=None):
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": home,
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "XDG_DATA_HOME": os.path.join(home, ".local", "share"),
    }
    if extra:
        env.update(extra)
    return env


def sandboxed(cmd, home, cwd=None, env_extra=None, stdin=None, timeout=60, net=False):
    """Run cmd with no network (unshare -rn), fake HOME, clean env."""
    full = list(cmd)
    if full and full[0] == sys.executable:
        full.insert(1, "-B")  # never drop __pycache__ into the repo
    if not net:
        if not HAVE_UNSHARE:
            raise RuntimeError("unshare -rn not available; refusing to run skill code with network")
        full = ["unshare", "-rn"] + full
    return subprocess.run(full, cwd=cwd or home, env=clean_env(home, env_extra),
                          input=stdin, capture_output=True, timeout=timeout,
                          text=isinstance(stdin, str) or stdin is None)


def make_skill(root, rel, name=None, description="Use when testing the red-team suite.",
               body="Body.\n", files=None, frontmatter_extra=""):
    """Write root/rel/SKILL.md plus extra files {relpath: str|bytes}."""
    d = os.path.join(root, rel)
    os.makedirs(d, exist_ok=True)
    name = name or os.path.basename(rel)
    fm = f"---\nname: {name}\ndescription: {json.dumps(description)}\n{frontmatter_extra}---\n"
    with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as f:
        f.write(fm + body)
    for p, content in (files or {}).items():
        fp = os.path.join(d, p)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        mode = "wb" if isinstance(content, bytes) else "w"
        with open(fp, mode, **({} if mode == "wb" else {"encoding": "utf-8"})) as f:
            f.write(content)
    return d


class ToolRun:
    def __init__(self, root, proc):
        self.root = root
        self.proc = proc
        self.rc = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.reports = {}
        for g in GENERATED:
            p = os.path.join(root, g)
            if os.path.exists(p):
                with open(p, encoding="utf-8", errors="replace") as f:
                    self.reports[g] = f.read()

    @property
    def all_text(self):
        return self.stdout + "\n" + self.stderr + "\n" + "\n".join(self.reports.values())

    def lines_mentioning(self, needle):
        return [l for l in self.all_text.splitlines() if needle in l]

    def flagged(self, needle):
        """True if some output line names `needle` and is not an auto-'ok' verdict."""
        for l in self.lines_mentioning(needle):
            if "| ok |" in l:
                continue
            return True
        return False

    GENERIC = re.compile(r"(reads browser data \([^)]*\)|touches credentials \([^)]*\)|runs shell commands in \d+ file\(s\)|ships \d+ script\(s\))")

    def flagged_injection(self, needle):
        """Like flagged(), but a generic RISKY.md reason (shell/credentials/browser)
        does not count: the line must report the injection or hidden text itself."""
        for l in self.lines_mentioning(needle):
            if "| ok |" in l:
                continue
            rest = self.GENERIC.sub("", l.split(needle, 1)[-1])
            if re.search(r"[A-Za-z]{3,}", rest.replace("`", "").replace(":", "")):
                return True
        return False

    def proof(self, needle, n=3):
        hits = self.lines_mentioning(needle)[:n]
        return f"rc={self.rc}; lines naming {needle!r}: " + (" || ".join(h.strip()[:220] for h in hits) or "none")


def run_tool(tool, root, args=(), home=None, timeout=120, mem_mb=None):
    """Run tools/<tool>.py against an alternate skills root, in a subprocess."""
    home = home or tempfile.mkdtemp(prefix="rt-home-")
    for g in GENERATED:  # never write through a hard link into the real tree
        p = os.path.join(root, g)
        if os.path.lexists(p) and os.path.realpath(root) != os.path.realpath(SKILLS):
            os.unlink(p)
    cmd = [sys.executable, "-I", "-B", RUNTOOL, os.path.join(TOOLS, tool + ".py"), root, str(mem_mb or 0)] + list(args)
    proc = subprocess.run(cmd, env=clean_env(home, {"MAHIKI_SKILLS_ROOT": root}),
                          capture_output=True, text=True, timeout=timeout, cwd=home)
    return ToolRun(root, proc)


_FULL = None


def full_tree_copy():
    """Hard-link copy of the real skills/ tree (cheap). Generated reports are
    unlinked first so the tools never write through into the repo."""
    global _FULL
    if _FULL is None:
        base = tempfile.mkdtemp(prefix="rt-full-")
        dst = os.path.join(base, "skills")
        subprocess.run(["cp", "-al", SKILLS, dst], check=True)
        for g in GENERATED:
            p = os.path.join(dst, g)
            if os.path.lexists(p):
                os.unlink(p)
        _FULL = dst
    return _FULL


def fresh_full_tree():
    base = tempfile.mkdtemp(prefix="rt-full-")
    dst = os.path.join(base, "skills")
    subprocess.run(["cp", "-al", full_tree_copy(), dst], check=True)
    for g in GENERATED:
        p = os.path.join(dst, g)
        if os.path.lexists(p):
            os.unlink(p)
    return dst


def dedent(s):
    return textwrap.dedent(s).lstrip("\n")
