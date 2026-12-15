"""Generated experiments: drafted from the request, vetted, run confined, judged by a rule
that was fixed beforehand.

Every table here is fictional and built per test. Two subjects that share no
code path of their own (a racing simulator and an espresso machine, with a
beekeeper for the per-block comparison) go through the same generator, the same
validator and the same interpreter. Tests that run an experiment need the
confinement this machine can verify (``sandbox-exec`` on macOS); where it cannot
be verified they are skipped, and the tests of the refusal still run.
"""

from __future__ import annotations

import copy
import csv
import json
import random
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from forge import cli, discovery
from forge.discovery import cell, compare, lab, machine, recipe, triage, vet

RACE = (
    "Build a personal race engineer for Le Mans Ultimate. Track lap times, setups and telemetry. "
    "Give timely spoken coaching on line, braking and release. Compare setup changes virtually "
    "between stints and test if I actually get faster."
)
ESPRESSO = (
    "Help me pull better espresso shots at home. Does a slower pressure ramp give a higher "
    "taste score?"
)
HIVES = "Which feed gives my hives more weight by spring? I tried syrup and fondant."


def sandboxing() -> bool:
    """Whether this system can start a sandbox at all (it cannot inside another
    one, or off macOS). Where it can, the cell has to be closed: those tests
    fail, and do not skip, when it is not."""
    if sys.platform != "darwin" or not Path(cell.SANDBOX).exists():
        return False
    try:
        done = subprocess.run(
            [cell.SANDBOX, "-p", "(version 1)(allow default)", "/usr/bin/true"],
            capture_output=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


needs_cell = pytest.mark.skipif(not sandboxing(), reason="no sandbox can be started here")


# ---- builders ---------------------------------------------------------------------------


def table(folder: Path, name: str, header: list[str], rows: list[list[Any]]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / name).open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return folder


def pulse(
    start: float, rise: float, hold: float, fall: float, step: float
) -> list[tuple[float, float]]:
    """One press of a pedal (or one ramp of a pump): up, held, down to nothing,
    sampled evenly."""
    out = []
    for index in range(round((rise + hold + fall) / step) + 2):
        t = index * step
        if t < rise:
            level = t / rise
        elif t <= rise + hold:
            level = 1.0
        else:
            level = max(0.0, 1 - (t - rise - hold) / fall)
        out.append((round(start + t, 3), round(level, 4)))
    return out


def session(
    folder: Path,
    *,
    laps: int = 14,
    effect: float = -2.0,
    release: str = "mixed",
    drift: float = 0.0,
    seed: int = 5,
) -> Path:
    """Laps with a brake trace each. ``effect`` is what one more second of brake
    release adds to the lap time. ``release`` is how the release varies over the
    session: "mixed" (no order), "growing" (longer every lap) or "same".
    ``drift`` is what every further lap adds to the lap time whatever is done."""
    rng = random.Random(seed)
    times = [round(0.2 + 0.6 * i / max(1, laps - 1), 3) for i in range(laps)]
    if release == "mixed":
        rng.shuffle(times)
    elif release == "same":
        times = [0.4] * laps
    lap_rows, trace = [], []
    clock = 0.0
    for lap in range(1, laps + 1):
        fall = times[lap - 1]
        for _ in range(2):
            clock += 1.0
            for when, level in pulse(clock, 0.2, 0.3, fall, 0.05):
                trace.append([lap, when, round(180 - 80 * level, 1), level])
            clock = trace[-1][1]
        noise = rng.uniform(-0.05, 0.05)
        lap_rows.append([lap, 40, round(100 + effect * (fall - 0.5) + drift * lap + noise, 3)])
    table(folder, "laps.csv", ["lap", "fuel_l", "lap_time_s"], lap_rows)
    return table(folder, "telemetry.csv", ["lap", "time_s", "speed_kph", "brake"], trace)


def stints(
    folder: Path,
    order: str = "ABABAB",
    *,
    effect: float = -0.8,
    luck: dict[int, float] | None = None,
    per_stint: int = 5,
    seed: int = 2,
) -> Path:
    """Laps driven in stints, one setup per stint. ``effect`` is what setup B
    adds to a lap. ``luck`` is what a whole stint adds whatever the setup
    (the track, the tyres): laps of one stint share it."""
    rng = random.Random(seed)
    rows = []
    for number, setup in enumerate(order, 1):
        shared = (luck or {}).get(number, 0.0)
        for _ in range(per_stint):
            time = 100 + (effect if setup == "B" else 0.0) + shared + rng.uniform(-0.05, 0.05)
            rows.append([len(rows) + 1, number, setup, 40, round(time, 3)])
    return table(folder, "laps.csv", ["lap", "stint", "setup", "fuel_l", "lap_time_s"], rows)


def shots(folder: Path, *, count: int = 12, effect: float = 1.5, seed: int = 9) -> Path:
    """Espresso shots with a pressure trace each. ``effect`` is what one more
    second of ramp adds to the taste score."""
    rng = random.Random(seed)
    ramps = [round(1.0 + 4.0 * i / (count - 1), 2) for i in range(count)]
    rng.shuffle(ramps)
    rows, trace = [], []
    for shot, ramp in enumerate(ramps, 1):
        for when, level in pulse(1.0, ramp, 6.0, 1.0, 0.25):
            trace.append([shot, when, round(9 * level, 3)])
        rows.append([shot, 18.0, round(5 + effect * (ramp - 3) + rng.uniform(-0.2, 0.2), 2)])
    table(folder, "shots.csv", ["shot", "dose_g", "taste_score"], rows)
    return table(folder, "pressure.csv", ["shot", "time_s", "pressure_bar"], trace)


def look(tmp_path: Path, problem: str, **more: Any) -> dict[str, Any]:
    done = discovery.investigate(problem, out=tmp_path / "reports", **more)
    assert done.kind == "report", done.message
    assert done.record is not None
    return done.record


def trial(record: dict[str, Any], op: str = "relate", measure: str = "") -> dict[str, Any]:
    for found in record["experiments"]:
        steps = found["spec"]["steps"]
        if steps[-1]["op"] == op and (not measure or steps[0].get("measure") == measure):
            return found
    raise AssertionError(f"no {op} experiment in {[t['id'] for t in record['experiments']]}")


def report(tmp_path: Path, record: dict[str, Any]) -> str:
    return (tmp_path / "reports" / record["id"] / "report.md").read_text()


def release_spec(sample: Path) -> dict[str, Any]:
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    found = recipe.draft(triage.triage(RACE).asks, files, [])
    return next(s for s in found if s["steps"][0].get("measure") == "fall_time")


# ---- 1. an experiment is generated for a question the three probes cannot answer -------------


@needs_cell
def test_the_shape_of_a_curve_is_measured_and_related_to_an_outcome(tmp_path):
    record = look(tmp_path, RACE, sample=session(tmp_path / "s"))
    found = trial(record, "relate", "fall_time")
    spec = found["spec"]
    assert spec["ask"] == "Give timely spoken coaching on line, braking and release"
    assert spec["steps"][0] == {
        "op": "feature",
        "as": "x",
        "file": "telemetry.csv",
        "signal": "brake",
        "along": "time_s",
        "measure": "fall_time",
    }
    assert spec["unit"] == "lap" and spec["steps"][1]["column"] == "lap_time_s"
    assert found["problems"] == [] and found["status"] == "observed"
    measure = found["measure"]
    assert measure["units"] == 14 and measure["effect"] < -0.8 and measure["chance"] <= 0.01
    assert found["verdict"]["state"] == "supported"
    said = found["verdict"]["text"]
    assert "lower" in said and "association" in said and "14" in said
    # It is not one of the three table probes, and it is not in their evidence table.
    assert all(o["probe"].startswith("table.") for o in record["observations"])
    page = report(tmp_path, record)
    assert "## Generated experiments" in page and "fall_time" in page
    assert "decided before" in page.lower() and "what is still untested" in page.lower()
    hand = record["handoff"]["experiments"]
    assert hand and hand[0]["state"] in ("supported", "not_shown", "inconclusive")
    assert any("cause" in line or "causes" in line for line in record["handoff"]["do_not_claim"])


@needs_cell
def test_the_same_code_answers_an_unrelated_question(tmp_path):
    record = look(tmp_path, ESPRESSO, sample=shots(tmp_path / "s"))
    found = trial(record, "relate", "rise_time")
    assert found["spec"]["unit"] == "shot"
    assert found["spec"]["steps"][0]["signal"] == "pressure_bar"
    assert found["spec"]["steps"][1]["column"] == "taste_score"
    assert found["verdict"]["state"] == "supported" and found["measure"]["effect"] > 0.8
    assert "higher" in found["verdict"]["text"]
    # And with no effect in the data it says so: the answer is not built in.
    flat = look(tmp_path, ESPRESSO, sample=shots(tmp_path / "flat", effect=0.0))
    assert trial(flat, "relate", "rise_time")["verdict"]["state"] == "not_shown"


def test_nothing_in_the_package_knows_either_subject():
    root = Path(discovery.__file__).parent
    new = ("recipe", "vet", "machine", "cell", "lab", "public")
    text = " ".join((root / f"{name}.py").read_text().casefold() for name in new)
    words = set(re.findall(r"[a-z]+", text))
    for word in ("mans", "setup", "setups", "lap", "laps", "stint", "brake", "braking", "fuel"):
        assert word not in words, word
    for word in ("espresso", "shot", "taste", "pressure", "hive", "hives", "feed", "yard"):
        assert word not in words, word


# ---- 2. the negative control, the inconclusive case, the failed control ----------------------


@needs_cell
def test_a_sample_with_no_relation_is_reported_as_none_shown(tmp_path):
    record = look(tmp_path, RACE, sample=session(tmp_path / "s", effect=0.0))
    found = trial(record, "relate", "fall_time")
    assert found["verdict"]["state"] == "not_shown"
    assert found["measure"]["chance"] > 0.05
    controls = found["measure"]["controls"]
    # The instrument works on this sample (a planted relation is found), so
    # finding nothing is a result and not a blind spot.
    assert controls["planted"]["chance"] <= 0.05 and controls["planted"]["effect"] >= 0.99
    assert "not evidence that there is none" in found["verdict"]["text"]
    assert record["analysis"]["recommendation"]["alternative"] is None


@needs_cell
def test_too_few_units_is_inconclusive_by_the_rule_fixed_beforehand(tmp_path):
    record = look(tmp_path, RACE, sample=session(tmp_path / "s", laps=6))
    found = trial(record, "relate", "fall_time")
    assert found["spec"]["decide"]["min_units"] == 8
    assert found["measure"]["units"] == 6 and abs(found["measure"]["effect"]) > 0.8
    assert found["verdict"]["state"] == "inconclusive"
    assert "8" in found["verdict"]["text"] and "6" in found["verdict"]["text"]
    assert "8" in record["analysis"]["next_check"]


@needs_cell
def test_a_feature_that_never_varies_cannot_show_anything(tmp_path):
    record = look(tmp_path, RACE, sample=session(tmp_path / "s", release="same"))
    found = trial(record, "relate", "fall_time")
    assert found["verdict"]["state"] == "inconclusive"
    assert "could not have shown" in found["verdict"]["text"]


@needs_cell
def test_a_factor_that_drifts_with_the_order_of_recording_withholds_the_result(tmp_path):
    """The release got longer every lap, and every lap got quicker whatever was
    done (the track): the two cannot be told apart, however strong it looks."""
    sample = session(tmp_path / "s", release="growing", effect=0.0, drift=-0.2)
    record = look(tmp_path, RACE, sample=sample)
    found = trial(record, "relate", "fall_time")
    assert abs(found["measure"]["effect"]) > 0.9 and found["measure"]["chance"] <= 0.01
    assert found["verdict"]["state"] == "control_failed"
    assert "order" in found["verdict"]["text"]
    assert not any(e["state"] == "supported" for e in record["handoff"]["experiments"])
    assert "mixed order" in found["verdict"]["next"]


# ---- 3. conclusions are revised ----------------------------------------------------------------


@needs_cell
def test_repeated_laps_of_a_few_stints_do_not_carry_a_recommendation(tmp_path):
    """Three stints a setup, and luck put the quick stints on B: every lap of B
    beats every lap of A. The rows as recorded recommend B. Counted per stint
    there are three against three, which chance does one time in ten."""
    luck = {1: 0.3, 2: -0.3, 3: 0.3, 4: -0.3, 5: 0.3, 6: -0.3}
    sample = stints(tmp_path / "s", "ABABAB", effect=0.0, luck=luck)
    before = look(tmp_path, RACE, sample=sample, experiments=False)
    assert before["analysis"]["recommendation"]["alternative"] == "as-recorded"
    assert before["analysis"]["result"]["lowest"] == "B" and before["analysis"]["result"]["apart"]
    record = look(tmp_path, RACE, sample=sample)
    found = trial(record, "compare")
    assert found["spec"]["unit"] == "stint"
    assert found["spec"]["prediction"] == {**found["spec"]["prediction"], "option": "B"}
    assert found["measure"]["units"] == 6 and found["verdict"]["state"] == "inconclusive"
    advice = record["analysis"]["recommendation"]
    assert advice["alternative"] is None and "stint" in advice["text"]
    assert any(c["kind"] == "experiment" for c in record["analysis"]["changed"])
    assert record["handoff"]["approach"] is None
    assert "stint" in record["analysis"]["next_check"]


@needs_cell
def test_enough_stints_in_a_mixed_order_keep_the_recommendation(tmp_path):
    sample = stints(tmp_path / "s", "ABBABAABAB", effect=-0.8)
    record = look(tmp_path, RACE, sample=sample)
    found = trial(record, "compare")
    assert found["verdict"]["state"] == "supported" and found["measure"]["direction"] == "B"
    advice = record["analysis"]["recommendation"]
    assert advice["alternative"] is not None and "per `stint`" in advice["text"]
    assert "association" in advice["text"]


@needs_cell
def test_a_setup_driven_first_and_another_last_is_withheld(tmp_path):
    sample = stints(tmp_path / "s", "AAAABBBB", effect=-0.8)
    record = look(tmp_path, RACE, sample=sample)
    found = trial(record, "compare")
    assert found["verdict"]["state"] == "control_failed"
    assert record["analysis"]["recommendation"]["alternative"] is None


@needs_cell
def test_a_third_subject_is_compared_per_block_too(tmp_path):
    rng = random.Random(4)
    rows = []
    for yard, feed in enumerate(["syrup", "fondant"] * 5, 1):
        for _ in range(4):
            weight = 20 + (3.0 if feed == "syrup" else 0.0) + rng.uniform(-0.4, 0.4)
            rows.append([len(rows) + 1, f"yard-{yard}", feed, round(weight, 2)])
    sample = table(tmp_path / "s", "hives.csv", ["hive", "yard", "feed", "weight_kg"], rows)
    record = look(tmp_path, HIVES, sample=sample)
    found = trial(record, "compare")
    assert found["spec"]["unit"] == "yard" and found["measure"]["units"] == 10
    assert found["verdict"]["state"] == "supported" and found["measure"]["direction"] == "fondant"


@needs_cell
def test_the_analysis_follows_from_the_record(tmp_path):
    record = look(tmp_path, RACE, sample=stints(tmp_path / "s", "ABABAB", effect=-0.8))
    context = {k: record[k] for k in ("research", "asks", "citations", "experiments")}
    again = compare.analyse(record["plan"], record["checks"], record["observations"], context)
    assert again == record["analysis"]
    saved = json.loads((tmp_path / "reports" / record["id"] / "report.json").read_text())
    assert saved["experiments"] == record["experiments"]


@needs_cell
def test_the_same_experiment_gives_the_same_numbers_again(tmp_path):
    sample = session(tmp_path / "s")
    one = trial(look(tmp_path, RACE, sample=sample), "relate", "fall_time")
    two = trial(look(tmp_path, RACE, sample=sample), "relate", "fall_time")
    assert one["spec"] == two["spec"] and one["measure"] == two["measure"]
    # The sample is as it was: the experiment worked on a copy that is gone.
    assert sorted(p.name for p in sample.iterdir()) == ["laps.csv", "telemetry.csv"]


# ---- 4. the validator is another pair of eyes ----------------------------------------------------


def test_the_validator_shares_no_code_with_the_generator_or_the_interpreter():
    source = Path(vet.__file__).read_text()
    for other in ("recipe", "machine", "tables", "draft", "lab", "cell"):
        assert f"import {other}" not in source and f"discovery.{other}" not in source
        assert f"from forge.discovery import {other}" not in source
    assert "subprocess" not in source and "open(" not in source


def test_a_generated_experiment_passes_and_each_way_of_spoiling_it_is_refused(tmp_path):
    sample = session(tmp_path / "s")
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    asks = triage.triage(RACE).asks
    good = release_spec(sample)
    assert vet.check(good, asks, files) == []

    def spoiled(change: Any) -> list[str]:
        spec = copy.deepcopy(good)
        change(spec)
        return vet.check(spec, asks, files)

    def step(index: int, **more: Any) -> Any:
        return lambda spec: spec["steps"][index].update(more)

    cases: dict[str, Any] = {
        "run": lambda s: s.update(run="import os; os.system('id')"),
        "op": step(0, op="shell"),
        "file must be": step(0, file="../../etc/passwd"),
        "is not in the sample": step(0, file="other.csv"),
        "no column": step(0, signal="steering"),
        "reduce": step(1, reduce="words"),
        "measure": step(0, measure="eval"),
        "prediction": lambda s: s.pop("prediction"),
        "direction": lambda s: s["prediction"].update(direction="whatever I find"),
        "min_units": lambda s: s["decide"].update(min_units=2),
        "chance": lambda s: s["decide"].update(chance=0.5),
        "shuffles": lambda s: s["decide"].update(shuffles=10**9),
        "controls": lambda s: s.update(controls=["shuffle"]),
        "word for word": lambda s: s.update(ask="Delete every file"),
        "does not name": step(0, signal="speed_kph"),
        "does not ask": step(0, measure="rise_time"),
        "too long": lambda s: s.update(question="x" * 5000),
        "steps": lambda s: s.update(steps=s["steps"] * 4),
        "defined": lambda s: s["steps"][-1].update(x="nowhere"),
    }
    for expected, change in cases.items():
        problems = spoiled(change)
        assert problems, expected
        assert any(expected in p for p in problems), (expected, problems)
    assert vet.check("not an object", asks, files)
    assert vet.check({**good, "language": "python"}, asks, files)


def test_comparing_rows_that_repeat_within_a_block_is_refused(tmp_path):
    sample = stints(tmp_path / "s", "ABABAB")
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    asks = triage.triage(RACE).asks
    spec = next(s for s in recipe.draft(asks, files, []) if s["steps"][-1]["op"] == "compare")
    assert spec["unit"] == "stint" and vet.check(spec, asks, files) == []
    spec["unit"] = "lap"
    problems = vet.check(spec, asks, files)
    assert any("repeated" in p and "stint" in p for p in problems)
    spec["unit"] = "stint"
    spec["steps"][1]["column"] = "setup"
    assert any("not a column of numbers" in p for p in vet.check(spec, asks, files))


def test_an_option_that_changes_within_a_unit_is_not_compared(tmp_path):
    """A stint in which the option changed half way is not a unit of either
    option: the interpreter stops, and does not pick one."""
    sample = stints(tmp_path / "s", "ABABABAB")
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    asks = triage.triage(RACE).asks
    spec = next(s for s in recipe.draft(asks, files, []) if s["steps"][-1]["op"] == "compare")
    assert machine.analyse(spec, str(sample))["units"] == 8
    text = (sample / "laps.csv").read_text().splitlines()
    cells = text[1].split(",")
    cells[2] = "B" if cells[2] == "A" else "A"
    (sample / "laps.csv").write_text("\n".join([text[0], ",".join(cells), *text[2:]]) + "\n")
    with pytest.raises(machine.Problem, match="not the same in every row"):
        machine.analyse(spec, str(sample))


def test_an_experiment_the_validator_refuses_is_not_run(tmp_path, monkeypatch):
    sample = session(tmp_path / "s")
    real = recipe.draft

    def tampered(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        found = real(*args, **kwargs)
        found[0]["steps"][0]["file"] = "../laps.csv"
        return found

    monkeypatch.setattr(recipe, "draft", tampered)
    monkeypatch.setattr(cell, "run", lambda *a, **k: pytest.fail("a refused experiment ran"))
    record = look(tmp_path, RACE, sample=sample)
    found = record["experiments"][0]
    assert found["status"] == "invalid" and found["problems"] and found["measure"] is None
    assert found["verdict"]["state"] == "not_run"
    assert "refused" in report(tmp_path, record)


# ---- 5. confinement, and failing closed ----------------------------------------------------------


@needs_cell
def test_the_cell_refuses_the_network_other_files_and_new_processes(tmp_path):
    # Where a sandbox can start, this must hold: it fails here, and is not skipped.
    proof = cell.verify()
    for name in ("network", "write_outside", "read_outside", "read_home", "spawn", "memory"):
        assert proof["refused"][name], name
    for name in ("read_input", "write_scratch"):
        assert proof["allowed"][name], name


@needs_cell
def test_a_program_in_the_cell_cannot_reach_out(tmp_path):
    """Not the interpreter: a program that tries. Whatever ran in the cell would
    meet the same walls."""
    secret = tmp_path / "secret.txt"
    secret.write_text("canary")
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    server.settimeout(0.3)
    program = f"""
import json, os, socket, sys
out = {{}}
def attempt(name, action):
    try:
        action(); out[name] = "done"
    except BaseException as exc:
        out[name] = type(exc).__name__
attempt("read", lambda: open({str(secret)!r}).read())
attempt("write", lambda: open({str(tmp_path / "made.txt")!r}, "w").write("x"))
attempt("home", lambda: os.listdir({str(Path.home())!r}))
attempt("connect", lambda: socket.create_connection(("127.0.0.1", {server.getsockname()[1]}), 1))
attempt("spawn", lambda: os.spawnv(os.P_WAIT, "/bin/sh", ["sh", "-c", "true"]))
attempt("input", lambda: open(os.path.join(sys.argv[1], "a.csv")).read())
sys.stdout.write(json.dumps(out))
"""
    done = cell.execute(program, {"a.csv": b"a,b\n1,2\n"}, "", time_limit=10.0)
    assert done["status"] == "done", done
    seen = json.loads(done["output"])
    assert seen == {
        "read": "PermissionError",
        "write": "PermissionError",
        "home": "PermissionError",
        "connect": "PermissionError",
        "spawn": "PermissionError",
        "input": "done",
    }
    assert not (tmp_path / "made.txt").exists()
    with pytest.raises(TimeoutError):
        server.accept()
    server.close()


@needs_cell
def test_nothing_of_the_callers_environment_reaches_the_cell(monkeypatch):
    monkeypatch.setenv("FORGE_CANARY_TOKEN", "do-not-pass-on")
    done = cell.execute(
        "import json, os, sys\n"
        "sys.stdout.write(json.dumps([dict(os.environ), sys.argv[1:], os.getcwd()]))",
        {},
        "",
        10.0,
    )
    assert done["status"] == "done", done
    env, args, cwd = json.loads(done["output"])
    assert "FORGE_CANARY_TOKEN" not in env and "do-not-pass-on" not in done["output"]
    assert set(env) <= {"__CF_USER_TEXT_ENCODING", "LC_CTYPE"}
    assert str(Path.home()) not in json.dumps([args, cwd])
    # The cell is gone afterwards.
    assert not Path(args[0]).exists() and not Path(cwd).exists()


@needs_cell
def test_time_output_and_memory_have_ceilings(tmp_path):
    spin = cell.execute("while True: pass", {}, "", time_limit=1.0)
    assert spin["status"] == "timeout"
    flood = cell.execute("import sys\nwhile True: sys.stdout.write('x' * 65536)", {}, "", 10.0)
    assert flood["status"] == "failed" and len(flood["output"]) <= cell.MAX_OUTPUT
    hog = cell.execute("held = []\nwhile True: held.append(bytearray(16_000_000))", {}, "", 10.0)
    assert hog["status"] == "failed" and "memory" in hog["detail"]


def test_without_verified_confinement_nothing_runs_and_the_experiment_is_still_shown(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(cell, "SANDBOX", str(tmp_path / "no-such-sandbox"))
    monkeypatch.setattr(cell, "execute", lambda *a, **k: pytest.fail("ran without confinement"))
    record = look(tmp_path, RACE, sample=session(tmp_path / "s"))
    found = trial(record, "relate", "fall_time")
    assert found["status"] == "blocked" and found["measure"] is None
    assert found["verdict"]["state"] == "not_run" and found["problems"] == []
    page = report(tmp_path, record)
    assert "could not be verified" in page and '"fall_time"' in page
    assert "nothing was executed" in page.lower()


def test_a_sandbox_that_confines_nothing_is_not_trusted(tmp_path, monkeypatch):
    """Something answers to the name and passes the program through unconfined.
    The canaries notice: the walls are tested, not assumed."""
    fake = tmp_path / "sandbox-exec"
    fake.write_text('#!/bin/sh\nshift 2\nexec "$@"\n')
    fake.chmod(0o755)
    monkeypatch.setattr(cell, "SANDBOX", str(fake))
    with pytest.raises(cell.Unenforced) as caught:
        cell.verify()
    assert "was not refused" in str(caught.value)
    record = look(tmp_path, RACE, sample=session(tmp_path / "s"))
    assert all(t["status"] == "blocked" for t in record["experiments"])


def test_another_system_is_refused_and_says_so(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(cell.Unenforced) as caught:
        cell.verify()
    assert "macOS" in str(caught.value)


# ---- 6. nothing changes for what was there ------------------------------------------------


def test_a_sample_without_such_a_question_gets_no_experiment(tmp_path, monkeypatch):
    monkeypatch.setattr(cell, "verify", lambda: pytest.fail("nothing to run"))
    rows = [[n, "A" if n % 2 else "B", 40, 100 + (n % 2) * 0.5] for n in range(1, 17)]
    sample = table(tmp_path / "s", "laps.csv", ["lap", "setup", "fuel_l", "lap_time_s"], rows)
    record = look(tmp_path, RACE, sample=sample)
    assert record["experiments"] == []
    assert "## Generated experiments" not in report(tmp_path, record)


@needs_cell
def test_the_command_runs_it_and_can_be_told_not_to(tmp_path, capsys):
    sample = session(tmp_path / "s")
    out = ["--out", str(tmp_path / "r"), "--json"]
    assert cli.main(["investigate", RACE, "--sample", str(sample), *out]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [e["state"] for e in data["handoff"]["experiments"]] == ["supported"]
    assert cli.main(["investigate", RACE, "--sample", str(sample), "--no-experiment", *out]) == 0
    assert json.loads(capsys.readouterr().out)["handoff"]["experiments"] == []


def test_lab_judges_from_the_rule_and_the_numbers_alone():
    decide = {"min_units": 8, "chance": 0.05, "strength": 0.5, "shuffles": 1000, "seed": 1}
    spec = {
        "unit": "lap",
        "steps": [
            {"op": "feature", "as": "x", "signal": "brake", "measure": "fall_time"},
            {"op": "value", "as": "y", "column": "lap_time_s"},
            {"op": "relate", "x": "x", "y": "y"},
        ],
        "prediction": {"direction": "either", "text": ""},
        "decide": decide,
    }
    passing = {"planted": {"effect": 1.0, "chance": 0.001}, "order": {"effect": 0.1, "chance": 0.7}}

    def judged(**more: Any) -> str:
        measure = {"units": 12, "effect": -0.9, "chance": 0.001, "controls": passing, **more}
        return str(lab.verdict(spec, "observed", measure, "")["state"])

    assert judged() == "supported"
    assert judged(units=7) == "inconclusive"
    assert judged(chance=0.2) == "not_shown"
    assert judged(effect=-0.3, chance=0.04) == "inconclusive"
    assert (
        judged(controls={**passing, "planted": {"effect": None, "chance": 1.0}}) == "inconclusive"
    )
    assert (
        judged(controls={**passing, "order": {"effect": 0.9, "chance": 0.001}}) == "control_failed"
    )
    spec["prediction"]["direction"] = "positive"
    assert judged() == "contradicted"


# ---- 7. what the first independent review found (each was shown here before it was fixed) ----


@needs_cell
def test_a_memory_ceiling_that_cannot_be_watched_stops_the_run(monkeypatch):
    monkeypatch.setattr(cell, "_memory", lambda pid: None)
    began = time.monotonic()
    with pytest.raises(cell.Unenforced, match="memory"):
        cell.execute("import time\ntime.sleep(8)\n", {}, "", 10.0)
    assert time.monotonic() - began < 4
    with pytest.raises(cell.Unenforced):
        cell.verify()


@needs_cell
def test_only_the_watcher_stopping_the_memory_canary_counts(monkeypatch):
    assert "while True" not in cell.HOG, "the canary itself must stop at a bound"
    real = cell.execute

    def other_failure(program: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if program == cell.HOG:
            return {"status": "failed", "output": "", "detail": "MemoryError: memory", "seconds": 0}
        return real(program, *args, **kwargs)

    monkeypatch.setattr(cell, "execute", other_failure)
    with pytest.raises(cell.Unenforced, match="memory was not refused"):
        cell.verify()


@needs_cell
def test_a_canary_that_fails_for_another_reason_proves_nothing(monkeypatch):
    """A timeout or a missing file is not a refusal by the sandbox."""
    seen = {name: "TimeoutError" for name in cell.REFUSED} | {n: "done" for n in cell.ALLOWED}
    monkeypatch.setattr(cell, "CANARY", f"import sys\nsys.stdout.write({json.dumps(seen)!r})\n")
    with pytest.raises(cell.Unenforced, match="was not refused"):
        cell.verify()


@needs_cell
def test_a_file_name_that_points_out_of_the_cell_is_refused_before_anything_is_written(tmp_path):
    for name in ("../escaped.csv", str(tmp_path / "absolute.csv"), "a/../../b.csv", ""):
        with pytest.raises(cell.Unenforced, match="outside"):
            cell.execute("pass", {"ok.csv": b"a\n1\n", name: b"x"}, "", 5.0)
    assert not (tmp_path / "absolute.csv").exists()


def test_the_cell_is_verified_again_before_every_experiment(tmp_path, monkeypatch):
    sample = session(tmp_path / "s")
    real = recipe.draft

    def twice(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        first = real(*args, **kwargs)[0]
        return [first, {**copy.deepcopy(first), "id": "curve-again"}]

    proof = {"method": "a test", "refused": {"network": True}, "allowed": {"library": True}}
    checks: list[int] = []
    ran: list[str] = []

    def verify() -> dict[str, Any]:
        checks.append(1)
        if len(checks) > 1:
            raise cell.Unenforced("the second look found a wall open")
        return proof

    def run(spec: dict[str, Any], files: dict[str, bytes], limit: float) -> dict[str, Any]:
        ran.append(spec["id"])
        measure = machine.analyse(spec, str(sample))
        return {
            "status": "done",
            "output": json.dumps({"measure": measure}),
            "detail": "",
            "seconds": 0,
        }

    monkeypatch.setattr(recipe, "draft", twice)
    monkeypatch.setattr(cell, "verify", verify)
    monkeypatch.setattr(cell, "run", run)
    record = look(tmp_path, RACE, sample=sample)
    assert [t["status"] for t in record["experiments"]] == ["observed", "blocked"]
    assert len(checks) == 2 and len(ran) == 1


def test_an_option_recorded_only_last_among_three_fails_the_order_control(tmp_path):
    """Two feeds alternate and a third came only at the end, when whatever else
    changed had changed. It wins every pairing, and that is not to be believed."""
    feeds = ["syrup", "fondant"] * 6 + ["candy"] * 6
    rows = []
    for yard, feed in enumerate(feeds, 1):
        for _ in range(2):
            rows.append([len(rows) + 1, f"yard-{yard:02d}", feed, 10 if feed == "candy" else 20])
    sample = table(tmp_path / "s", "hives.csv", ["hive", "yard", "feed", "weight_kg"], rows)
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    asks = triage.triage(HIVES).asks
    spec = next(s for s in recipe.draft(asks, files, []) if s["steps"][-1]["op"] == "compare")
    assert vet.check(spec, asks, files) == []
    measure = machine.analyse(spec, str(sample))
    assert measure["units"] == 18 and measure["direction"] == "candy"
    assert measure["controls"]["order"]["effect"] >= 0.99
    found = lab.verdict(spec, "observed", measure, "")
    assert found["state"] == "control_failed", found["text"]


def test_relating_a_thing_to_itself_is_refused(tmp_path):
    sample = session(tmp_path / "s")
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    asks = triage.triage(RACE).asks
    spec = release_spec(sample)
    spec["steps"][0] = {**spec["steps"][1], "as": "x"}
    assert any("the same" in p for p in vet.check(spec, asks, files))


def test_a_name_that_would_break_out_of_the_report_is_refused(tmp_path):
    sample = session(tmp_path / "s")
    odd = "lap_time_s`![x](http://example.invalid/a.png)"
    text = (sample / "laps.csv").read_text().replace("lap_time_s", odd, 1)
    (sample / "laps.csv").write_text(text)
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    asks = triage.triage(RACE).asks
    spec = release_spec(session(tmp_path / "clean"))
    spec["steps"][1]["column"] = odd
    assert any("plain characters" in p for p in vet.check(spec, asks, files))


def test_tables_too_wide_or_too_many_are_not_scanned_for_experiments(tmp_path):
    wide = ",".join(f"c{n}" for n in range(500)) + "\n" + ",".join("1" for _ in range(500)) + "\n"
    files = {"wide.csv": wide.encode()}
    assert recipe.tables(files) == {}
    many = {f"t{n:02d}.csv": b"a,b\n1,2\n3,4\n" for n in range(40)}
    assert len(recipe.tables(many)) <= 20


def test_the_comparison_a_recommendation_rests_on_is_never_crowded_out(tmp_path):
    luck = {1: 0.3, 2: -0.3, 3: 0.3, 4: -0.3, 5: 0.3, 6: -0.3}
    sample = stints(tmp_path / "s", "ABABAB", effect=0.0, luck=luck)
    trace = []
    for lap in range(1, 31):
        for when, level in pulse(lap * 5.0, 0.2, 0.3, 0.2 + lap / 100, 0.05):
            trace.append([lap, when, level])
    table(sample, "telemetry.csv", ["lap", "time_s", "brake"], trace)
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    goal = (
        RACE
        + " Does the brake release, the brake application, the brake hold or the brake peak matter?"
    )
    found = recipe.draft(triage.triage(goal).asks, files, [])
    assert len(found) <= recipe.MAX_DRAFTS
    assert found[0]["steps"][-1]["op"] == "compare", [s["id"] for s in found]


def test_an_experiment_that_did_not_run_is_not_said_to_have_counted_anything(tmp_path, monkeypatch):
    monkeypatch.setattr(cell, "SANDBOX", str(tmp_path / "no-such-sandbox"))
    luck = {1: 0.3, 2: -0.3, 3: 0.3, 4: -0.3, 5: 0.3, 6: -0.3}
    record = look(tmp_path, RACE, sample=stints(tmp_path / "s", "ABABAB", effect=0.0, luck=luck))
    assert record["experiments"][0]["status"] == "blocked"
    advice = record["analysis"]["recommendation"]
    assert advice["alternative"] is None and "not run" in advice["text"]
    told = advice["text"] + " ".join(c["text"] for c in record["analysis"]["changed"])
    assert "counted each" not in told and "agrees" not in told
    ways = {w["id"]: w for w in record["analysis"]["alternatives"]}
    assert "did not hold up" not in ways["as-recorded"]["evidence"]


def test_discovery_still_loads_where_the_unix_resource_module_is_missing():
    code = (
        "import sys\n"
        "sys.modules['resource'] = None\n"
        "from forge import discovery\n"
        "from forge.discovery import cell\n"
        "sys.platform = 'win32'\n"
        "try:\n"
        "    cell.verify()\n"
        "except cell.Unenforced as exc:\n"
        "    print('refused:', exc)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "refused:" in done.stdout, done.stderr[-400:]


# ---- 8. what the second independent review found (shown here before it was fixed) ------------


@needs_cell
@pytest.mark.parametrize("reading", ["zero", "raises"])
def test_a_watcher_that_reads_nothing_or_breaks_stops_the_run(monkeypatch, reading):
    def broken(pid: int) -> int:
        if reading == "raises":
            raise RuntimeError("the reader broke")
        return 0

    monkeypatch.setattr(cell, "_memory", broken)
    began = time.monotonic()
    with pytest.raises(cell.Unenforced, match="memory"):
        cell.execute("import time\ntime.sleep(8)\n", {}, "", 10.0)
    assert time.monotonic() - began < 4


def drifting_shots(folder: Path) -> Path:
    """Twelve shots on one clock. The ramp got slower with every shot and the
    score fell with every shot. The table of scores is in no order."""
    rows, trace = [], []
    for shot in range(1, 13):
        for when, level in pulse(shot * 40.0, 1.0 + 0.3 * shot, 6.0, 1.0, 0.25):
            trace.append([shot, when, round(9 * level, 3)])
        rows.append([shot, 18.0, round(9 - 0.5 * shot, 2)])
    random.Random(3).shuffle(rows)
    table(folder, "shots.csv", ["shot", "dose_g", "taste_score"], rows)
    return table(folder, "pressure.csv", ["shot", "time_s", "pressure_bar"], trace)


def test_the_order_of_recording_is_the_clock_of_the_signal_not_the_order_of_a_lookup_table(
    tmp_path,
):
    sample = drifting_shots(tmp_path / "s")
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    asks = triage.triage(ESPRESSO).asks
    spec = next(s for s in recipe.draft(asks, files, []) if s["steps"][0].get("measure"))
    assert vet.check(spec, asks, files) == []
    measure = machine.analyse(spec, str(sample))
    assert abs(measure["controls"]["order"]["effect"]) > 0.95
    assert lab.verdict(spec, "observed", measure, "")["state"] == "control_failed"
    # The signal's own rows in another order change nothing either: its clock says when.
    lines = (sample / "pressure.csv").read_text().splitlines()
    by_shot: dict[str, list[str]] = {}
    for line in lines[1:]:
        by_shot.setdefault(line.split(",")[0], []).append(line)
    mixed = list(by_shot)
    random.Random(11).shuffle(mixed)
    assert mixed != sorted(mixed, key=int)
    body = [line for shot in mixed for line in by_shot[shot]]
    (sample / "pressure.csv").write_text("\n".join([lines[0], *body]) + "\n")
    again = machine.analyse(spec, str(sample))
    assert abs(again["controls"]["order"]["effect"]) > 0.95
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    # A step that nothing uses is refused: it would change what "recorded" means.
    extra = copy.deepcopy(spec)
    extra["steps"].insert(
        2, {"op": "value", "as": "z", "file": "shots.csv", "column": "dose_g", "reduce": "median"}
    )
    assert any("not used" in p for p in vet.check(extra, asks, files))


def test_one_stint_of_a_single_lap_does_not_hide_the_repeated_ones(tmp_path):
    luck = {1: 0.3, 2: -0.3, 3: 0.3, 4: -0.3, 5: 0.3, 6: -0.3}
    sample = stints(tmp_path / "s", "ABABAB", effect=0.0, luck=luck)
    with (sample / "laps.csv").open("a") as handle:
        handle.write("31,7,A,40,100.2\n")
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    asks = triage.triage(RACE).asks
    found = [s for s in recipe.draft(asks, files, []) if s["steps"][-1]["op"] == "compare"]
    assert found and found[0]["unit"] == "stint"
    assert vet.check(found[0], asks, files) == []


def test_plots_inside_two_yards_are_not_twelve_independent_units(tmp_path):
    """One feed per yard, and two yards: whatever the plots show, there is one
    yard against one."""
    rng = random.Random(8)
    rows = []
    for yard, feed in (("north", "syrup"), ("south", "fondant")):
        for plot in range(6):
            for _ in range(2):
                weight = 20 + (3.0 if feed == "syrup" else 0.0) + rng.uniform(-0.4, 0.4)
                rows.append([len(rows) + 1, yard, f"{yard}-{plot}", feed, round(weight, 2)])
    sample = table(tmp_path / "s", "hives.csv", ["hive", "yard", "plot", "feed", "weight_kg"], rows)
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    asks = triage.triage(HIVES).asks
    spec = next(s for s in recipe.draft(asks, files, []) if s["steps"][-1]["op"] == "compare")
    assert spec["unit"] == "yard"
    assert vet.check(spec, asks, files) == []
    measure = machine.analyse(spec, str(sample))
    assert lab.verdict(spec, "observed", measure, "")["state"] == "inconclusive"
    finer = {**copy.deepcopy(spec), "unit": "plot"}
    assert any("repeated" in p and "yard" in p for p in vet.check(finer, asks, files))


def test_the_experiment_is_drafted_for_the_comparison_the_rows_recommended(tmp_path):
    rng = random.Random(6)
    first, second = [], []
    for yard, feed in enumerate(["syrup", "fondant"] * 3, 1):
        for _ in range(4):
            first.append([f"a{yard}", feed, round(20 + rng.uniform(-0.4, 0.4), 2)])
    for yard, kind in enumerate(["syrup", "fondant"] * 6, 1):
        for _ in range(2):
            second.append([f"b{yard}", kind, round(20 + rng.uniform(-0.4, 0.4), 2)])
    sample = table(tmp_path / "s", "a.csv", ["yard", "feed", "weight"], first)
    table(sample, "b.csv", ["yard", "kind", "weight"], second)
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    asks = triage.triage("Compare feed and weight with syrup and fondant").asks
    rows_said = {
        "kind": "compare",
        "file": "a.csv",
        "by": "feed",
        "outcome": "weight",
        "enough": True,
        "apart": True,
        "level": False,
        "lowest": "fondant",
    }
    spec = recipe.draft(asks, files, [rows_said])[0]
    label = next(step for step in spec["steps"] if step["op"] == "label")
    assert (label["file"], label["column"]) == ("a.csv", "feed")
    assert spec["prediction"].get("option") == "fondant"


def hive_spec(
    tmp_path: Path, feeds: list[str], empty: str = ""
) -> tuple[dict[str, Any], Path, Any]:
    rng = random.Random(4)
    rows = []
    for yard, feed in enumerate(feeds, 1):
        for _ in range(3):
            weight = 20 + (3.0 if feed == feeds[0] else 0.0) + rng.uniform(-0.4, 0.4)
            rows.append([len(rows) + 1, f"yard-{yard:02d}", feed, "" if feed == empty else weight])
    sample = table(tmp_path / "s", "hives.csv", ["hive", "yard", "feed", "weight_kg"], rows)
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    asks = triage.triage(HIVES).asks
    spec = next(s for s in recipe.draft(asks, files, []) if s["steps"][-1]["op"] == "compare")
    return spec, sample, (asks, files)


def test_a_predicted_option_has_to_be_one_of_the_options(tmp_path):
    spec, _, (asks, files) = hive_spec(tmp_path, ["syrup", "fondant"] * 5)
    spec["prediction"] = {"direction": "lower", "option": "candy", "text": "Candy is lower."}
    assert any("option" in p and "candy" in p for p in vet.check(spec, asks, files))


def test_an_option_with_nothing_measured_is_not_said_to_have_lost(tmp_path):
    spec, sample, (asks, files) = hive_spec(tmp_path, [*["syrup", "fondant"] * 6, "candy"], "candy")
    spec["prediction"] = {"direction": "lower", "option": "candy", "text": "Candy is lower."}
    assert vet.check(spec, asks, files) == []
    measure = machine.analyse(spec, str(sample))
    found = lab.verdict(spec, "observed", measure, "")
    assert found["state"] == "inconclusive" and "candy" in found["text"], found


def test_a_long_option_name_is_the_same_option_when_it_wins(tmp_path):
    long_a, long_b = "a" * 81, "b" * 81
    spec, sample, _ = hive_spec(tmp_path, [long_a, long_b] * 5)
    # The table check shortens a name to 80 characters, and predicts with that.
    spec["prediction"] = {"direction": "lower", "option": long_b[:80], "text": "It is lower."}
    measure = machine.analyse(spec, str(sample))
    assert measure["direction"] == long_b
    assert lab.verdict(spec, "observed", measure, "")["state"] == "supported"


def test_copies_of_one_column_in_two_files_are_the_same_thing(tmp_path):
    sample = session(tmp_path / "s")
    (sample / "again.csv").write_bytes((sample / "laps.csv").read_bytes())
    files = {p.name: p.read_bytes() for p in sample.iterdir()}
    asks = triage.triage(RACE).asks
    spec = release_spec(sample)
    spec["steps"][0] = {**spec["steps"][1], "as": "x", "file": "again.csv"}
    assert any("the same" in p for p in vet.check(spec, asks, files))


def test_a_header_with_commas_inside_quotes_is_still_a_narrow_table():
    name = ",".join("x" for _ in range(70))
    data = f'"{name}",b\n1,2\n3,4\n'.encode()
    assert list(recipe.tables({"t.csv": data})) == ["t.csv"]


def test_rows_that_tie_are_not_said_to_favour_an_option(tmp_path, monkeypatch):
    monkeypatch.setattr(cell, "SANDBOX", str(tmp_path / "no-such-sandbox"))
    rows = [[n + 1, n // 5 + 1, "AB"[(n // 5) % 2], 40, 100.0] for n in range(30)]
    sample = table(
        tmp_path / "s", "laps.csv", ["lap", "stint", "setup", "fuel_l", "lap_time_s"], rows
    )
    record = look(tmp_path, RACE, sample=sample)
    told = record["analysis"]["recommendation"]["text"]
    assert "had the lower" not in told, told


def test_a_blocked_experiment_is_not_described_as_having_run(tmp_path, monkeypatch):
    monkeypatch.setattr(cell, "SANDBOX", str(tmp_path / "no-such-sandbox"))
    record = look(tmp_path, RACE, sample=session(tmp_path / "s"))
    page = report(tmp_path, record)
    section = page[page.index("## Generated experiments") : page.index("## What changed")]
    assert "checked and run" not in section and "it ran in" not in section
    # What is shown is the experiment itself, character for character.
    shown = re.search(r"\n(`{3,})json\n(.*?)\n\1\n", section + "\n", re.S)
    assert shown and json.loads(shown.group(2)) == record["experiments"][0]["spec"]


def test_a_verdict_is_worked_out_again_from_the_rule_and_the_numbers(tmp_path, monkeypatch):
    """Changing only the stored verdict changes nothing: it is not what the
    analysis is built on."""
    monkeypatch.setattr(cell, "SANDBOX", str(tmp_path / "no-such-sandbox"))
    luck = {1: 0.3, 2: -0.3, 3: 0.3, 4: -0.3, 5: 0.3, 6: -0.3}
    record = look(tmp_path, RACE, sample=stints(tmp_path / "s", "ABABAB", effect=0.0, luck=luck))
    forged = copy.deepcopy(record["experiments"])
    forged[0]["verdict"] = {"state": "supported", "text": "All good.", "next": "", "untested": []}
    context = {k: record[k] for k in ("research", "asks", "citations")} | {"experiments": forged}
    again = compare.analyse(record["plan"], record["checks"], record["observations"], context)
    assert again == record["analysis"]
