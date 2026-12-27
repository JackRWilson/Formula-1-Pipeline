import subprocess

import pytest

from f1.publish_site import DATA_BRANCH, push_folder


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.split()


def test_each_push_replaces_the_data_branch(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(remote)], check=True)

    for season in ("2025", "2026"):
        folder = tmp_path / season
        (folder / season).mkdir(parents=True)
        for name in ("index.json", f"{season}.json", f"{season}/1.json", ".env"):
            (folder / name).write_text("{}")
        push_folder(folder, str(remote), "token")

    assert git(remote, "ls-tree", "-r", "--name-only", DATA_BRANCH) == [
        ".gitignore",
        "2026.json",
        "2026/1.json",
        "index.json",
    ]
    assert git(remote, "rev-list", "--count", DATA_BRANCH) == ["1"]


def test_a_failed_push_is_reported_without_the_token(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "index.json").write_text("{}")

    with pytest.raises(RuntimeError, match="git push failed") as error:
        push_folder(folder, str(tmp_path / "missing.git"), "secret-token")
    assert "secret-token" not in str(error.value)
