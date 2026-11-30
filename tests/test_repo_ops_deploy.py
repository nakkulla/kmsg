"""repo-ops/script/deploy runs against a throwaway repo with a fake `swift` shim.

No real `swift build` ever runs: the shim records each call, writes a stand-in
`kmsg` that prints a version, and answers `--show-bin-path`.
"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT_SRC = Path(__file__).resolve().parent.parent / "repo-ops" / "script" / "deploy"

SWIFT_SHIM = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_SWIFT_LOG"
pkg=""
show=0
prev=""
for arg in "$@"; do
    [ "$prev" = "--package-path" ] && pkg="$arg"
    [ "$arg" = "--show-bin-path" ] && show=1
    prev="$arg"
done
bin="$pkg/.build/fake/release"
if [ "$show" = 1 ]; then
    printf '%s\\n' "$bin"
    exit 0
fi
[ -n "${FAKE_SWIFT_FAIL:-}" ] && { echo "error: fake build failure" >&2; exit 1; }
mkdir -p "$bin"
version="${FAKE_KMSG_VERSION:-$(tr -d '[:space:]' < "$pkg/VERSION")}"
printf '#!/bin/sh\\necho %s\\n' "$version" > "$bin/kmsg"
chmod 755 "$bin/kmsg"
"""


def _write_exec(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class Env:
    def __init__(self, tmp_path: Path):
        self.main = tmp_path / "kmsg"
        self.shim_dir = tmp_path / "shim"
        self.log = tmp_path / "swift.log"
        self.log.write_text("")
        self.git_env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        _write_exec(self.shim_dir / "swift", SWIFT_SHIM)

        self.main.mkdir()
        self.main = self.main.resolve()
        self.git(self.main, "init", "-q", "-b", "main")
        script = self.main / "repo-ops" / "script" / "deploy"
        script.parent.mkdir(parents=True)
        shutil.copy2(SCRIPT_SRC, script)
        (self.main / "VERSION").write_text("1.261130.0\n")
        (self.main / ".gitignore").write_text("/.build\n/.worktrees\n")
        self.git(self.main, "add", "-A")
        self.git(self.main, "commit", "-q", "-m", "init")
        self.head = self.git(self.main, "rev-parse", "HEAD").strip()

        self.deploy = self.main / ".worktrees" / ".repo-ops-deploy"
        self.git(self.main, "worktree", "add", "-q", "--detach", str(self.deploy), self.head)
        self.installed = self.main / ".build" / "release" / "kmsg"

    def git(self, root: Path, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            env=self.git_env, check=True, capture_output=True, text=True,
        ).stdout

    def run(self, *, root=None, drop=(), **overrides):
        root = root or self.deploy
        env = {
            **self.git_env,
            "PATH": f"{self.shim_dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_SWIFT_LOG": str(self.log),
            "REPO_OPS_TARGET_SHA": self.head,
            "REPO_OPS_TARGET_BASE": "main",
            "REPO_OPS_REPO_ROOT": str(root),
        }
        env.update(overrides)
        for key in drop:
            env.pop(key, None)
        return subprocess.run(
            [str(root / "repo-ops" / "script" / "deploy")],
            cwd=root, env=env, capture_output=True, text=True, timeout=60,
        )

    @property
    def builds(self) -> list[str]:
        return [c for c in self.log.read_text().splitlines() if "--show-bin-path" not in c]


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def test_script_is_executable_and_names_lock_literal():
    assert os.access(SCRIPT_SRC, os.X_OK)
    assert b".worktrees/.repo-ops-deploy.lock" in SCRIPT_SRC.read_bytes()


def test_success_builds_in_deploy_checkout_and_replaces_main_binary(env):
    env.installed.parent.mkdir(parents=True)
    env.installed.write_text("#!/bin/sh\necho 1.251125.0\n")

    result = env.run()

    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        f"repo-ops deploy ok: base=main target={env.head} "
        f"installed={env.installed} version=1.261130.0\n"
    )
    assert env.builds == [f"build -c release --package-path {env.deploy}"]
    built = env.deploy / ".build" / "fake" / "release" / "kmsg"
    assert env.installed.read_bytes() == built.read_bytes()
    assert os.access(env.installed, os.X_OK)
    assert list(env.installed.parent.glob(".kmsg.deploy.*")) == []
    assert (env.main / ".worktrees" / ".repo-ops-deploy.lock").exists()


def test_deploy_from_main_checkout_reads_back_in_place(env):
    (env.main / ".build").mkdir()
    (env.main / ".build" / "release").symlink_to("fake/release")

    result = env.run(root=env.main)

    assert result.returncode == 0, result.stderr
    assert env.builds == [f"build -c release --package-path {env.main}"]
    assert env.installed.resolve() == (env.main / ".build" / "fake" / "release" / "kmsg")


def test_build_failure_fails_and_keeps_old_binary(env):
    env.installed.parent.mkdir(parents=True)
    env.installed.write_text("old\n")

    result = env.run(FAKE_SWIFT_FAIL="1")

    assert result.returncode != 0
    assert "swift build -c release failed" in result.stderr
    assert env.installed.read_text() == "old\n"
    assert "ok:" not in result.stdout


def test_start_head_differs_from_target_fails_before_build(env):
    result = env.run(REPO_OPS_TARGET_SHA="0" * 40)

    assert result.returncode != 0
    assert "start HEAD differs" in result.stderr
    assert env.builds == []
    assert not env.installed.exists()


def test_version_mismatch_fails_before_replacing_old_binary(env):
    env.installed.parent.mkdir(parents=True)
    env.installed.write_text("old\n")

    result = env.run(FAKE_KMSG_VERSION="9.999999.9")

    assert result.returncode != 0
    assert "built version 9.999999.9 differs from VERSION 1.261130.0" in result.stderr
    assert env.installed.read_text() == "old\n"
    assert "ok:" not in result.stdout


def test_dirty_tracked_tree_fails_before_build(env):
    (env.deploy / "VERSION").write_text("2.000000.0\n")

    result = env.run()

    assert result.returncode != 0
    assert "dirty" in result.stderr
    assert env.builds == []


@pytest.mark.parametrize(
    "name", ["REPO_OPS_TARGET_SHA", "REPO_OPS_TARGET_BASE", "REPO_OPS_REPO_ROOT"]
)
def test_missing_required_env_fails(env, name):
    result = env.run(drop=(name,))

    assert result.returncode != 0
    assert name in result.stderr
    assert env.builds == []
