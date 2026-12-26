#!/usr/bin/env python3
"""Test suite for tnpkg, the minimal package manager for Tenaxo.

Run it from the project root:

    python3 tools/test_tnpkg.py

It prints "TNPKG OK" at the end and exits with code 1 if anything fails.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TNPKG = os.path.join(HERE, "tnpkg.py")
TENAXO = os.path.join(ROOT, "tenaxo.py")

UTIL_SRC = "pub pure fn doble(x: Int) -> Int {\n    return x * 2\n}\n"
SUB_SRC = "pub pure fn uno() -> Int {\n    return 1\n}\n"

FAILURES = []
CHECKS = 0


# --- tiny test harness --------------------------------------------------------


def check(cond: bool, label: str) -> bool:
    """Record a check; returns True when it passed."""
    global CHECKS
    CHECKS += 1
    if not cond:
        FAILURES.append(label)
        print(f"FAIL: {label}")
        return False
    print(f"  ok: {label}")
    return True


def run_tnpkg(cwd: str, *args, env_extra=None, allow_local=False):
    """Run tnpkg in `cwd`; returns the CompletedProcess."""
    env = dict(os.environ)
    env.pop("TNPKG_ALLOW_LOCAL", None)
    if allow_local:
        env["TNPKG_ALLOW_LOCAL"] = "1"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, TNPKG] + list(args),
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=180,
    )


def git(repo: str, *args):
    """Run git inside `repo` with a fixed identity (no global config needed)."""
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
         "-c", "commit.gpgsign=false"] + list(args),
        cwd=repo,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
        check=True,
    )


def make_repo(base: str, name: str, with_symlink: bool = False, with_big: bool = False,
              with_bad_dir: bool = False) -> str:
    """Create a local git repository with two .tnax files; returns its path."""
    repo = os.path.join(base, name)
    os.makedirs(os.path.join(repo, "sub"), exist_ok=True)
    with open(os.path.join(repo, "util.tnax"), "w", encoding="utf-8") as fh:
        fh.write(UTIL_SRC)
    with open(os.path.join(repo, "sub", "otro.tnax"), "w", encoding="utf-8") as fh:
        fh.write(SUB_SRC)
    if with_big:
        # Bigger than the 1_000_000 byte limit of a Tenaxo module.
        with open(os.path.join(repo, "grande.tnax"), "w", encoding="utf-8") as fh:
            fh.write("// pad\n" * 200_000)
    if with_bad_dir:
        # A folder whose name is not a valid Tenaxo path component.
        os.makedirs(os.path.join(repo, ".hidden"), exist_ok=True)
        with open(os.path.join(repo, ".hidden", "u.tnax"), "w", encoding="utf-8") as fh:
            fh.write(UTIL_SRC)
    git(repo, "init")
    git(repo, "add", "-A")
    if with_symlink:
        # A .tnax that is a symbolic link must be rejected by `add`.
        os.symlink("util.tnax", os.path.join(repo, "enlace.tnax"))
        git(repo, "add", "-A")
    git(repo, "commit", "-m", "initial")
    return repo


def read_lock(project: str) -> dict:
    with open(os.path.join(project, "tenaxo.lock"), "r", encoding="utf-8") as fh:
        return json.load(fh)


# --- the test -----------------------------------------------------------------


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="tnpkg-test-")
    try:
        repo = make_repo(tmp, "repo")
        project = os.path.join(tmp, "proyecto")
        os.makedirs(project, exist_ok=True)

        # --- add -----------------------------------------------------------
        print("[add]")
        proc = run_tnpkg(project, "add", repo, "--as", "milib", allow_local=True)
        check(proc.returncode == 0,
              f"add exits 0 (rc={proc.returncode}, err={proc.stderr.decode()[:200]})")
        check(os.path.isfile(os.path.join(project, "deps", "milib", "util.tnax")),
              "deps/milib/util.tnax exists")
        check(os.path.isfile(os.path.join(project, "deps", "milib", "sub", "otro.tnax")),
              "deps/milib/sub/otro.tnax exists")

        lock = read_lock(project)
        pkg = lock.get("packages", {}).get("milib", {})
        check(bool(pkg), "lock has the 'milib' package")
        check(pkg.get("url") == repo, "lock url matches the repo path")
        check(pkg.get("ref") is None, "lock ref is null")
        check(isinstance(pkg.get("commit"), str) and len(pkg.get("commit", "")) >= 40,
              "lock has the commit sha")
        files = pkg.get("files", {})
        check("milib/util.tnax" in files and "milib/sub/otro.tnax" in files,
              "lock lists both files with their sha256")
        check(all(len(v) == 64 for v in files.values()), "lock hashes are sha256 hex")

        # --- the program runs ----------------------------------------------
        print("[run]")
        with open(os.path.join(project, "main.tnax"), "w", encoding="utf-8") as fh:
            fh.write('import "deps/milib/util.tnax"\n\nfn main() {\n    print(util.doble(21))\n}\n')
        proc = subprocess.run(
            [sys.executable, TENAXO, "run", "main.tnax"],
            cwd=project, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180,
        )
        out = proc.stdout.decode()
        check(proc.returncode == 0,
              f"tenaxo run exits 0 (rc={proc.returncode}, err={proc.stderr.decode()[:300]})")
        check(out.strip() == "42", f"tenaxo run prints 42 (got {out.strip()!r})")

        # --- verify --------------------------------------------------------
        print("[verify]")
        proc = run_tnpkg(project, "verify")
        check(proc.returncode == 0, f"verify exits 0 (err={proc.stderr.decode()[:200]})")
        check(proc.stdout.decode().strip() == "OK", "verify prints OK")

        # A modified file must break the verification.
        util = os.path.join(project, "deps", "milib", "util.tnax")
        with open(util, "a", encoding="utf-8") as fh:
            fh.write("\n")
        proc = run_tnpkg(project, "verify")
        check(proc.returncode == 1, f"verify fails after a change (rc={proc.returncode})")
        check(b"changed" in proc.stderr or b"milib/util.tnax" in proc.stderr,
              "verify reports the changed file")

        # --- install -------------------------------------------------------
        print("[install]")
        shutil.rmtree(os.path.join(project, "deps"), ignore_errors=True)
        proc = run_tnpkg(project, "install", allow_local=True)
        check(proc.returncode == 0,
              f"install exits 0 (rc={proc.returncode}, err={proc.stderr.decode()[:300]})")
        check(os.path.isfile(os.path.join(project, "deps", "milib", "util.tnax")),
              "install re-creates deps/milib/util.tnax")
        proc = run_tnpkg(project, "verify")
        check(proc.returncode == 0, f"verify is OK again after install (err={proc.stderr.decode()[:200]})")
        check(proc.stdout.decode().strip() == "OK", "verify prints OK after install")

        # --- an extra .tnax must be reported by verify ----------------------
        print("[extra]")
        extra = os.path.join(project, "deps", "milib", "extra.tnax")
        with open(extra, "w", encoding="utf-8") as fh:
            fh.write("// extra\n")
        proc = run_tnpkg(project, "verify")
        check(proc.returncode == 1, f"verify fails with an extra .tnax (rc={proc.returncode})")
        check(b"extra" in proc.stderr, "verify reports the extra file")
        os.unlink(extra)
        proc = run_tnpkg(project, "verify")
        check(proc.returncode == 0, "verify is OK again once the extra file is gone")

        # --- add must not overwrite an existing package ---------------------
        print("[exists]")
        proc = run_tnpkg(project, "add", repo, "--as", "milib", allow_local=True)
        check(proc.returncode == 1, f"add over an existing package fails (rc={proc.returncode})")
        proc = run_tnpkg(project, "add", repo, "--as", "milib", "--force", allow_local=True)
        check(proc.returncode == 0, f"add --force overwrites (rc={proc.returncode})")

        # --- the default name comes from the URL ---------------------------
        print("[name]")
        proc = run_tnpkg(project, "add", repo, allow_local=True)
        check(proc.returncode == 0,
              f"add without --as exits 0 (rc={proc.returncode}, err={proc.stderr.decode()[:200]})")
        check(os.path.isdir(os.path.join(project, "deps", "repo")),
              "the default name is the last URL component")
        proc = run_tnpkg(project, "remove", "repo")
        check(proc.returncode == 0, "remove of the default-named package exits 0")

        # --- a file over the size limit must be rejected --------------------
        print("[size]")
        bigrepo = make_repo(tmp, "repo_big", with_big=True)
        proc = run_tnpkg(project, "add", bigrepo, "--as", "grande", allow_local=True)
        check(proc.returncode == 1, f"add of an oversized .tnax fails (rc={proc.returncode})")
        check(not os.path.exists(os.path.join(project, "deps", "grande")),
              "deps/grande does not exist after the failed add")

        # --- an invalid path component must be rejected --------------------
        print("[path]")
        badrepo = make_repo(tmp, "repo_bad", with_bad_dir=True)
        proc = run_tnpkg(project, "add", badrepo, "--as", "malo", allow_local=True)
        check(proc.returncode == 1, f"add of an invalid path fails (rc={proc.returncode})")
        check(not os.path.exists(os.path.join(project, "deps", "malo")),
              "deps/malo does not exist after the failed add")

        # --- a symlinked .tnax must be rejected ----------------------------
        print("[symlink]")
        symrepo = make_repo(tmp, "repo_sym", with_symlink=True)
        proc = run_tnpkg(project, "add", symrepo, "--as", "syml", allow_local=True)
        check(proc.returncode == 1, f"add of a symlinked .tnax fails (rc={proc.returncode})")
        check(not os.path.exists(os.path.join(project, "deps", "syml")),
              "deps/syml does not exist after the failed add")
        check(b"tnpkg:" in proc.stderr, "the error message has the 'tnpkg:' prefix")
        check(b"Traceback" not in proc.stderr, "the error shows no Python traceback")
        check(len(proc.stderr.decode().strip().splitlines()) == 1,
              "the error message is a single line")

        # --- a non-https URL must be rejected ------------------------------
        print("[url]")
        proc = run_tnpkg(project, "add", "file:///x")
        check(proc.returncode == 1, f"add file:///x fails without TNPKG_ALLOW_LOCAL (rc={proc.returncode})")
        check(b"tnpkg:" in proc.stderr, "the URL error has the 'tnpkg:' prefix")
        check(not os.path.exists(os.path.join(project, "deps", "x")),
              "deps/x does not exist after the rejected URL")

        # --- std -----------------------------------------------------------
        print("[std]")
        proc = run_tnpkg(project, "std", "json")
        check(proc.returncode == 0,
              f"std json exits 0 (rc={proc.returncode}, err={proc.stderr.decode()[:200]})")
        check(os.path.isfile(os.path.join(project, "deps", "std", "json.tnax")),
              "deps/std/json.tnax exists")
        lock = read_lock(project)
        stdpkg = lock.get("packages", {}).get("std/json", {})
        check(stdpkg.get("url") == "std", "the std entry has url 'std'")
        check(stdpkg.get("commit") is None, "the std entry has a null commit")
        proc = run_tnpkg(project, "verify")
        check(proc.returncode == 0, f"verify is OK with the std package (err={proc.stderr.decode()[:200]})")
        proc = run_tnpkg(project, "std", "noexiste")
        check(proc.returncode == 1, f"std of a missing module fails (rc={proc.returncode})")

        # --- install must restore a corrupted package ----------------------
        print("[repair]")
        util = os.path.join(project, "deps", "milib", "util.tnax")
        with open(util, "w", encoding="utf-8") as fh:
            fh.write("// corrupto\n")
        proc = run_tnpkg(project, "install", allow_local=True)
        check(proc.returncode == 0,
              f"install repairs a corrupted package (rc={proc.returncode}, err={proc.stderr.decode()[:200]})")
        proc = run_tnpkg(project, "verify")
        check(proc.returncode == 0, f"verify is OK after the repair (err={proc.stderr.decode()[:200]})")

        # --- remove --------------------------------------------------------
        print("[remove]")
        proc = run_tnpkg(project, "remove", "milib")
        check(proc.returncode == 0,
              f"remove milib exits 0 (rc={proc.returncode}, err={proc.stderr.decode()[:200]})")
        check(not os.path.exists(os.path.join(project, "deps", "milib")),
              "deps/milib is gone")
        lock = read_lock(project)
        check("milib" not in lock.get("packages", {}), "milib is gone from the lock")

        # --- help ----------------------------------------------------------
        print("[help]")
        proc = run_tnpkg(project)
        check(proc.returncode == 0, f"no arguments exits 0 (rc={proc.returncode})")
        check(b"usage" in proc.stdout.lower(), "no arguments prints the usage")
        proc = run_tnpkg(project, "-h")
        check(proc.returncode == 0, f"-h exits 0 (rc={proc.returncode})")
        check(b"usage" in proc.stdout.lower(), "-h prints the usage")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{CHECKS - len(FAILURES)}/{CHECKS} checks passed")
    if FAILURES:
        print("TNPKG FAILED")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("TNPKG OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
