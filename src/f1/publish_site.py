"""Send the website's data to GitHub, which then republishes the site.

The data goes to its own branch as a single commit that is replaced every time, so
main is never touched and the repository doesn't grow. The dispatch event starts
.github/workflows/site.yml.
"""

import base64
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import requests

logger = logging.getLogger(__name__)

REPO = "JackRWilson/Formula-1-Pipeline"
DATA_BRANCH = "site-data"

GITIGNORE = """\
/*
!/.gitignore
!/*.json
!/[0-9][0-9][0-9][0-9]
"""


def publish_site(data: Path, token: str) -> None:
    """Publish the files export_site wrote to `data`."""
    with tempfile.TemporaryDirectory() as folder:
        shutil.copytree(data, folder, dirs_exist_ok=True)
        push_folder(Path(folder), f"https://github.com/{REPO}.git", token)

    response = requests.post(
        f"https://api.github.com/repos/{REPO}/dispatches",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
        json={"event_type": "site-data"},
        timeout=30,
    )
    response.raise_for_status()
    logger.info("Sent the site data to GitHub; the site updates in a few minutes")


def push_folder(folder: Path, remote: str, token: str) -> None:
    """Replace the data branch with one commit holding the folder's files."""
    login = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {login}",
    }

    def git(*args: str) -> None:
        result = subprocess.run(
            ["git", *args], cwd=folder, env=env, capture_output=True, text=True
        )
        if result.returncode:
            raise RuntimeError(f"git {args[0]} failed: {result.stderr.strip()}")

    (folder / ".gitignore").write_text(GITIGNORE, encoding="utf-8")
    git("init", "--quiet")
    git("config", "user.name", "Gridcast pipeline")
    git("config", "user.email", "gridcast@localhost")
    git("add", "--all")
    git("commit", "--quiet", "--message", "Update site data")
    git("push", "--quiet", "--force", remote, f"HEAD:refs/heads/{DATA_BRANCH}")
