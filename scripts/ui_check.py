"""Load the app's page in headless Chrome and click every button on it.

A made-up project (in a temporary folder, on an in-memory tracker) has one of
everything the page shows: a question with answers, one without, a bead forge
stopped, two follow-ups, a queued bead, a working agent, merged work with a
reviewer's note, and a chat that ends with answers. A small script added to
the served page clicks each button once, filling in any empty box first.

The check fails when the page throws a JavaScript error, when an action the
page sent is refused, or when an action a button should have sent never came.
Nothing here starts a model, a `forge run` or a real project: those three
actions are replaced by stand-ins that only record the click.

Run it with `scripts/ui-check.sh`. It needs Chrome (or set CHROME to a
Chromium binary), so it is not part of `scripts/check.sh`.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

CHROMES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "google-chrome",
    "chromium",
    "chromium-browser",
)
EXPECTED = (
    "decide",
    "follow-up",
    "drop",
    "run",
    "chat",
    "chat-clear",
    "new-project",
    "seen",
    "done",
)
# Animations and transitions are switched off, so that a click acts at once and
# nothing waits on frames being drawn.
DRIVER = """
<style>*, *::before, *::after { animation: none !important; transition: none !important; }</style>
<script>
(async () => {
  // Headless Chrome cannot answer native confirmation or destination prompts.
  window.confirm = () => false;
  window.prompt = () => null;
  const errors = [];
  window.addEventListener("error", (e) => errors.push(String(e.message)));
  window.addEventListener("unhandledrejection", (e) => errors.push(String(e.reason)));
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const name = (b) => ((b.closest("[id]") || {}).id || "page") + " > " +
    b.textContent.trim().replace(/\\s+/g, " ").slice(0, 60);
  const seen = new Set(), clicked = [];
  await wait(1500);
  for (let i = 0; i < 120; i++) {
    document.getElementById("switch").open = true;
    document.querySelectorAll("textarea, input[type=text]").forEach((t) => {
      if (!t.value) { t.value = "A test answer"; t.dispatchEvent(new Event("input")); }
    });
    const open = !document.getElementById("drawer").hidden;
    const fresh = [...document.querySelectorAll("button")].filter(
      (b) => !b.disabled && b.getClientRects().length && !seen.has(name(b)));
    // What a click just opened comes first (a form in the drawer, the answers in
    // the chat); "Close" and "New conversation" would take those away, so they go last.
    // Finish the current view (including expanded questions) before changing views.
    // Exercise the confirmed clear action here. The browser suite covers Cancel.
    // Projects and New project both leave the workspace for the gallery.
    const rank = (b) => b.id === "clearchat" ? -1 :
      b.id === "projectsbtn" || b.closest("#menu") ? 6 :
      b.id === "backproject" ? 5 :
      b.closest("#views") || b.id === "viewteam" ? 4 :
      b.id === "newchat" ? 3 : b.id === "drawerclose" ? 2 :
      (open && b.closest("#drawer")) || b.closest("#talk") ? 0 : 1;
    const next = fresh.sort((a, b) => rank(a) - rank(b))[0];
    if (!next) {
      if (document.getElementById("drawer").hidden) break;
      document.getElementById("drawerclose").click();
      await wait(100);
      continue;
    }
    seen.add(name(next));
    clicked.push(name(next));
    next.click();
    await wait(450);
  }
  const out = document.createElement("pre");
  out.id = "ui-check";
  out.textContent = JSON.stringify({clicked, errors});
  document.body.append(out);
})();
</script>
"""


def chrome() -> str:
    wanted = os.environ.get("CHROME")
    for candidate in (wanted, *CHROMES):
        if candidate and (Path(candidate).is_file() or shutil.which(candidate)):
            return candidate
    sys.exit("ui-check: Chrome was not found. Set CHROME to a Chrome or Chromium binary.")


def build(root: Path) -> Any:
    """The made-up project, with one of everything."""
    from forge import actions, findings, repro, review
    from forge import config as config_mod
    from forge.api import Project
    from forge.beads import Update
    from forge.findings import Finding, Review
    from forge.records import write_json_atomic
    from forge.setup.init import render_toml
    from forge.testing import MemoryTracker

    primary = root / "demo"
    primary.mkdir()
    toml = render_toml(
        name="demo", prefix="dm", human="sam", mode="local", github_account="",
        gate_command="true", coder="Ralph", reviewer="Alice", slots=2,
    )  # fmt: skip
    (primary / "forge.toml").write_text(toml)
    for argv in (
        ["init", "-q", "-b", "main"],
        ["add", "-A"],
        ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "start"],
    ):
        subprocess.run(["git", *argv], cwd=primary, check=True, capture_output=True)
    cfg = config_mod.load(primary / "forge.toml")
    project = Project.for_config(cfg, tracker=MemoryTracker())
    tracker, store = project.tracker, project.store
    spec = {
        "description": "Print a greeting. Supported: ASCII names only.",
        "acceptance": "1. It prints hello.",
        "labels": ["tier:standard"],
    }

    asked = tracker.create("A report as JSON", assignee="Ralph", **spec)
    actions.transition(project, asked.id, "claim", "forge")
    actions.park(
        project, asked.id, "Which key holds the course name?", role="tester",
        options=["Use the key course", "Use the key name"], pick=1, because="the bead says so",
    )  # fmt: skip
    plain = tracker.create("A summary line", assignee="Ralph", **spec)
    actions.transition(project, plain.id, "claim", "forge")
    actions.park(project, plain.id, "The bead names no output format.", role="coder")
    stuck = tracker.create("A stuck bead", assignee="Ralph", **spec)
    actions.transition(project, stuck.id, "claim", "forge")
    actions.transition(project, stuck.id, "park", "forge", reason="3 sessions in a row failed")
    doomed = tracker.create("A bead to drop", assignee="Ralph", **spec)
    actions.transition(project, doomed.id, "claim", "forge")
    actions.park(project, doomed.id, "Is this still wanted?", role="coder")
    tracker.create("Next in line", assignee="Ralph", **spec)

    visual = tracker.create("Review layout", acceptance="1. LOOK: Labels are legible.")
    tracker.update(visual.id, Update(status="closed", add_labels=("loop:accept",)))
    merged = tracker.create("Letter grades", assignee="Ralph", **spec)
    tracker.update(merged.id, Update(status="closed", add_labels=("loop:accept",)))
    proven = Finding(
        "r1-1", "scale.py", 12, "P0", "A huge minimum crashes", "int(1e400) overflows.",
        round=1, ruling="follow_up", repro_file="tests/test_review_x.py", repro="fails",
        repro_base="fails", auto=True,
    )  # fmt: skip
    note = Finding("r1-2", "scale.py", 3, "P1", "A name is unclear", "x means two things.")
    folder = store.bead_dir(merged.id)
    kept = repro.kept(folder, proven)
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text("def test_huge():\n    assert scale(10**400)\n")
    proven.follow_up = review.file_follow_up(project, tracker.show(merged.id), proven)
    findings.save(folder, Review(bead=merged.id, round=1, findings=[proven, note]))
    tracker.create("An older bare follow-up", description="It crashes.", labels=["forge:follow-up"])

    # one agent at work, with a few steps to show
    working = tracker.create("Drop the lowest score", assignee="Ralph", **spec)
    actions.transition(project, working.id, "claim", "forge")
    session = {
        "slot": "coder-1", "session": "s-live", "bead": working.id, "role": "coder",
        "title": "Drop the lowest score", "label": "cc/claude-sonnet-5-5", "effort": "medium",
        "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }  # fmt: skip
    run = {"running": True, "pid": os.getpid(), "started": session["started"]}
    write_json_atomic(store.run_path, {**run, "sessions": [session]})
    store.event("tool_call", session="s-live", tool="Bash", detail="uv run pytest -q")
    store.event("message", session="s-live", text="Two tests fail as they should.")
    write_json_atomic(
        cfg.state_dir / "chat.json",
        {
            "messages": [
                {"who": "you", "text": "I want a chore chart.", "ts": 1.0},
                {"who": "forge", "text": "For how many people?\n\n[[Two]]\n[[Four]]", "ts": 2.0},
            ],
            "session": "",
            "cost_usd": 0.0,
        },
    )
    return project


def main() -> int:
    binary = chrome()
    browser_env = dict(os.environ)  # Chrome keeps the real home folder: it hangs without one
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["HOME"] = tmp  # the list of known projects is written under the home folder
        # A temporary HOME has no Gemini login. Keep accidental quota probes
        # away from the real CLI and make them fail this smoke check.
        guard = Path(tmp) / "bin"
        guard.mkdir()
        agy = guard / "agy"
        agy.write_text('#!/bin/sh\n: > "$HOME/agy-called"\nexit 97\n')
        agy.chmod(0o755)
        os.environ["PATH"] = str(guard) + os.pathsep + os.environ["PATH"]
        from forge import ui
        from forge.api import Result

        project = build(Path(tmp))
        sent: list[dict[str, Any]] = []
        real_act, real_page = ui.act, ui.page

        def recorded(project: Any, action: str, body: dict[str, Any]) -> Any:
            result = real_act(project, action, body)
            sent.append({"action": action, "body": body, "ok": result.ok, "said": result.message})
            return result

        def stand_in(action: str, *, record: bool = False) -> Any:
            def call(*args: Any, **kw: Any) -> Any:
                if record:  # not sent through `act`, so it is noted here
                    sent.append({"action": action, "body": {}, "ok": True, "said": "(stand-in)"})
                return Result(True, f"{action}: recorded.", data={})

            return call

        # A smoke test must never push, create a remote or deploy real files.
        ui.workbench.github.create = stand_in("github")  # type: ignore[assignment]
        ui.workbench.netlify = lambda *_: "https://preview.invalid"  # type: ignore[assignment]
        ui.act = recorded  # type: ignore[assignment]
        ui.page = lambda: real_page().replace("</body>", DRIVER + "</body>")  # type: ignore[assignment]
        ui.run_control = stand_in("run")  # type: ignore[assignment]
        ui.new_project = stand_in("new-project", record=True)  # type: ignore[assignment]
        ui.Chat.send = lambda self, text, **kw: stand_in("chat")()  # type: ignore[method-assign]
        ui.Hub.check_setup = lambda self, p: {  # type: ignore[method-assign]
            "checks": [{"name": "tool git", "ok": True, "detail": "", "fix": "", "required": True}],
            "failed": 0,
            "warnings": 0,
            "at": time.time(),
        }
        server = ui.make_server(project, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        try:
            proc = subprocess.run(
                [binary, "--headless=new", "--disable-gpu", "--window-size=1500,1000",
                 f"--user-data-dir={tmp}/chrome", "--virtual-time-budget=90000", "--dump-dom", url],
                capture_output=True, text=True, timeout=240, check=False, env=browser_env,
            )  # fmt: skip
        finally:
            server.shutdown()
            server.server_close()
        if (Path(tmp) / "agy-called").exists():
            print("ui-check FAILED: a page action tried to launch agy")
            return 1
    found = re.search(r'<pre id="ui-check">(.*?)</pre>', proc.stdout, re.DOTALL)
    if not found:
        print("ui-check: the page never finished its clicks.\n" + proc.stderr[-800:])
        return 1
    report = json.loads(html.unescape(found.group(1)))
    refused = [s for s in sent if not s["ok"]]
    missing = [a for a in EXPECTED if a not in {s["action"] for s in sent}]
    for line in report["clicked"]:
        print(f"  clicked  {line}")
    for s in sent:
        mark = "ok     " if s["ok"] else "REFUSED"
        print(f"  {mark}  {s['action']}  {json.dumps(s['body'])[:90]}  {s['said'][:90]}")
    problems = [f"JavaScript error: {e}" for e in report["errors"]]
    problems += [f"refused: {s['action']} {json.dumps(s['body'])}: {s['said']}" for s in refused]
    problems += [f"no button sent the action {a!r}" for a in missing]
    if problems:
        print("ui-check FAILED:\n- " + "\n- ".join(problems))
        return 1
    print(
        f"ui-check passed: {len(report['clicked'])} buttons clicked, "
        f"{len(sent)} actions sent, none refused."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
