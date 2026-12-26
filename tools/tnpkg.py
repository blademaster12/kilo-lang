#!/usr/bin/env python3
"""tnpkg - a minimal package manager for the Tenaxo language.

Tenaxo has no system paths: an ``import "path/x.tnax"`` is ALWAYS resolved
relative to the folder of the project's main file (the "root").  A package is
therefore COPIED into the project under ``deps/<name>/`` and imported with
``import "deps/<name>/file.tnax"``.

Only the Python standard library plus the system ``git`` program is used.

Commands (all of them run in the current folder = project root):

  add URL [--ref REF] [--as NAME]   clone a git repo and copy its *.tnax files into deps/NAME
  install                            re-create deps/NAME for every package in tenaxo.lock
  verify                             check deps/NAME against tenaxo.lock (sha256 + no extra files)
  remove NAME                        delete deps/NAME and its lock entry
  std NAME                           copy a standard-library module into deps/std/NAME.tnax

Rules enforced for every path component (same as the Tenaxo compiler):
  * component matches [A-Za-z0-9_][A-Za-z0-9_.-]*
  * no "." or ".." components, no empty components
  * no symlinks and no hard links (st_nlink must be 1)
  * total path length <= 200 bytes
  * files end with ".tnax"
  * every file is <= 1_000_000 bytes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile

PROG = "tnpkg"

# --- Tenaxo path rules -------------------------------------------------------

# A path component is an identifier-like name: it may contain dots and dashes
# but it must not start with a dot or a dash.
PATH_COMP_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*\Z")

MAX_IMPORT_PATH = 200         # bytes of a full import path
MAX_SOURCE_BYTES = 1_000_000  # bytes of a single .tnax source file
TENAX_EXT = ".tnax"

DEPS_DIR = "deps"
LOCK_NAME = "tenaxo.lock"
STDLIB_DIR = "std"

GIT_TIMEOUT = 120  # seconds allowed for a git command

ENV_ALLOW_LOCAL = "TNPKG_ALLOW_LOCAL"  # allows non-https URLs (TESTS ONLY)


class TnpkgError(Exception):
    """An error reported as a single line on stderr, never as a traceback."""


def fail(msg: str) -> "TnpkgError":
    return TnpkgError(msg)


# --- small helpers ------------------------------------------------------------


def is_valid_component(name: str) -> bool:
    """True if `name` is a valid Tenaxo path component."""
    return bool(name) and PATH_COMP_RE.match(name) is not None


def validate_rel_path(rel: str) -> None:
    """Validate a project-relative path (e.g. "deps/milib/sub/otro.tnax").

    Raises TnpkgError when the path does not satisfy the Tenaxo rules.
    """
    if not rel:
        raise fail("empty path")
    if "\0" in rel:
        raise fail(f"path contains a NUL byte: {rel!r}")
    if rel.startswith("/"):
        raise fail(f"path is absolute: {rel}")
    for c in rel.split("/"):
        if c in ("", ".", ".."):
            raise fail(f"path has an empty, '.' or '..' component: {rel}")
        if not is_valid_component(c):
            raise fail(f"invalid path component {c!r} in {rel}")
    if len(rel.encode("utf-8")) > MAX_IMPORT_PATH:
        raise fail(f"path is longer than {MAX_IMPORT_PATH} bytes: {rel}")


def sha256_file(path: str) -> str:
    """Return the hex sha256 of a file, read in chunks."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def run_git(args, cwd=None, timeout=GIT_TIMEOUT, check=True):
    """Run git with a safe environment and return the process.

    GIT_TERMINAL_PROMPT=0 makes git fail instead of asking for credentials.
    """
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("GIT_CONFIG_NOSYSTEM", "1")
    try:
        proc = subprocess.run(
            ["git"] + list(args),
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        raise fail("the 'git' program was not found in PATH")
    except subprocess.TimeoutExpired:
        raise fail(f"git {' '.join(args[:2])} timed out after {timeout}s")
    if check and proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        first = err.splitlines()[0] if err else f"exit code {proc.returncode}"
        raise fail(f"git {' '.join(args[:2])} failed: {first}")
    return proc


def git_text(args, cwd=None, timeout=GIT_TIMEOUT) -> str:
    """Return the stdout of a git command, stripped."""
    return run_git(args, cwd=cwd, timeout=timeout).stdout.decode("utf-8", "replace").strip()


# --- URL handling -------------------------------------------------------------


def allow_local() -> bool:
    """True when non-https URLs are permitted (tests only)."""
    return os.environ.get(ENV_ALLOW_LOCAL) == "1"


def check_url(url: str) -> None:
    """Validate the package URL.

    Only https:// is accepted by default.  file://, ssh and plain local paths
    are rejected unless TNPKG_ALLOW_LOCAL=1 (used by the test-suite so it can
    use a local git repository).
    """
    if not url or url.strip() != url:
        raise fail(f"invalid URL: {url!r}")
    if url.startswith("https://"):
        if len(url) <= len("https://"):
            raise fail(f"invalid URL: {url!r}")
        return
    if allow_local():
        return
    raise fail(
        f"URL must start with https:// (got {url!r}); "
        f"set {ENV_ALLOW_LOCAL}=1 to allow local repositories"
    )


def default_name_from_url(url: str) -> str:
    """Derive the default package name from the URL: last component without .git."""
    base = url.rstrip("/").split("/")[-1]
    if base.endswith(".git"):
        base = base[:-4]
    if not base:
        raise fail(f"cannot derive a package name from URL {url!r}")
    return base


# --- lock file ----------------------------------------------------------------


def lock_path(root: str) -> str:
    return os.path.join(root, LOCK_NAME)


def read_lock(root: str) -> dict:
    """Read tenaxo.lock; returns an empty structure when the file does not exist."""
    path = lock_path(root)
    if not os.path.exists(path):
        return {"packages": {}}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise fail(f"cannot read {LOCK_NAME}: {exc}")
    if not isinstance(data, dict):
        raise fail(f"{LOCK_NAME} is not a JSON object")
    packages = data.get("packages", {})
    if not isinstance(packages, dict):
        raise fail(f"{LOCK_NAME}: 'packages' is not an object")
    for name, pkg in packages.items():
        if not isinstance(pkg, dict):
            raise fail(f"{LOCK_NAME}: entry {name!r} is not an object")
    return data


def write_lock(root: str, data: dict) -> None:
    """Write tenaxo.lock atomically (temp file in the project + os.replace)."""
    packages = data.get("packages", {})
    ordered = {"packages": {name: packages[name] for name in sorted(packages.keys())}}
    text = json.dumps(ordered, indent=2, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".tenaxo-lock-", suffix=".tmp", dir=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, lock_path(root))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# --- copying package files ----------------------------------------------------


def collect_tnax_files(repo_dir: str):
    """Walk a cloned repository and return (relpath, abspath) for its *.tnax files.

    The .git folder is ignored and symbolic links are never followed.
    """
    files = []
    for dirpath, dirnames, filenames in os.walk(repo_dir, followlinks=False):
        # Never descend into .git and never follow a symlinked directory.
        dirnames[:] = sorted(
            d for d in dirnames
            if d != ".git" and not os.path.islink(os.path.join(dirpath, d))
        )
        for fn in sorted(filenames):
            if not fn.endswith(TENAX_EXT):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, repo_dir).replace(os.sep, "/")
            files.append((rel, full))
    return files


def check_source_file(full: str, rel_in_deps: str) -> None:
    """Reject a source file that breaks the Tenaxo rules.

    A file is rejected when it is a symlink, is not a regular file, has
    st_nlink > 1 (hard link), is larger than 1_000_000 bytes, or when its path
    inside deps/ does not satisfy the path rules.
    """
    try:
        st = os.lstat(full)
    except OSError as exc:
        raise fail(f"cannot stat {rel_in_deps}: {exc.strerror}")
    if stat.S_ISLNK(st.st_mode):
        raise fail(f"{rel_in_deps} is a symbolic link; symlinks are not allowed")
    if not stat.S_ISREG(st.st_mode):
        raise fail(f"{rel_in_deps} is not a regular file")
    if st.st_nlink > 1:
        raise fail(f"{rel_in_deps} has {st.st_nlink} names (hard link); hard links are not allowed")
    if st.st_size > MAX_SOURCE_BYTES:
        raise fail(f"{rel_in_deps} is {st.st_size} bytes; the limit is {MAX_SOURCE_BYTES}")
    if not rel_in_deps.endswith(TENAX_EXT):
        raise fail(f"{rel_in_deps} does not end with {TENAX_EXT}")
    # The destination path must be a valid Tenaxo import path.
    try:
        validate_rel_path(rel_in_deps)
    except TnpkgError as exc:
        raise fail(f"invalid path in deps: {exc}")


def copy_package_files(src_root: str, name: str, deps_root: str, expect_hashes=None):
    """Copy the *.tnax files of `src_root` into deps/<name>, preserving subfolders.

    The copy goes to a temporary folder inside deps/ and is moved into place
    with os.replace, so deps/<name> is never left half-written.

    `expect_hashes` maps a path relative to deps/<name> to the expected sha256.
    When given, every copied file is checked against it and a mismatch raises.

    Returns the dict of copied files: {path relative to deps/<name>: sha256}.
    """
    files = collect_tnax_files(src_root)
    if not files:
        raise fail(f"no {TENAX_EXT} files found in the repository")

    dest_parent = os.path.join(deps_root, name)
    os.makedirs(deps_root, exist_ok=True)
    staging = tempfile.mkdtemp(prefix=f".{name}.tmp-", dir=deps_root)
    hashes = {}
    try:
        for rel, full in files:
            rel_in_deps = f"{name}/{rel}"
            check_source_file(full, rel_in_deps)
            dest = os.path.join(staging, rel.replace("/", os.sep))
            dstdir = os.path.dirname(dest)
            if dstdir:
                os.makedirs(dstdir, exist_ok=True)
            shutil.copyfile(src=full, dst=dest)
            digest = sha256_file(dest)
            if expect_hashes is not None:
                expected = expect_hashes.get(rel)
                if expected is None:
                    raise fail(f"{name}/{rel} is not listed in {LOCK_NAME} (unexpected file)")
                if expected != digest:
                    raise fail(
                        f"sha256 mismatch for {name}/{rel}: "
                        f"expected {expected}, got {digest}"
                    )
            hashes[rel] = digest
        if expect_hashes is not None:
            for rel in sorted(expect_hashes.keys()):
                if rel not in hashes:
                    raise fail(f"{name}/{rel} is missing from the clone")
        # Move the staging folder into place.
        if os.path.exists(dest_parent):
            shutil.rmtree(dest_parent)
        os.replace(staging, dest_parent)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return hashes


def package_files_in_deps(name: str, deps_root: str):
    """Return the *.tnax files currently present in deps/<name> (relative paths)."""
    base = os.path.join(deps_root, name)
    if not os.path.isdir(base):
        return []
    out = []
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))
        )
        for fn in sorted(filenames):
            if fn.endswith(TENAX_EXT):
                out.append(os.path.relpath(os.path.join(dirpath, fn), base).replace(os.sep, "/"))
    return out


# --- git operations -----------------------------------------------------------


def clone_repo(url: str, ref, dest: str, shallow: bool = True) -> None:
    """Clone `url` into `dest`.

    With `ref` set, the branch/tag is checked out directly (--branch).  The
    clone is shallow (--depth 1) unless the caller needs a specific commit.
    """
    args = ["clone"]
    if shallow:
        args += ["--depth", "1"]
    if ref:
        args += ["--branch", ref]
    args += [url, dest]
    run_git(args, timeout=GIT_TIMEOUT)


def clone_and_checkout(url: str, commit: str, dest: str) -> None:
    """Clone the full history and check out an exact commit."""
    run_git(["clone", url, dest], timeout=GIT_TIMEOUT)
    run_git(["checkout", commit], cwd=dest, timeout=GIT_TIMEOUT)


# --- commands -----------------------------------------------------------------


def cmd_add(args) -> int:
    root = os.getcwd()
    url = args.url
    check_url(url)
    name = args.as_ or default_name_from_url(url)
    if not is_valid_component(name):
        raise fail(f"invalid package name {name!r}")
    deps_root = os.path.join(root, DEPS_DIR)
    dest = os.path.join(deps_root, name)
    if os.path.exists(dest) and not args.force:
        raise fail(f"deps/{name} already exists (use --force to overwrite)")
    tmpdir = tempfile.mkdtemp(prefix="tnpkg-clone-")
    try:
        clone_repo(url, args.ref, tmpdir, shallow=True)
        commit = git_text(["rev-parse", "HEAD"], cwd=tmpdir)
        # Validate every file BEFORE copying anything into deps/.
        for rel, full in collect_tnax_files(tmpdir):
            check_source_file(full, f"{name}/{rel}")
        hashes = copy_package_files(tmpdir, name, deps_root)
    finally:
        shutil.rmtree(tmpdir, "ignore_errors")
    if os.path.islink(dest):
        raise fail(f"deps/{name} is a symbolic link")
    pkg = {
        "url": url,
        "ref": args.ref,
        "commit": commit,
        "files": {f"{name}/{rel}": h for rel, h in sorted(hashes.items())},
    }
    data = read_lock(root)
    data.setdefault("packages", {})
    data["packages"][name] = pkg
    write_lock(root, data)
    print(f"added {name} {commit[:12]} -> {DEPS_DIR}/{name}")
    return 0


def cmd_install(args) -> int:
    root = os.getcwd()
    data = read_lock(root)
    packages = data.get("packages", {})
    if not packages:
        print("nothing to install")
        return 0
    deps_root = os.path.join(root, DEPS_DIR)
    for name in sorted(packages.keys()):
        pkg = packages[name]
        url = pkg.get("url")
        commit = pkg.get("commit")
        if url == "std":
            install_std_module(name, pkg, deps_root)
            continue
        if not url:
            raise fail(f"{LOCK_NAME}: package {name!r} has no 'url'")
        if not commit:
            raise fail(f"{LOCK_NAME}: package {name!r} has no 'commit'")
        check_url(url)
        tmpdir = tempfile.mkdtemp(prefix="tnpkg-clone-")
        try:
            clone_and_checkout(url, commit, tmpdir)
            # The lock stores paths relative to deps/: strip the package prefix.
            expected = {}
            for key, digest in (pkg.get("files", {}) or {}).items():
                expected[key[len(name) + 1:]] = digest
            copy_package_files(tmpdir, name, deps_root, expect_hashes=expected)
        finally:
            shutil.rmtree(tmpdir, "ignore_errors")
    print("installed")
    return 0


def std_source_path(module: str) -> str:
    """Absolute path of the standard library module (script folder)/../std/<module>.tnax."""
    std_dir = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "std"))
    return os.path.join(std_dir, f"{module}.tnax")


def install_std_module(name: str, pkg: dict, deps_root: str) -> None:
    """Re-create deps/std/<module>.tnax from the local std folder and check the hash."""
    module = name.split("/")[-1]
    src = std_source_path(module)
    if not os.path.isfile(src):
        raise fail(f"standard library module {module!r} not found")
    dest_dir = os.path.join(deps_root, STDLIB_DIR)
    dest = os.path.join(dest_dir, f"{module}.tnax")
    check_source_file(src, f"{STDLIB_DIR}/{module}.tnax")
    os.makedirs(dest_dir, exist_ok=True)
    staging = tempfile.mkdtemp(prefix=".std.tmp-", dir=dest_dir)
    try:
        staged = os.path.join(staging, f"{module}.tnax")
        shutil.copyfile(src, staged)
        digest = sha256_file(staged)
        for key, want in (pkg.get("files", {}) or {}).items():
            if key == f"{STDLIB_DIR}/{module}.tnax" and want != digest:
                raise fail(
                    f"sha256 mismatch for {STDLIB_DIR}/{module}.tnax: "
                    f"expected {want}, got {digest}"
                )
        os.replace(staged, dest)
        os.rmdir(staging)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def cmd_verify(args) -> int:
    return verify_lock(os.getcwd())


def cmd_remove(args) -> int:
    root = os.getcwd()
    name = args.name
    if not is_valid_component(name):
        raise fail(f"invalid package name {name!r}")
    data = read_lock(root)
    packages = data.get("packages", {})
    if name not in packages:
        raise fail(f"package {name!r} is not in {LOCK_NAME}")
    dest = os.path.join(root, DEPS_DIR, name)
    if os.path.islink(dest):
        os.unlink(dest)
    elif os.path.isdir(dest):
        shutil.rmtree(dest)
    data["packages"].pop(name, None)
    write_lock(root, data)
    print(f"removed {name}")
    return 0


def cmd_std(args) -> int:
    root = os.getcwd()
    name = args.name
    if not is_valid_component(name):
        raise fail(f"invalid package name {name!r}")
    src = std_source_path(name)
    if not os.path.isfile(src):
        raise fail(f"standard library module {name!r} not found")
    deps_root = os.path.join(root, DEPS_DIR)
    dest_dir = os.path.join(deps_root, STDLIB_DIR)
    dest = os.path.join(dest_dir, f"{name}.tnax")
    validate_rel_path(f"{DEPS_DIR}/{STDLIB_DIR}/{name}.tnax")
    # The source file must obey the same rules as any other module.
    check_source_file(src, f"{STDLIB_DIR}/{name}.tnax")
    os.makedirs(dest_dir, exist_ok=True)
    staging = tempfile.mkdtemp(prefix=".std.tmp-", dir=dest_dir)
    try:
        staged = os.path.join(staging, f"{name}.tnax")
        shutil.copyfile(src, staged)
        os.replace(staged, dest)
        os.rmdir(staging)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    # Record it in the lock: url "std", commit null.
    data = read_lock(root)
    data.setdefault("packages", {})
    data["packages"][f"{STDLIB_DIR}/{name}"] = {
        "url": "std",
        "ref": None,
        "commit": None,
        "files": {f"{STDLIB_DIR}/{name}.tnax": sha256_file(dest)},
    }
    write_lock(root, data)
    print(f"added {STDLIB_DIR}/{name} -> {DEPS_DIR}/{STDLIB_DIR}/{name}.tnax")
    return 0


def verify_lock(root: str) -> int:
    """Check deps/ against tenaxo.lock.

    Prints "OK" or the list of differences; returns 0 when everything matches
    and 1 otherwise.
    """
    data = read_lock(root)
    packages = data.get("packages", {})
    deps_root = os.path.join(root, DEPS_DIR)
    problems = []
    for name in sorted(packages.keys()):
        pkg = packages[name]
        url = pkg.get("url")
        lock_files = pkg.get("files", {}) or {}
        if url == "std":
            # Standard-library modules live in deps/std/<module>.tnax.
            module = name.split("/")[-1]
            base = os.path.join(deps_root, STDLIB_DIR)
            expected = {k[len(STDLIB_DIR) + 1:]: v for k, v in lock_files.items()}
            present = []
            if os.path.isdir(base):
                for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
                    dirnames[:] = sorted(
                        d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))
                    )
                    for fn in sorted(filenames):
                        if fn.endswith(TENAX_EXT):
                            present.append(
                                os.path.relpath(os.path.join(dirpath, fn), base).replace(os.sep, "/")
                            )
            for rel, digest in sorted(expected.items()):
                full = os.path.join(base, rel)
                if not os.path.isfile(full):
                    problems.append(f"missing: {STDLIB_DIR}/{rel}")
                    continue
                try:
                    got = sha256_file(full)
                except OSError as exc:
                    problems.append(f"missing: {STDLIB_DIR}/{rel} ({exc.strerror})")
                    continue
                if got != digest:
                    problems.append(f"changed: {STDLIB_DIR}/{rel}")
            for rel in present:
                key = f"{STDLIB_DIR}/{rel}"
                if key not in lock_files:
                    problems.append(f"extra: {key}")
            continue
        base = os.path.join(deps_root, name)
        if not os.path.isdir(base):
            problems.append(f"missing package folder: {DEPS_DIR}/{name}")
            continue
        # Every file listed in the lock must exist with the right sha256.
        for rel, digest in sorted(lock_files.items()):
            full = os.path.join(deps_root, rel)
            if not os.path.isfile(full):
                problems.append(f"missing: {rel}")
                continue
            try:
                got = sha256_file(full)
            except OSError as exc:
                problems.append(f"missing: {rel} ({exc.strerror})")
                continue
            if got != digest:
                problems.append(f"changed: {rel}")
        # ...and there must be no extra .tnax files.
        for rel in package_files_in_deps(name, deps_root):
            key = f"{name}/{rel}"
            if key not in lock_files:
                problems.append(f"extra: {key}")
    if problems:
        print(f"{DEPS_DIR}/ does not match {LOCK_NAME}:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print("OK")
    return 0


# --- entry point --------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Minimal package manager for Tenaxo (copies packages into deps/).",
    )
    sub = parser.add_subparsers(dest="cmd")

    p_add = sub.add_parser("add", help="clone a git repo and copy its .tnax files into deps/NAME")
    p_add.add_argument("url")
    p_add.add_argument("--ref", default=None)
    p_add.add_argument("--as", dest="as_", default=None)
    p_add.add_argument("--force", action="store_true")
    p_add.set_defaults(func=cmd_add)

    p_install = sub.add_parser("install", help="re-create deps/NAME for every package in tenaxo.lock")
    p_install.set_defaults(func=cmd_install)

    p_verify = sub.add_parser("verify", help="check deps/ against tenaxo.lock")
    p_verify.set_defaults(func=cmd_verify)

    p_remove = sub.add_parser("remove", help="delete deps/NAME and its lock entry")
    p_remove.add_argument("name")
    p_remove.set_defaults(func=cmd_remove)

    p_std = sub.add_parser("std", help="copy a standard library module into deps/std/NAME.tnax")
    p_std.add_argument("name")
    p_std.set_defaults(func=cmd_std)

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "cmd", None):
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except TnpkgError as e:
        print(f"{PROG}: {e}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print(f"{PROG}: interrupted", file=sys.stderr)
        sys.exit(1)
    except Exception as e:  # never show a Python traceback
        print(f"{PROG}: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(1)
