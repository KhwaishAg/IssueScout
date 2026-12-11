"""Read repositories straight from git objects, without checking anything out.

Indexing needs the files of a repository at a given commit. A checkout writes untrusted
files to disk; reading blobs from a bare mirror is fast and executes nothing (NFR-SEC-11).
Every call runs ``git`` with an argument list (no shell).

For a private fetch the installation token is passed to git in an environment variable, so
it never appears in the command line or in the mirror's config file (FR-APP-08).
"""

import base64
import os
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

_GIT_ENV = {
    **os.environ,
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ALLOW_PROTOCOL": "https:ssh:file",
}


class GitError(Exception):
    pass


class BranchMissing(GitError):
    """The repository has no such branch, which is what a repository with no commits gives."""


def token_env(token: str, base_url: str) -> dict[str, str]:
    """Environment that makes git send ``token`` to ``base_url`` and nowhere else."""
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.{base_url.rstrip('/')}/.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
    }


def _git(cwd: Path, *args: str, check: bool = True, env: Mapping[str, str] | None = None) -> bytes:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env={**_GIT_ENV, **(env or {})},
        capture_output=True,
        check=False,
    )
    if check and proc.returncode != 0:
        raise GitError(
            f"git {' '.join(args[:3])} failed: {proc.stderr.decode(errors='replace')[:300]}"
        )
    return proc.stdout


@dataclass(frozen=True)
class TreeEntry:
    path: str
    sha: str
    size: int


class RepoMirror:
    """A bare clone of one repository, readable at any commit."""

    def __init__(self, path: Path, env: Mapping[str, str] | None = None) -> None:
        self.path = path
        self.env = dict(env or {})  # added to every git call that may need to fetch

    @classmethod
    def ensure(cls, url: str, path: Path) -> "RepoMirror":
        """Clone ``url`` as a bare mirror at ``path`` if it is not there yet."""
        path = path.resolve()  # git runs in path.parent, so a relative path would nest
        if not (path / "HEAD").is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            _git(path.parent, "clone", "--bare", "--quiet", url, str(path))
        return cls(path)

    @classmethod
    def branch(
        cls, url: str, path: Path, branch: str, env: Mapping[str, str] | None = None
    ) -> "RepoMirror":
        """A bare, up-to-date copy of one branch, without large files (FR-IDX-02)."""
        path = path.resolve()
        if not (path / "HEAD").is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                _git(
                    path.parent,
                    "clone",
                    "--bare",
                    "--quiet",
                    "--single-branch",
                    "--branch",
                    branch,
                    "--filter=blob:limit=1m",
                    url,
                    str(path),
                    env=env,
                )
            except GitError as exc:
                if f"Remote branch {branch} not found" in str(exc):
                    raise BranchMissing(f"branch {branch!r} has no commits") from exc
                raise
        mirror = cls(path, env)
        refspec = f"+refs/heads/{branch}:refs/heads/{branch}"
        _git(path, "fetch", "--quiet", "--prune", "origin", refspec, env=env)
        return mirror

    def head(self, branch: str) -> str:
        return _git(self.path, "rev-parse", f"refs/heads/{branch}").decode().strip()

    def is_ancestor(self, old: str, new: str) -> bool:
        """Whether history leads from ``old`` to ``new``. False after a force push."""
        proc = subprocess.run(
            ["git", "merge-base", "--is-ancestor", old, new],
            cwd=self.path,
            env={**_GIT_ENV, **self.env},
            capture_output=True,
            check=False,
        )
        return proc.returncode == 0

    def has_commit(self, sha: str) -> bool:
        proc = subprocess.run(
            ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
            cwd=self.path,
            env=_GIT_ENV,
            capture_output=True,
            check=False,
        )
        return proc.returncode == 0

    def ensure_commit(self, sha: str) -> None:
        """Make ``sha`` available, fetching it by name if the clone does not have it."""
        if self.has_commit(sha):
            return
        _git(self.path, "fetch", "--quiet", "origin", sha)
        if not self.has_commit(sha):
            raise GitError(f"commit {sha} is not available in {self.path.name}")

    def contains_patch(self, commit: str, patch: str) -> bool:
        """Whether ``patch`` has already been applied in ``commit``.

        True if the patch can be applied in reverse to that commit. It works on a
        throwaway index file, so nothing is checked out and the mirror is not modified.
        """
        with tempfile.TemporaryDirectory() as tmp:
            env = {**_GIT_ENV, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
            for args, data in (
                (["read-tree", commit], None),
                (["apply", "--cached", "--reverse", "--check", "-"], patch.encode()),
            ):
                proc = subprocess.run(
                    ["git", *args],
                    cwd=self.path,
                    env=env,
                    input=data,
                    capture_output=True,
                    check=False,
                )
                if proc.returncode != 0:
                    return False
        return True

    def commit_times(self, shas: list[str]) -> dict[str, int]:
        """Committer timestamps, used to order commits oldest first."""
        out = _git(self.path, "log", "--no-walk=unsorted", "--format=%H %ct", *shas)
        times = {}
        for line in out.decode().splitlines():
            sha, _, ts = line.partition(" ")
            times[sha] = int(ts)
        return times

    def list_tree(self, commit: str) -> list[TreeEntry]:
        """Regular files at ``commit`` (symlinks and submodules excluded) with their sizes."""
        out = _git(self.path, "ls-tree", "-r", "-l", "-z", "--full-tree", commit, env=self.env)
        entries = []
        for record in out.split(b"\0"):
            if not record:
                continue
            meta, _, name = record.partition(b"\t")
            mode, kind, sha, size = meta.decode().split()
            if kind != "blob" or mode == "120000":
                continue
            entries.append(TreeEntry(name.decode("utf-8", errors="replace"), sha, int(size)))
        return entries

    def read_blobs(self, shas: list[str]) -> dict[str, bytes]:
        """Contents of many blobs in one ``git cat-file --batch`` round trip."""
        if not shas:
            return {}
        request = ("\n".join(shas) + "\n").encode()
        proc = subprocess.run(
            ["git", "cat-file", "--batch"],
            cwd=self.path,
            env={**_GIT_ENV, **self.env},
            input=request,
            capture_output=True,
            check=True,
        )
        data, pos, blobs = proc.stdout, 0, {}
        for sha in shas:
            end = data.index(b"\n", pos)
            header = data[pos:end].decode().split()
            if len(header) < 3 or header[1] == "missing":
                raise GitError(f"blob {sha} is missing")
            size = int(header[2])
            blobs[sha] = data[end + 1 : end + 1 + size]
            pos = end + 1 + size + 1  # skip the trailing newline
        return blobs

    def read_file(self, commit: str, path: str) -> bytes | None:
        """One file at one commit, or None if it does not exist there."""
        proc = subprocess.run(
            ["git", "show", f"{commit}:{path}"],
            cwd=self.path,
            env=_GIT_ENV,
            capture_output=True,
            check=False,
        )
        return proc.stdout if proc.returncode == 0 else None

    def changed_files(self, old: str, new: str) -> list[tuple[str, str]]:
        """``(status, path)`` between two commits; status is A, M or D.

        Rename detection is off, so a rename is a delete plus an add (FR-SYN-04).
        """
        out = _git(self.path, "diff", "--name-status", "--no-renames", "-z", old, new, env=self.env)
        parts = [p for p in out.decode("utf-8", errors="replace").split("\0") if p]
        return [(parts[i], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]
