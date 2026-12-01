"""A fake ``herdr-app`` that keeps spaces, tabs and panes in a JSON file.

It implements ``ls``, ``commands`` and ``do`` for the commands forge layout
uses (space.new, tab.new, pane.split, pane.rename, pane.close), with the
argument names ``herdr-app commands`` documents. It refuses unknown argument
names and missing required ones, as the real one does, and appends every
``do`` call to ``calls.jsonl`` next to the state file. ``$FAKE_HERDR_DIR``
names that directory.

It behaves as the real one was seen to on the Mac: ``pane.split`` replies
with the new ``pane``; ``space.new`` and ``tab.new`` reply with the new
``terminal`` (not its pane); ``ls`` never shows a pane's name, which is kept
as the block ``title`` in the saved layout (``$FORGE_HERDR_DOCS``, by default
``docs.json`` next to the state file).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

COMMANDS: dict[str, tuple[list[str], list[str]]] = {
    # name: (all arguments, required arguments)
    "space.new": (["name", "folder", "tab", "argv", "task", "machine", "focus"], []),
    "tab.new": (["name", "space", "folder", "argv", "task", "mod", "props", "focus"], []),
    "pane.split": (["direction", "pane", "argv", "mod", "props"], ["direction"]),
    "pane.rename": (["pane", "name"], []),
    "pane.close": (["pane"], []),
    "tab.close": (["id", "confirmed"], []),
}


def _dir() -> Path:
    return Path(os.environ["FAKE_HERDR_DIR"])


def load() -> dict[str, Any]:
    path = _dir() / "state.json"
    if not path.exists():
        return {"n": 0, "spaces": []}
    return json.loads(path.read_text())


def save(state: dict[str, Any]) -> None:
    (_dir() / "state.json").write_text(json.dumps(state))
    # the saved layout, in the nested shape the real file has
    doc = {
        "herdr-app": {
            "spaces": [
                {
                    "id": s["id"],
                    "name": s["name"],
                    "tabs": [
                        {
                            "id": t["id"],
                            "name": t["name"],
                            "root": {
                                "type": "split",
                                "children": [
                                    {
                                        "type": "block",
                                        "id": term["pane"],
                                        **({"title": term["name"]} if term["name"] else {}),
                                        "content": {"terminal": term["terminal"]},
                                    }
                                    for term in t["terminals"]
                                ],
                            },
                        }
                        for t in s["tabs"]
                    ],
                }
                for s in state["spaces"]
            ]
        }
    }
    # never under a home directory: only where the test points forge
    path = Path(os.environ.get("FORGE_HERDR_DOCS") or _dir() / "docs.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))


def calls(directory: Path) -> list[dict[str, Any]]:
    path = directory / "calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def _new_id(state: dict[str, Any], prefix: str) -> str:
    state["n"] += 1
    return f"{prefix}{state['n']}"


def _terminal(state: dict[str, Any], argv: list[str] | None, folder: str) -> dict[str, Any]:
    return {
        "terminal": _new_id(state, "t"),
        "pane": _new_id(state, "p"),
        "status": "idle",
        "app": None,
        "name": None,
        "argv": argv or [],
        "folder": folder,
        "sub_agents": [],
    }


def _find_pane(
    state: dict[str, Any], pane: str
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    for s in state["spaces"]:
        for t in s["tabs"]:
            for term in t["terminals"]:
                if term["pane"] == pane:
                    return s, t, term
    raise KeyError(f"no pane {pane}")


def do(state: dict[str, Any], command: str, args: dict[str, Any]) -> dict[str, Any]:
    allowed, required = COMMANDS[command]
    unknown = [k for k in args if k not in allowed]
    if unknown:
        raise KeyError(f"unknown argument(s) {unknown}; valid: {allowed}")
    for key in required:
        if key not in args:
            raise KeyError(f"missing required argument {key}")
    for key in ("pane", "space", "id"):
        if key in args and not isinstance(args[key], str):
            raise KeyError(f"{key} must be a string")
    if "argv" in args and not isinstance(args["argv"], list):
        raise KeyError("argv must be an array")
    if command == "space.new":
        term = _terminal(state, args.get("argv"), args.get("folder", ""))
        tab = {"id": _new_id(state, "tb"), "name": args.get("tab") or "1", "terminals": [term]}
        space = {
            "id": _new_id(state, "sp"),
            "name": args.get("name") or "",
            "folder": args.get("folder", ""),
            "tabs": [tab],
        }
        state["spaces"].append(space)
        return {"space": space["id"], "terminal": term["terminal"]}
    if command == "tab.new":
        spaces = [s for s in state["spaces"] if s["id"] == args.get("space")]
        if not spaces:
            raise KeyError(f"no space {args.get('space')}")
        term = _terminal(state, args.get("argv"), args.get("folder", ""))
        tab = {"id": _new_id(state, "tb"), "name": args.get("name") or "1", "terminals": [term]}
        spaces[0]["tabs"].append(tab)
        return {"tab": tab["id"], "terminal": term["terminal"]}
    if command == "pane.split":
        _, tab, old = _find_pane(state, args["pane"])
        if args["direction"] not in ("right", "down"):
            raise KeyError("direction must be right or down")
        term = _terminal(state, args.get("argv"), old["folder"])
        tab["terminals"].append(term)
        return {"pane": term["pane"], "terminal": term["terminal"]}
    if command == "pane.rename":
        _, _, term = _find_pane(state, args["pane"])
        term["name"] = args.get("name") or None
        return {}
    if command == "tab.close":
        # As the real Herdr: a tab with terminals closes only when confirmed,
        # and a space whose last tab closes goes with it.
        for space in state["spaces"]:
            for tab in space["tabs"]:
                if tab["id"] == args.get("id"):
                    if tab["terminals"] and args.get("confirmed") is not True:
                        raise KeyError("the tab has terminals; pass confirmed")
                    space["tabs"].remove(tab)
                    if not space["tabs"]:
                        state["spaces"].remove(space)
                    return {"ok": True}
        raise KeyError(f"no tab {args.get('id')}")
    _, tab, term = _find_pane(state, args["pane"])
    tab["terminals"].remove(term)
    return {}


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: herdr-app <command>", file=sys.stderr)
        return 2
    if argv[0] == "commands":
        print(
            json.dumps(
                [
                    {"name": n, "args": [{"name": a, "required": a in r} for a in al]}
                    for n, (al, r) in COMMANDS.items()
                ]
            )
        )
        return 0
    state = load()
    if argv[0] == "ls":
        spaces = []
        for s in state["spaces"]:
            tabs = [
                {
                    "id": t["id"],
                    "name": t["name"],
                    "active": False,
                    "settled": False,
                    "terminals": [
                        {
                            **{
                                k: term[k]
                                for k in ("terminal", "pane", "status", "app", "sub_agents")
                            },
                            "name": None,  # the real listing never shows the pane's name
                        }
                        for term in t["terminals"]
                    ],
                }
                for t in s["tabs"]
            ]
            spaces.append({"id": s["id"], "name": s["name"], "folder": s["folder"], "tabs": tabs})
        print(json.dumps({"spaces": spaces}))
        return 0
    if argv[0] == "do" and len(argv) == 3 and argv[1] in COMMANDS:
        args = json.loads(argv[2])
        with (_dir() / "calls.jsonl").open("a") as fh:
            fh.write(json.dumps({"command": argv[1], "args": args}) + "\n")
        try:
            reply = do(state, argv[1], args)
        except KeyError as exc:
            print(json.dumps({"error": str(exc.args[0])}))
            return 1
        save(state)
        print(json.dumps(reply))
        return 0
    print(json.dumps({"error": f"unsupported: {argv}"}))
    return 1
