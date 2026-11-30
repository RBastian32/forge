"""A fake ``gh`` (and ``ssh``): keeps pull requests in a JSON file.

State file: ``$FAKE_GH_DIR/state.json``. Every call is appended to
``calls.jsonl`` with its arguments, its stdin and whether GH_TOKEN was set.
``$FAKE_GH_ACCOUNTS`` lists the accounts gh has a token for.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    root = Path(os.environ["FAKE_GH_DIR"])
    root.mkdir(parents=True, exist_ok=True)
    state_path = root / "state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {"prs": {}, "next": 1}
    stdin = "" if sys.stdin.isatty() else sys.stdin.read()
    with (root / "calls.jsonl").open("a") as fh:
        fh.write(
            json.dumps({"argv": argv, "stdin": stdin, "token": os.environ.get("GH_TOKEN", "")})
            + "\n"
        )
    if argv[:2] == ["auth", "token"]:
        account = argv[argv.index("--user") + 1]
        if account in os.environ.get("FAKE_GH_ACCOUNTS", "").split(","):
            print(f"token-of-{account}")
            return 0
        print(f"no oauth token found for {account}", file=sys.stderr)
        return 1
    if argv[:2] == ["auth", "status"]:
        if os.environ.get("FAKE_GH_ACCOUNTS", "").strip(","):
            return 0
        print("You are not logged into any GitHub hosts.", file=sys.stderr)
        return 1
    if argv[:2] == ["repo", "create"]:
        import subprocess

        name = argv[2]
        if name in state.setdefault("repos", {}):
            print(f"GraphQL: Name already exists on this account ({name})", file=sys.stderr)
            return 1
        source = argv[argv.index("--source") + 1]
        bare = root / "repos" / f"{name}.git"
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        subprocess.run(["git", "-C", source, "remote", "add", "origin", str(bare)], check=True)
        if "--push" in argv:
            subprocess.run(["git", "-C", source, "push", "-q", "-u", "origin", "HEAD"], check=True)
        state["repos"][name] = {"visibility": "public" if "--public" in argv else "private"}
        state_path.write_text(json.dumps(state))
        return 0
    if argv[:2] == ["pr", "create"]:
        number = state["next"]
        state["next"] += 1
        branch = argv[argv.index("--head") + 1]
        state["prs"][str(number)] = {
            "number": number,
            "branch": branch,
            "state": "OPEN",
            "mergeable": "MERGEABLE",
            "url": f"https://github.com/octo/demo/pull/{number}",
            "title": argv[argv.index("--title") + 1],
            "body": stdin,
            "comments": [],
        }
        state_path.write_text(json.dumps(state))
        print(state["prs"][str(number)]["url"])
        return 0
    if argv[:2] == ["pr", "view"]:
        key = argv[2]
        pr = state["prs"].get(key) or next(
            (p for p in state["prs"].values() if p["branch"] == key), None
        )
        if pr is None:
            print(f'no pull requests found for branch "{key}"', file=sys.stderr)
            return 1
        print(json.dumps({k: pr[k] for k in ("number", "url", "state", "mergeable")}))
        return 0
    if argv[:2] == ["pr", "comment"]:
        state["prs"][argv[2]]["comments"].append(stdin)
        state_path.write_text(json.dumps(state))
        return 0
    print(f"fake gh: unknown command {argv}", file=sys.stderr)
    return 1


def ssh(argv: list[str]) -> int:
    who = os.environ.get("FAKE_SSH_ACCOUNT", "")
    Path(os.environ["FAKE_GH_DIR"]).mkdir(parents=True, exist_ok=True)
    with (Path(os.environ["FAKE_GH_DIR"]) / "ssh.jsonl").open("a") as fh:
        fh.write(json.dumps(argv) + "\n")
    if who:
        print(
            f"Hi {who}! You've successfully authenticated, but GitHub does not provide "
            "shell access.",
            file=sys.stderr,
        )
    else:
        print("git@github.com: Permission denied (publickey).", file=sys.stderr)
    return 1
