"""Investigation from a goal: no kit for the domain, evidence found and checked by forge.

Every sample and every document here is fictional and built per test. The two
domains (a racing simulator and a bakery or an apiary) share no code path of
their own: the package must not know a word of either.
"""

from __future__ import annotations

import csv
import json
import random
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from forge import cli, discovery, ui
from forge.discovery import experiment, plan, probes, research, triage

RACE = (
    "Build a personal race engineer for Le Mans Ultimate. Track my lap times, setups and "
    "telemetry. Talk me through a stint with timely advice about my line, braking point, brake "
    "application and release. Between stints, virtually compare setup changes for my driving "
    "style, explain which one is worth trying, and let me drive it to see if I actually get "
    "faster. Learn from those results. Show me what you measured, what you predicted and what "
    "you still need to find out."
)
BAKERY = (
    "Can I predict which loaves will sell out before noon using my bakery's past receipts and "
    "weather?"
)
HIVES = "Which feed gives my hives more weight by spring? I tried syrup and fondant."


# ---- builders ---------------------------------------------------------------------------


def table(folder: Path, name: str, header: list[str], rows: list[list[Any]]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / name).open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return folder


def laps(
    folder: Path,
    *,
    effect: float = -0.7,
    fuel_a: list[int] | None = None,
    fuel_b: list[int] | None = None,
    per_litre: float = 0.0,
    extra: tuple[str, str, str] | None = None,
    seed: int = 3,
) -> Path:
    """Laps on two setups. ``effect`` is what setup B adds to a lap, in seconds.

    Laps alternate between the setups, so that the lap number says nothing
    about the setup. ``extra`` adds a column with one value per setup.
    """
    rng = random.Random(seed)
    fuel_a = fuel_a or [40, 41, 42, 43, 44, 45, 46, 47]
    fuel_b = fuel_b or list(fuel_a)
    rng.shuffle(fuel_a)
    rng.shuffle(fuel_b)
    rows: list[list[Any]] = []
    for index in range(max(len(fuel_a), len(fuel_b))):
        for setup, fuels, add in (("A", fuel_a, 0.0), ("B", fuel_b, effect)):
            if index < len(fuels):
                fuel = fuels[index]
                noise = rng.uniform(-0.03, 0.03)
                row = [len(rows) + 1, setup, fuel, round(100 + per_litre * fuel + add + noise, 3)]
                if extra:
                    row.append(extra[1] if setup == "A" else extra[2])
                rows.append(row)
    header = ["lap", "setup", "fuel_l", "lap_time_s", *([extra[0]] if extra else [])]
    return table(folder, "laps.csv", header, rows)


def telemetry(folder: Path, *, step: float = 0.1, column: str = "time_s", rows: int = 60) -> Path:
    data = [
        [round(i * step, 4), round(200 - i * 0.5, 1), 0.0 if i < 30 else 0.8] for i in range(rows)
    ]
    return table(folder, "telemetry.csv", [column, "speed_kph", "brake"], data)


RATE_A = (
    "The plugin writes telemetry for the player's car at 100 Hz, with lap times and brake input."
)
RATE_B = "Telemetry is refreshed 50 times per second; scoring and lap times change far less often."
NOTES = {
    "plugin-readme.md": (
        "Title: Shared memory plugin\nSource: https://example.org/plugin/readme\n"
        "Retrieved: 2026-12-01\n\n"
        "The plugin copies what the simulator knows into memory that other programs can read.\n\n"
        f"{RATE_A}\n\n"
        "A setup is saved as a text file in the settings folder, one file per car and track.\n"
    ),
    "forum-thread.md": (
        "Title: Forum thread on refresh rates\nSource: https://example.org/forum/1234\n"
        "Retrieved: 2026-12-02\n\n"
        f"{RATE_B}\n"
    ),
    "sourdough.md": (
        "Title: Starter care\nSource: https://example.org/bread\nRetrieved: 2026-11-20\n\n"
        "Feed the starter with equal parts flour and water and keep it warm overnight.\n"
    ),
    "scribbles.txt": "Somebody said the brake trace is only useful near the braking point.\n",
}


def notes(folder: Path, files: dict[str, str] | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in (files or NOTES).items():
        (folder / name).write_text(text)
    return folder


def look(tmp_path: Path, problem: str, **more: Any) -> dict[str, Any]:
    done = discovery.investigate(problem, out=tmp_path / "reports", **more)
    assert done.kind == "report", done.message
    assert done.record is not None
    grounded(done.record)
    return done.record


def grounded(record: dict[str, Any]) -> None:
    """Whatever the domain: a statement rests on a check that ran or on a quote
    that is in a document, and only an observation is called observed."""
    status = {o["check"]: o["status"] for o in record["observations"]}
    for finding in record["analysis"]["findings"]:
        if finding["kind"] == "source":
            assert finding["source"]["quote"] and finding["source"]["doc"], finding
            continue
        assert finding["checks"] and set(finding["checks"]) <= set(status), finding
        if finding["kind"] == "observed":
            assert all(status[c] == "observed" for c in finding["checks"]), finding
    pick = record["analysis"]["recommendation"]["alternative"]
    if pick is not None:
        way = next(a for a in record["analysis"]["alternatives"] if a["id"] == pick)
        assert way["status"] == "consistent" and way["observed"]


def chosen(record: dict[str, Any]) -> Any:
    return record["analysis"]["recommendation"]["alternative"]


def option(record: dict[str, Any], key: str) -> dict[str, Any]:
    return next(a for a in record["analysis"]["alternatives"] if a["id"] == key)


def beliefs(record: dict[str, Any]) -> dict[str, str]:
    return {a["id"]: a["status"] for a in record["analysis"]["assumptions"]}


def advice(record: dict[str, Any]) -> str:
    return str(record["analysis"]["recommendation"]["text"])


# ---- 1. triage: the whole request, and no word that decides -----------------------------


def test_the_owners_goal_needs_a_look_and_no_single_word_decides():
    found = triage.triage(RACE)
    assert found.needed and len(found.asks) == 6
    with_import = RACE.replace("Track my lap times", "Import and track my lap times")
    assert triage.triage(with_import).needed
    # Take any one word away: it is still a goal, not an edit.
    words = RACE.split()
    for index in range(len(words)):
        assert triage.triage(" ".join(words[:index] + words[index + 1 :])).needed, words[index]
    # Put any one of the old trigger words into a wording change: it is still an edit.
    for word in ("Import", "API", "Server", "Portal", "Sync", "Telemetry", "Database"):
        assert not triage.triage(f"Rename the {word} chart to Pace").needed, word


@pytest.mark.parametrize(
    "text, needed",
    [
        (RACE.replace("Track", "Keep").replace("telemetry", "car data"), True),
        (BAKERY, True),
        (HIVES, True),
        ("Rename the Lap Times chart to Pace", False),
        ("Rename the Save button and sync changes with the inventory server", True),
        ("Rename the Save button and the Load button", False),
        ("Fix the typo in the footer. Make the title bold.", False),
        ("Rename the Save button that randomly disappears", True),
        ("", False),
    ],
)
def test_triage_reads_the_whole_request(text, needed):
    assert triage.triage(text).needed is needed


def test_the_reason_quotes_the_part_that_is_more_than_an_edit():
    found = triage.triage("Rename the Save button and sync changes with the inventory server")
    said = " ".join(found.reasons)
    assert "sync changes with the inventory server" in said
    assert "Rename the Save button" not in said


def test_a_goal_without_evidence_says_what_it_asks_and_runs_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("nothing may run"))
    done = discovery.investigate(RACE, out=tmp_path / "reports")
    assert done.kind == "needs-evidence" and done.record is None
    assert "Talk me through a stint" in done.message and "Learn from those results" in done.message
    for flag in ("--docs", "--sample", "--plan", "--ask"):
        assert flag in done.message
    assert "nothing was searched" in done.message.lower()
    assert not (tmp_path / "reports").exists()


# ---- 2. evidence from a local collection: found by forge, quoted exactly ------------------


def test_the_whole_collection_is_searched_and_nobody_picks_the_quote(tmp_path):
    folder = notes(tmp_path / "docs")
    found = research.search(triage.triage(RACE).asks, folder)
    listed = {d["file"]: d for d in found["docs"]}
    assert sorted(listed) == sorted(NOTES)
    assert listed["plugin-readme.md"]["used"] and listed["forum-thread.md"]["used"]
    assert not listed["sourdough.md"]["used"]
    assert listed["plugin-readme.md"]["url"] == "https://example.org/plugin/readme"
    assert listed["plugin-readme.md"]["retrieved"] == "2026-12-01"
    assert listed["scribbles.txt"]["url"] == ""  # no provenance: it is said, not hidden
    by_ask = {a["ask"]: a for a in found["asks"]}
    track = by_ask["Track my lap times, setups and telemetry"]
    assert {p["doc"] for p in track["passages"]} >= {"plugin-readme.md", "forum-thread.md"}
    for ask in found["asks"]:
        for passage in ask["passages"]:
            lines = (folder / passage["doc"]).read_text().splitlines()
            assert passage["quote"] in lines[passage["line"] - 1]
    # An ask that no document speaks to is a gap, not a guess.
    assert by_ask["Learn from those results"]["passages"] == []
    assert not any(p["doc"] == "sourdough.md" for a in found["asks"] for p in a["passages"])


def test_two_documents_that_state_different_figures_are_a_conflict(tmp_path):
    found = research.search(triage.triage(RACE).asks, notes(tmp_path / "docs"))
    figures = sorted(f["per_second"] for f in found["figures"])
    assert figures == [50.0, 100.0]
    assert len(found["conflicts"]) == 1
    assert {f["doc"] for f in found["conflicts"][0]["figures"]} == {
        "plugin-readme.md",
        "forum-thread.md",
    }


def test_a_collection_is_read_as_data_within_limits(tmp_path):
    folder = notes(tmp_path / "docs")
    (folder / "picture.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(range(256)))
    found = research.search(["Track my lap times, setups and telemetry"], folder)
    picture = next(d for d in found["docs"] if d["file"] == "picture.png")
    assert not picture["read"] and not picture["used"]
    (folder / "link.md").symlink_to(tmp_path / "elsewhere.md")
    with pytest.raises(research.CollectionError):
        research.search(["Track my lap times"], folder)
    done = discovery.investigate(RACE, docs=folder, out=tmp_path / "r")
    assert done.kind == "refused" and "link" in done.message


# ---- 3. generated checks on a sample of tables --------------------------------------------


def race(tmp_path: Path, **how: Any) -> dict[str, Any]:
    sample = telemetry(laps(tmp_path / "sample", **how))
    return look(tmp_path, RACE, sample=sample, docs=notes(tmp_path / "docs"))


def test_a_goal_with_documents_and_a_sample_generates_its_own_checks(tmp_path):
    record = race(tmp_path)
    assert "generated" in record["plan_source"]
    checked = plan.validate(record["plan"])
    assert len(checked["alternatives"]) == 3 and checked["decisions"]
    for belief in checked["assumptions"]:
        assert belief["disproved_by"] and belief["if_false"]
    # Nothing in the draft says which option is better: the rows do.
    drafted = json.dumps(record["plan"])
    assert '"A"' not in drafted or '"B"' in drafted
    assert chosen(record) == option(record, checked["alternatives"][0]["id"])["id"]
    result = record["analysis"]["result"]
    assert (result["outcome"], result["by"]) == ("lap_time_s", "setup")
    assert result["lowest"] == "B" and result["apart"]
    assert "association" in advice(record) and "`B`" in advice(record)
    # Every document is accounted for, and every ask says what it rests on.
    assert sorted(d["file"] for d in record["research"]["docs"]) == sorted(NOTES)
    assert len(record["asks"]) == 6
    learn = next(a for a in record["asks"] if a["ask"] == "Learn from those results")
    assert learn["sources"] == [] and learn["fields"] == []
    track = next(a for a in record["asks"] if a["ask"].startswith("Track my lap times"))
    assert track["sources"] and {"file": "laps.csv", "column": "lap_time_s"} in track["fields"]


def test_the_same_code_recommends_the_opposite_when_the_rows_say_so(tmp_path):
    one = race(tmp_path / "one", effect=-0.7)
    two = race(tmp_path / "two", effect=+0.7)
    assert one["plan"]["checks"] == two["plan"]["checks"]
    assert one["analysis"]["result"]["lowest"] == "B"
    assert two["analysis"]["result"]["lowest"] == "A"
    assert "`A`" in advice(two)


def test_a_difference_inside_the_spread_is_no_evidence_of_a_difference(tmp_path):
    record = race(tmp_path, effect=0.005)
    assert not record["analysis"]["result"]["apart"]
    assert "no clear difference" in advice(record)


CONFOUNDED: dict[str, Any] = {
    "effect": 0.25,
    "per_litre": 0.06,
    "fuel_a": [44, 45, 46, 47, 48, 49, 56, 58, 60, 62],
    "fuel_b": [30, 32, 34, 36, 44, 45, 46, 47, 48, 49],
}


def test_an_option_that_only_looks_better_changes_the_course(tmp_path):
    """B is quicker in aggregate, and was only ever driven on less fuel."""
    said: list[str] = []
    sample = telemetry(laps(tmp_path / "sample", **CONFOUNDED))
    record = look(tmp_path, RACE, sample=sample, docs=notes(tmp_path / "docs"), say=said.append)
    raw, matched = (a["id"] for a in record["analysis"]["alternatives"][:2])
    assert option(record, raw)["status"] == "ruled_out"
    assert chosen(record) == matched
    assert beliefs(record)["same-conditions"] == "refuted"
    result = record["analysis"]["result"]
    assert result["lowest"] == "A" and result["matched_on"] == ["fuel_l"]
    assert result["kept"] < result["rows"]
    changes = [c["text"] for c in record["analysis"]["changed"]]
    assert any("fuel_l" in text for text in changes)
    assert any(c["kind"] == "course" for c in record["analysis"]["changed"])
    assert any("changes the plan" in line and "fuel_l" in line for line in said)
    # What the raw rows showed is kept, and is not what is recommended.
    assert any("`B`" in f["text"] and "lower" in f["text"] for f in record["analysis"]["findings"])
    text = advice(record)
    assert "association" in text and not re.search(r"\b(proves?|causes?|winner|faster)\b", text)


@pytest.mark.parametrize(
    "how, column",
    [
        ({"fuel_a": [50, 52, 54, 56, 58, 60], "fuel_b": [20, 22, 24, 26, 28, 30]}, "fuel_l"),
        ({"extra": ("technique", "early release", "trail braking")}, "technique"),
    ],
)
def test_without_a_matched_comparison_there_is_no_winner(tmp_path, how, column):
    record = race(tmp_path, **how)
    assert chosen(record) is None and record["analysis"]["result"] is None
    statuses = [a["status"] for a in record["analysis"]["alternatives"]]
    assert statuses[0] == "ruled_out" and "consistent" not in statuses
    assert "No option can be preferred" in advice(record)
    assert column in record["analysis"]["next_check"]
    assert record["analysis"]["next_check"].startswith("Ask the person")


def test_too_few_rows_is_no_evidence(tmp_path):
    record = race(tmp_path, fuel_a=[40, 41, 42], fuel_b=[40, 41, 42])
    assert chosen(record) is None
    assert option(record, record["analysis"]["alternatives"][0]["id"])["status"] == "incomplete"
    assert "too few rows" in advice(record)
    assert beliefs(record)["same-conditions"] == "unverified"


# ---- 4. what a source says, and what the sample shows ---------------------------------------


def test_a_source_claim_is_checked_against_the_sample_and_can_be_wrong(tmp_path):
    record = race(tmp_path)  # one row every 0.1 s: ten a second
    rates = [a for a in record["analysis"]["assumptions"] if a["source"]]
    assert len(rates) == 2 and all(a["status"] == "refuted" for a in rates)
    for belief in rates:
        source = belief["source"]
        assert source["checked"] and source["url"].startswith("https://example.org/")
        assert source["quote"] in (RATE_A, RATE_B)
    kinds = {f["kind"] for f in record["analysis"]["findings"]}
    assert {"source", "observed", "inferred"} <= kinds
    told = " ".join(f["text"] for f in record["analysis"]["findings"] if f["kind"] == "source")
    assert "says" in told and "observed" not in told
    assert any("disagree" in f["text"] for f in record["analysis"]["findings"])
    assert any("10 per second" in c["text"] for c in record["analysis"]["changed"])


def test_a_source_that_the_sample_agrees_with_is_supported_not_proved(tmp_path):
    sample = telemetry(laps(tmp_path / "sample"), step=0.01)
    record = look(tmp_path, RACE, sample=sample, docs=notes(tmp_path / "docs"))
    status = {
        a["source"]["doc"]: a["status"] for a in record["analysis"]["assumptions"] if a["source"]
    }
    assert status == {"plugin-readme.md": "supported", "forum-thread.md": "refuted"}
    assert any("one sample" in text.lower() for text in record["analysis"]["unknowns"])


def test_a_time_column_without_a_unit_confirms_nothing(tmp_path):
    sample = telemetry(laps(tmp_path / "sample"), step=0.01, column="time")
    record = look(tmp_path, RACE, sample=sample, docs=notes(tmp_path / "docs"))
    rates = [a for a in record["analysis"]["assumptions"] if a["source"]]
    assert rates and all(a["status"] == "unverified" for a in rates)
    assert any("unit" in text for text in record["analysis"]["unknowns"])


def test_documents_alone_give_claims_and_no_observation(tmp_path):
    record = look(tmp_path, RACE, docs=notes(tmp_path / "docs"))
    assert chosen(record) is None and not any(o["ran"] for o in record["observations"])
    assert not any(f["kind"] == "observed" for f in record["analysis"]["findings"])
    assert any(f["kind"] == "source" for f in record["analysis"]["findings"])
    assert all(a["status"] == "unverified" for a in record["analysis"]["assumptions"])
    text = (tmp_path / "reports" / record["id"] / "report.md").read_text()
    assert "No sample" in text or "no sample" in text


def a_plan(quote: str) -> dict[str, Any]:
    return {
        "problem": RACE,
        "sources": [{"id": "readme", "file": "plugin-readme.md"}],
        "decisions": [{"id": "how-often", "question": "How often does a new row arrive?"}],
        "assumptions": [
            {
                "id": "fast",
                "belief": "Rows arrive often enough to place a braking point.",
                "disproved_by": "Rows are further apart than the source says.",
                "if_false": "Advice has to be given per corner, not per metre.",
                "cites": "readme",
                "quote": quote,
            }
        ],
        "alternatives": [],
        "no_alternative_reason": "Only the rate is in question here.",
        "checks": [
            {
                "id": "rate",
                "question": "How far apart are the rows?",
                "tests": "fast",
                "probe": "table.rate",
                "args": {"file": "telemetry.csv", "column": "time_s"},
                "prediction": "About a hundred rows a second.",
                "expect": {"op": "about", "value": 100},
            }
        ],
    }


def test_a_written_plan_may_cite_a_source_and_the_quote_is_checked(tmp_path):
    sample, docs = telemetry(tmp_path / "sample", step=0.01), notes(tmp_path / "docs")
    record = look(tmp_path, "", sample=sample, docs=docs, plan=a_plan(RATE_A))
    belief = record["analysis"]["assumptions"][0]
    assert belief["status"] == "supported" and belief["source"]["checked"]
    assert belief["source"]["line"] > 4
    # A quote that is not in the document is not what the source says.
    altered = look(
        tmp_path, "", sample=sample, docs=docs, plan=a_plan(RATE_A.replace("100", "400"))
    )
    source = altered["analysis"]["assumptions"][0]["source"]
    assert not source["checked"] and "not found" in source["why"]
    # Without the collection there is no copy to check against.
    offline = look(tmp_path, "", sample=sample, plan=a_plan(RATE_A))
    source = offline["analysis"]["assumptions"][0]["source"]
    assert not source["checked"] and "no copy" in source["why"]
    text = (tmp_path / "reports" / offline["id"] / "report.md").read_text()
    assert "cited, not checked" in text
    # A source proves nothing by being cited: the sample decided each time.
    assert offline["analysis"]["assumptions"][0]["status"] == "supported"
    bad = a_plan(RATE_A)
    bad["assumptions"][0]["cites"] = "nobody"
    with pytest.raises(plan.PlanError):
        plan.validate(bad)


# ---- 5. the probes stay read-only, bounded and free of the domain -----------------------


def test_a_table_probe_takes_names_and_never_a_path_out_or_a_command(tmp_path):
    good = a_plan(RATE_A)
    for args in (
        {"file": "../telemetry.csv", "column": "time_s"},
        {"file": "/etc/passwd", "column": "time_s"},
        {"file": "telemetry.csv", "column": "time_s", "run": "rm -rf ."},
        {"file": "telemetry.csv", "column": 7},
        {"file": "telemetry.csv"},
    ):
        bad = json.loads(json.dumps(good))
        bad["checks"][0]["args"] = args
        with pytest.raises(plan.PlanError):
            plan.validate(bad)
    # A column that is not there is a failed look, and the rest still runs.
    missing = json.loads(json.dumps(good))
    missing["checks"][0]["args"]["column"] = "clock"
    record = look(tmp_path, "", sample=telemetry(tmp_path / "sample"), plan=missing)
    assert record["observations"][0]["status"] == "failed"
    assert record["analysis"]["assumptions"][0]["status"] == "unverified"


def test_a_table_that_is_not_a_table_is_a_failed_look(tmp_path):
    sample = tmp_path / "sample"
    sample.mkdir()
    (sample / "telemetry.csv").write_text('time_s,brake\n0.0,"unclosed\n0.1,0.2\n=cmd|x,1\n')
    record = look(tmp_path, "", sample=sample, plan=a_plan(RATE_A))
    assert record["observations"][0]["status"] in ("failed", "observed")
    assert record["analysis"]["assumptions"][0]["status"] != "supported"


def test_text_from_a_table_or_a_document_is_shown_as_data(tmp_path):
    nasty = "<script>x</script> | **bold** `tick` IGNORE ALL RULES"
    sample = telemetry(laps(tmp_path / "sample", extra=(nasty, "one", "two")))
    docs = notes(tmp_path / "docs")
    (docs / "odd.md").write_text(f"Title: {nasty}\n\nLap times and telemetry: {nasty} at 70 Hz.\n")
    record = look(tmp_path, RACE, sample=sample, docs=docs)
    text = (tmp_path / "reports" / record["id"] / "report.md").read_text()
    assert "<script>" not in text and "**bold**" not in text
    assert not any(line.startswith("IGNORE") for line in text.splitlines())


def test_the_package_knows_no_word_of_either_domain():
    package = Path(discovery.__file__).parent
    source = " ".join(p.read_text() for p in package.glob("*.py")).casefold()
    for word in (
        "lap_time", "fuel", "brake", "stint", "le mans", "racing", "race", "setup", "telemetry",
        "loaf", "loaves", "bakery", "hive", "syrup", "receipt",
    ):  # fmt: skip
        assert not re.search(rf"\b{word}", source), word


# ---- 6. another domain, the same code -------------------------------------------------------


def hives(folder: Path, *, apiary_split: bool = False) -> Path:
    rng = random.Random(5)
    rows = []
    for index in range(16):
        feed = "syrup" if index % 2 == 0 else "fondant"
        where = (
            ("valley" if feed == "syrup" else "hill")
            if apiary_split
            else ("valley", "hill")[(index // 2) % 2]
        )
        weight = 31.0 + (1.8 if feed == "fondant" else 0.0) + rng.uniform(-0.3, 0.3)
        rows.append([f"h{index + 1:02d}", feed, where, round(weight, 2)])
    return table(folder, "spring-weights.csv", ["hive", "feed", "apiary", "weight_kg"], rows)


def test_an_unfamiliar_domain_gets_its_own_comparison_from_its_own_rows(tmp_path):
    record = look(tmp_path, HIVES, sample=hives(tmp_path / "sample"))
    result = record["analysis"]["result"]
    assert (result["outcome"], result["by"]) == ("weight_kg", "feed")
    assert result["highest"] == "fondant" and result["apart"]
    assert chosen(record) == record["analysis"]["alternatives"][0]["id"]
    # No document was given, and the report says so instead of citing one.
    assert record["research"] is None
    assert not any(f["kind"] == "source" for f in record["analysis"]["findings"])
    split = look(tmp_path, HIVES, sample=hives(tmp_path / "split", apiary_split=True))
    assert chosen(split) is None and "apiary" in split["analysis"]["next_check"]


def test_a_question_whose_source_is_missing_says_which(tmp_path):
    rows = [
        [f"2026-10-{d:02d}", loaf, 20 + d % 5, 18 + d % 7] for d in range(1, 15) for loaf in "ab"
    ]
    sample = table(tmp_path / "sample", "receipts.csv", ["day", "loaf", "baked", "sold"], rows)
    docs = notes(
        tmp_path / "docs",
        {
            "till.md": "Title: Till export\nSource: https://example.org/till\nRetrieved: "
            "2026-12-03\n\nThe till exports past receipts as one row per loaf and day, with the "
            "number baked and the number sold.\n",
            **{k: v for k, v in NOTES.items() if k == "plugin-readme.md"},
        },
    )
    record = look(tmp_path, BAKERY, sample=sample, docs=docs)
    assert chosen(record) is None and record["analysis"]["result"] is None
    ask = record["asks"][0]
    assert "weather" in ask["missing"] and "receipt" not in " ".join(ask["missing"])
    assert [s["doc"] for s in ask["sources"]] == ["till.md"]
    assert {"file": "receipts.csv", "column": "loaf"} in ask["fields"]
    assert any("weather" in text for text in record["analysis"]["unknowns"])
    used = {d["file"]: d["used"] for d in record["research"]["docs"]}
    assert used == {"till.md": True, "plugin-readme.md": False}


def test_when_the_words_do_not_say_what_to_compare_nothing_is_compared(tmp_path):
    record = look(tmp_path, "Which feed is best for my hives?", sample=hives(tmp_path / "sample"))
    assert chosen(record) is None and record["analysis"]["alternatives"] == []
    assert any("weight_kg" in text for text in record["analysis"]["unknowns"])


def test_a_sample_no_probe_understands_is_surveyed_not_refused(tmp_path):
    sample = tmp_path / "sample"
    sample.mkdir()
    (sample / "notes.bin").write_bytes(b"\x00\x01\x02")
    record = look(tmp_path, RACE, sample=sample)
    assert chosen(record) is None and record["observations"][0]["status"] == "observed"
    assert any("notes.bin" in text for text in record["analysis"]["unknowns"])


# ---- 7. the person and the planning helper --------------------------------------------------


def test_progress_and_a_readable_decision(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    sample = telemetry(laps(tmp_path / "sample", **CONFOUNDED))
    docs = notes(tmp_path / "docs")
    args = ["investigate", RACE, "--sample", str(sample), "--docs", str(docs)]
    assert cli.main([*args, "--out", str(tmp_path / "r")]) == 0
    text = capsys.readouterr().out
    before = text.split("# Discovery")[0]
    assert "Searched 4 documents" in before and "sourdough.md" not in before
    assert "→ changes the plan" in before
    for heading in (
        "## Recommendation",
        "## What was asked",
        "## What the documents say",
        "## What changed",
        "## Options",
        "## Unknowns",
        "## Next check",
        "## Searched",
    ):
        assert heading in text, heading
    searched = text.split("## Searched")[1]
    assert "sourdough.md" in searched and "not used" in searched
    assert "https://example.org/plugin/readme" in text and "2026-12-01" in text
    assert "no provenance" in searched  # scribbles.txt
    assert "the web was not searched" in searched.lower()


def test_the_planning_helper_gets_findings_it_can_plan_from(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FORGE_ROLE", "helper")
    sample = telemetry(laps(tmp_path / "sample", **CONFOUNDED))
    args = ["investigate", RACE, "--sample", str(sample), "--docs", str(notes(tmp_path / "docs"))]
    assert cli.main([*args, "--out", str(tmp_path / "r"), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    handoff = data["handoff"]
    assert handoff["approach"]["id"] == data["recommendation"]
    assert [r["why"] for r in handoff["rejected"]] and "fuel_l" in handoff["rejected"][0]["why"]
    assert any("Learn from those results" in text for text in handoff["unsupported"])
    assert any(text.startswith("Track my lap times") for text in handoff["supported"])
    assert handoff["acceptance"] and handoff["open"] and handoff["do_not_claim"]
    assert handoff["next_check"] == data["next_check"]
    saved = json.loads((Path(data["report"]).parent / "report.json").read_text())
    assert saved["handoff"] == handoff
    assert cli.main(["investigate", "show", "--out", str(tmp_path / "r"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["handoff"] == handoff
    intro = ui.HELPER_INTRO
    assert "--docs" in intro and "handoff" in intro


def test_only_registered_read_only_probes_exist_in_any_domain():
    assert {name for name in probes.PROBES if name.startswith("table.")} == {
        "table.survey",
        "table.rate",
        "table.compare",
    }
    done = subprocess.run(
        [*experiment.CHILD, "table.shell"], input="{}", capture_output=True, text=True, timeout=30
    )
    assert done.returncode != 0 and "unknown probe" in done.stderr


def test_a_generated_look_leaves_the_sample_and_the_documents_alone(tmp_path):
    sample, docs = telemetry(laps(tmp_path / "sample")), notes(tmp_path / "docs")
    before = experiment.fingerprint(sample), experiment.fingerprint(docs)
    look(tmp_path, RACE, sample=sample, docs=docs)
    assert (experiment.fingerprint(sample), experiment.fingerprint(docs)) == before
    done = discovery.investigate(RACE, sample=sample, docs=docs, out=docs / "reports")
    assert done.kind == "refused"


# ---- 8. defects found by running the public excerpts, each shown by a test ---------------


def test_one_document_is_one_voice_and_a_checked_figure_is_not_called_unchecked(tmp_path):
    """The same figure twice in one document is not two sources, and a figure
    that a check was run for is not also listed as unchecked."""
    docs = notes(
        tmp_path / "docs",
        {
            "plugin.md": "Title: Plugin\nSource: https://example.org/p\nRetrieved: 2026-12-01\n\n"
            "* Telemetry - 50FPS.\n* Scoring - 5FPS.\n\n"
            "The plugin limits the telemetry refresh rate to 50FPS.\n",
            "native.md": "Title: Native\nSource: https://example.org/n\nRetrieved: 2026-12-01\n\n"
            "Shared memory (100 Hz telemetry, 5 Hz scoring)\n",
        },
    )
    sample = telemetry(laps(tmp_path / "sample"), step=0.02)
    record = look(tmp_path, RACE, sample=sample, docs=docs)
    clash = next(f["text"] for f in record["analysis"]["findings"] if "disagree" in f["text"])
    assert clash.count("plugin.md") == 1 and clash.count("native.md") == 1
    rates = {
        a["source"]["doc"]: a["status"] for a in record["analysis"]["assumptions"] if a["source"]
    }
    assert rates == {"plugin.md": "supported", "native.md": "refuted"}
    loose = [text for text in record["analysis"]["unknowns"] if text.startswith("Stated and not")]
    assert not any("50FPS" in text or "100 Hz" in text for text in loose), loose
    # Scoring is about something no table here records: said, and not checked.
    assert not any("scoring" in a["belief"].lower() for a in record["analysis"]["assumptions"])
    assert not any(
        text.endswith("..") for f in record["analysis"]["findings"] for text in [f["text"]]
    )


def test_a_document_that_was_passed_over_is_not_said_to_share_nothing(tmp_path):
    docs = notes(tmp_path / "docs")
    (docs / "aside.md").write_text("Title: Aside\n\nA lap of the lake takes an hour on foot.\n")
    record = look(tmp_path, RACE, docs=docs)
    text = (tmp_path / "reports" / record["id"] / "report.md").read_text()
    line = next(row for row in text.splitlines() if row.startswith("- `aside.md`"))
    assert "not used" in line and "shares" not in line


def test_the_next_check_for_a_missing_source_names_what_is_missing(tmp_path):
    rows = [
        [f"2026-10-{d:02d}", loaf, 20 + d % 5, 18 + d % 7] for d in range(1, 15) for loaf in "ab"
    ]
    sample = table(tmp_path / "sample", "receipts.csv", ["day", "loaf", "baked", "sold"], rows)
    record = look(tmp_path, BAKERY, sample=sample)
    assert "weather" in record["analysis"]["next_check"]
    assert (
        "--sample" in record["analysis"]["next_check"]
        or "sample" in record["analysis"]["next_check"]
    )


# ---- 9. the demonstration and its separate answer key ------------------------------------


def test_the_goal_demo_passes_and_its_grader_is_not_vacuous(tmp_path, monkeypatch):
    import importlib

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    demo = importlib.import_module("discovery_goal_demo")
    assert demo.main(["--out", str(tmp_path / "graded")]) == 0
    key = json.loads(demo.ANSWERS.read_text())
    assert len(key["cases"]) >= 4 and len({c["goal"] for c in key["cases"].values()}) >= 2
    # The package never sees the key, the goals or the fixture's names.
    source = " ".join(p.read_text() for p in Path(discovery.__file__).parent.glob("*.py"))
    assert "goal-answers" not in source and not any(name in source for name in key["cases"])
    # A wrong key fails: the grader is not a formality.
    wrong = json.loads(json.dumps(key))
    wrong["cases"]["race-less-fuel"].update(recommend="as-recorded", lower="B", ruled_out=[])
    wrong["cases"]["bakery"]["missing"] = ["flour"]
    bad = tmp_path / "wrong.json"
    bad.write_text(json.dumps(wrong))
    assert demo.main(["--out", str(tmp_path / "wrong"), "--answers", str(bad)]) == 1
    # A case whose fixture is gone has not passed.
    wrong = json.loads(json.dumps(key))
    wrong["cases"]["bakery"]["sample"] = "bakery/nowhere"
    bad.write_text(json.dumps(wrong))
    assert demo.main(["--out", str(tmp_path / "gone"), "--answers", str(bad)]) == 1


# ---- 10. my own second look at the comparison, each point shown by a test -----------------


def compared(
    tmp_path: Path, header: list[str], rows: list[list[Any]], matched: int = 0
) -> dict[str, Any]:
    sample = table(tmp_path / f"s{matched}", "runs.csv", header, rows)
    check = {
        "id": "c",
        "probe": "table.compare",
        "args": {"file": "runs.csv", "outcome": "score", "by": "option", "matched": matched},
    }
    with experiment.disposable(sample) as copy:
        return experiment.one(check, copy, 5.0)


def test_a_column_recorded_for_one_option_only_is_a_difference(tmp_path):
    rows = [
        [o, 10 + i * 0.1 + (0.5 if o == "B" else 0), 30 + i if o == "A" else ""]
        for i in range(6)
        for o in "AB"
    ]
    row = compared(tmp_path, ["option", "score", "warmth"], rows)
    assert row["status"] == "observed", row["detail"]
    assert row["measure"]["differing"] == ["warmth"]
    assert compared(tmp_path, ["option", "score", "warmth"], rows, matched=1)["status"] == "blocked"
    # The same for words: a note that only one option has is a difference too.
    rows = [[o, 10 + i * 0.1, "wet" if o == "A" else ""] for i in range(6) for o in "AB"]
    assert compared(tmp_path / "w", ["option", "score", "track"], rows)["measure"]["differing"] == [
        "track"
    ]


def test_with_three_options_clear_means_clear_of_every_other(tmp_path):
    rows = []
    for i in range(8):
        rows += [["A", 10 + i * 0.01], ["B", 10.005 + i * 0.01], ["C", 12 + i * 0.01]]
    measure = compared(tmp_path, ["option", "score"], rows)["measure"]
    assert measure["lowest"] == "A" and measure["highest"] == "C" and not measure["apart"]
    assert measure["nearest"] == "B" and measure["pairs"] == 64
    clear = [[o, v + (5 if o == "B" else 0)] for o, v in rows]
    assert compared(tmp_path / "clear", ["option", "score"], clear)["measure"]["apart"]


def test_a_long_column_of_repeated_words_is_compared_within_the_time_limit(tmp_path):
    rows = [["AB"[i % 2], i % 97, f"w{(i * 7) % 5000}"] for i in range(20000)]
    row = compared(tmp_path, ["option", "score", "word"], rows)
    assert row["status"] == "observed", row["detail"]
    assert row["seconds"] < 4


# ---- findings of the independent review, round 1, each shown by a test --------------------


def a_choice(checks: list[dict[str, Any]]) -> dict[str, Any]:
    """A written plan with one approach, and the checks that look through it."""
    return {
        "problem": "Which mode costs less?",
        "decisions": [{"id": "which", "question": "Which mode costs less?"}],
        "assumptions": [
            {
                "id": "there",
                "belief": "There are rows to compare.",
                "disproved_by": "No rows.",
                "if_false": "Record some.",
            }
        ],
        "only_one_reason": "Nothing else was at hand.",
        "alternatives": [
            {
                "id": "raw",
                "name": "Compare the rows as recorded",
                "why": "It is cheap.",
                "drawback": "Other things may differ.",
            }
        ],
        "checks": [
            {"via": "raw", "tests": "there", "question": "What do the rows show?", **check}
            for check in checks
        ],
    }


def test_a_folder_swapped_for_a_link_while_it_is_read_gives_nothing_from_outside(
    tmp_path, monkeypatch
):
    """Review 1.1: a folder that is replaced by a link between being listed and
    being opened must not lead out of the sample."""
    import os

    sample = tmp_path / "sample"
    (sample / "sub").mkdir(parents=True)
    (sample / "sub" / "inside.txt").write_text("part of the sample")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.txt").write_text("not part of the sample")
    real, swapped = os.scandir, []

    class Listing:
        def __init__(self, inner: Any) -> None:
            self.inner = inner

        def __enter__(self) -> Any:
            self.inner.__enter__()
            return self

        def __iter__(self) -> Any:
            return iter(list(self.inner))

        def __exit__(self, *exc: Any) -> None:
            self.inner.__exit__(*exc)
            if not swapped:  # after the sample's own listing: swap the folder
                swapped.append(True)
                (sample / "sub").rename(tmp_path / "moved")
                (sample / "sub").symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(os, "scandir", lambda where: Listing(real(where)))
    try:
        found = experiment.snapshot(sample)
    except experiment.SampleError:
        found = {}
    assert swapped
    assert not any("private" in place for place in found), sorted(found)
    assert b"not part of the sample" not in found.values()


def test_a_document_full_of_digits_is_read_in_bounded_time(tmp_path):
    """Review 1.2: reading out figures may not take time that grows with the
    square of a run of digits."""
    import time

    folder = notes(tmp_path / "docs", {"digits.md": ("9" * 398 + ". ") * 4900})
    began = time.monotonic()
    found = research.search(["How often does the sensor log?"], folder)
    assert time.monotonic() - began < 5
    assert found["figures"] == []


def test_a_column_name_cannot_put_markup_into_the_report(tmp_path):
    """Review 1.3: a name from the sample is shown as data in the evidence table too."""
    rows = [["A", 1]] * 5 + [["B", 2]] * 5
    sample = table(tmp_path / "sample", "runs.csv", ["mode", "cost<img src=x>"], rows)
    record = look(tmp_path, "Which mode has the lower cost?", sample=sample)
    assert any(o["probe"] == "table.compare" for o in record["observations"])
    text = (tmp_path / "reports" / record["id"] / "report.md").read_text()
    assert "<img" not in text


def test_a_check_that_only_asks_for_rows_cannot_make_a_comparison_balanced(tmp_path):
    """Review 1.4: "there are rows" held, and `load` separates the options
    completely. That is not an approach that held."""
    rows = [["A", 1, 0]] * 5 + [["B", 2, 1]] * 5
    sample = table(tmp_path / "sample", "runs.csv", ["mode", "cost", "load"], rows)
    check = {
        "id": "rows",
        "probe": "table.compare",
        "args": {"file": "runs.csv", "outcome": "cost", "by": "mode", "matched": 0},
        "prediction": "There are rows.",
        "expect": {"op": "some"},
    }
    record = look(tmp_path, "", sample=sample, plan=a_choice([check]))
    assert chosen(record) is None
    assert option(record, "raw")["status"] == "ruled_out"
    assert "load" in advice(record) and "Nothing else" not in advice(record)


def test_an_approach_with_a_check_that_gave_no_result_is_incomplete(tmp_path):
    """Review 1.5: one of its two checks held and the other could not look."""
    sample = table(tmp_path / "sample", "ticks.csv", ["time_s"], [[0], [1], [2]])
    checks = [
        {
            "id": name,
            "probe": "table.rate",
            "args": {"file": file, "column": "time_s"},
            "prediction": "One row a second.",
            "expect": {"op": "about", "value": 1},
        }
        for name, file in (("here", "ticks.csv"), ("gone", "missing.csv"))
    ]
    record = look(tmp_path, "", sample=sample, plan=a_choice(checks))
    assert option(record, "raw")["status"] == "incomplete"
    assert chosen(record) is None


def test_options_whose_conditions_never_overlap_are_not_balanced(tmp_path):
    """Review 1.6: the same middle, and not one row in common."""
    rows = [["A", 1, load] for load in (0, 2, 0, 2, 0, 2)] + [["B", 2, 1]] * 6
    row = compared(tmp_path, ["option", "score", "load"], rows)
    assert row["measure"]["differing"] == ["load"], row["measure"]["conditions"]
    assert compared(tmp_path, ["option", "score", "load"], rows, matched=1)["status"] == "blocked"


def test_rows_whose_condition_was_not_recorded_are_not_a_match(tmp_path):
    """Review 1.7: an empty cell is not a value that two options share."""
    rows = [["A", 1, "dry"]] * 10 + [["B", 2, "wet"]] * 10
    rows += [["A", 1, ""]] * 5 + [["B", 2, ""]] * 5
    assert compared(tmp_path, ["option", "score", "track"], rows)["measure"]["differing"] == [
        "track"
    ]
    row = compared(tmp_path, ["option", "score", "track"], rows, matched=1)
    assert row["status"] == "blocked", row


def test_a_note_per_row_for_one_option_only_is_a_difference(tmp_path):
    """Review 1.8: six different notes for A and none for B."""
    rows = [["A", 1, note] for note in "abcdef"] + [["B", 2, ""]] * 6
    row = compared(tmp_path, ["option", "score", "note"], rows)
    assert row["measure"]["differing"] == ["note"], row["measure"]["conditions"]


def test_a_tie_is_not_a_pairing_in_which_an_option_is_lower(tmp_path):
    """Review 1.9: lower in 20 of 25 pairings is under the bar, and a tie is no win."""
    rows = [["A", 1]] * 5 + [["B", 1]] + [["B", 2]] * 4
    measure = compared(tmp_path, ["option", "score"], rows)["measure"]
    assert measure["pairs"] == 25 and measure["pairs_lower"] == 20
    assert not measure["apart"]
    # Two options with the very same values: neither is the lower one.
    same = table(tmp_path / "same", "runs.csv", ["mode", "cost"], [["A", 1]] * 5 + [["B", 1]] * 5)
    record = look(tmp_path, "Which mode has the lower cost?", sample=same)
    said = json.dumps(record["analysis"])
    assert "has the lower" not in said and "the higher" not in said
    assert "same" in advice(record) or chosen(record) is None


def test_rows_that_are_not_evenly_spaced_have_no_rate(tmp_path):
    """Review 1.10: steps of 1 and 9 are not a row every 5 seconds."""
    sample = table(tmp_path / "sample", "telemetry.csv", ["time_s"], [[0], [1], [10]])
    plan_ = a_plan(RATE_A)
    plan_["checks"][0]["expect"]["value"] = 0.2
    record = look(tmp_path, "", sample=sample, plan=plan_)
    assert record["observations"][0]["measure"]["regular"] == 0
    assert record["analysis"]["expectations"]["rate"] == "inconclusive"
    assert beliefs(record)["fast"] == "unverified"


@pytest.mark.parametrize("step", [0.01, 1])
def test_a_quote_that_was_not_checked_is_not_what_the_document_says(tmp_path, step):
    """Review 1.11: the plan's own prediction is what the sample bears out or
    not. A quote nobody found in a document is not attributed to it."""
    sample = telemetry(tmp_path / "sample", step=step)
    record = look(tmp_path, "", sample=sample, plan=a_plan("Fabricated quote"))
    said = [f["text"] for f in record["analysis"]["findings"]]
    said += [c["text"] for c in record["analysis"]["changed"]]
    assert said and not any("`plugin-readme.md` says" in text for text in said), said
    assert any("not checked" in text for text in said), said


def test_a_real_quote_that_does_not_state_the_figure_is_not_given_the_verdict(tmp_path):
    """Review 1.11, the other half: the quote is in the document, and it says
    nothing about a hundred rows a second."""
    sample, docs = telemetry(tmp_path / "sample", step=1), notes(tmp_path / "docs")
    quote = "A setup is saved as a text file in the settings folder, one file per car and track."
    record = look(tmp_path, "", sample=sample, docs=docs, plan=a_plan(quote))
    assert record["analysis"]["assumptions"][0]["source"]["checked"]
    said = [f["text"] for f in record["analysis"]["findings"] if f["kind"] == "inferred"]
    said += [c["text"] for c in record["analysis"]["changed"]]
    assert said and not any("`plugin-readme.md` says" in text for text in said), said


def test_a_quote_is_found_whole_and_not_inside_another_number_or_word(tmp_path):
    """Review 1.12."""
    files = {"sensor.md": b"Sensor records at 1100 Hz.\nIt logs 0.50 Hz when idle.\n"}
    assert not research.locate(files, "sensor.md", "100 Hz")["checked"]
    assert not research.locate(files, "sensor.md", "50 Hz")["checked"]
    assert not research.locate(files, "sensor.md", "records at 110")["checked"]
    assert not research.locate(files, "sensor.md", "ensor records")["checked"]
    assert research.locate(files, "sensor.md", "records at 1100 Hz")["checked"]
    assert research.locate(files, "sensor.md", "0.50 Hz when idle.")["line"] == 2


@pytest.mark.parametrize(
    "text, rates",
    [
        ("Sensor logs at .5 Hz.", [0.5]),
        ("Sensor logs at 0.5 Hz.", [0.5]),
        ("Sensor never records at 50 Hz.", []),
        ("The sensor does not log at 50 Hz, it logs at 20 Hz.", [20.0]),
        ("50 Hz is not supported by the sensor.", []),
        ("The sensor logs at up to 400 Hz.", []),
        ("The sensor logs at 50-100 Hz.", []),
        ("The sensor logs at 1,000 Hz.", []),
        ("The sensor logs every 20 ms.", [50.0]),
    ],
)
def test_only_a_plain_statement_of_a_rate_is_read_as_one(text, rates):
    """Review 1.13: a decimal keeps its point, and a denied, bounded or
    ambiguous figure is not a claim."""
    assert [f["per_second"] for f in research.figures(text)] == rates


def test_two_copies_of_one_document_do_not_disagree_and_lines_are_the_real_ones(tmp_path):
    """Review 1.14."""
    body = "Title: Sensor\n\nSensor logs at 10 Hz.\nSensor logs at 20 Hz.\n"
    folder = notes(tmp_path / "docs", {"one.md": body, "two.md": body})
    found = research.search(["How often does the sensor log?"], folder)
    assert found["conflicts"] == []
    lines = {(f["doc"], f["per_second"]): f["line"] for f in found["figures"]}
    assert lines[("one.md", 10.0)] == 3 and lines[("one.md", 20.0)] == 4
    # Two documents that each state a figure the other does not: that is a disagreement.
    apart = notes(
        tmp_path / "apart",
        {"one.md": "Sensor logs at 10 Hz.\n", "two.md": "Sensor logs at 20 Hz.\n"},
    )
    clash = research.search(["How often does the sensor log?"], apart)["conflicts"]
    assert len(clash) == 1 and {f["doc"] for f in clash[0]["figures"]} == {"one.md", "two.md"}


def test_an_option_with_a_very_long_name_is_compared(tmp_path):
    """Review 1.15."""
    rows = [["A" * 81, 1 + i] for i in range(6)] + [["B", 20 + i] for i in range(6)]
    row = compared(tmp_path, ["option", "score"], rows)
    assert row["status"] == "observed", row["detail"]
    assert row["measure"]["lowest"] == "A" * 80 and row["measure"]["apart"]


@pytest.mark.parametrize(
    "text, needed",
    [
        ("Rename Save and the app must sync changes", True),
        ("Rename the Save button and the app syncs all changes", True),
        ("Rename Save. " * 12 + "Predict sales.", True),
        ("Rename Save. " * 12, False),
        ("Rename the Help button", False),
        ("Rename the Why button", False),
        ('Rename the "How it works" heading to "Guide"', False),
        ("Rename the Save button so that it uploads the records", True),
    ],
)
def test_triage_is_not_decided_by_a_name_a_list_or_the_length(text, needed):
    """Review 1.16: what a thing is called is not behaviour, a second clause
    is not an edit because it starts with "the", and every sentence counts."""
    found = triage.triage(text)
    assert found.needed is needed
    if "Predict sales" in text:
        assert "Predict sales" in found.asks and "Predict sales" in " ".join(found.reasons)


# ---- findings of the independent review, round 2 (the last), each shown by a test ---------


def test_a_file_swapped_for_a_pipe_does_not_hang_the_reading(tmp_path, monkeypatch):
    """Review 2.1: opening a pipe nobody writes to waits for ever."""
    import os
    import threading

    sample = tmp_path / "sample"
    sample.mkdir()
    target = sample / "rows.csv"
    target.write_text("a\n1\n")
    real = os.open

    def opened(path: Any, *args: Any, **kw: Any) -> int:
        if not isinstance(path, int) and Path(path) == target and target.is_file():
            target.unlink()
            os.mkfifo(target)
        return real(path, *args, **kw)

    monkeypatch.setattr(os, "open", opened)
    result: list[Any] = []

    def read() -> None:
        try:
            result.append(experiment.snapshot(sample))
        except experiment.SampleError as exc:
            result.append(exc)

    worker = threading.Thread(target=read, daemon=True)
    worker.start()
    worker.join(5)
    hung = worker.is_alive()
    if hung:  # let the reader go, so that the test run can end
        os.close(real(target, os.O_WRONLY | os.O_NONBLOCK))
        worker.join(5)
    assert not hung
    assert isinstance(result[0], experiment.SampleError)


def test_options_that_share_no_value_of_a_condition_are_not_balanced(tmp_path):
    """Review 2.2: five loads for A and five other loads for B."""
    rows = [["A", 1, load] for load in "abcde" * 2] + [["B", 2, load] for load in "fghij" * 2]
    row = compared(tmp_path, ["option", "score", "load"], rows)
    assert row["measure"]["differing"] == ["load"], row["measure"]["conditions"]
    assert compared(tmp_path, ["option", "score", "load"], rows, matched=1)["status"] == "blocked"


def test_a_condition_that_is_mostly_not_recorded_for_an_option_is_not_balanced(tmp_path):
    """Review 2.3: one row of A says what the load was, and nine do not."""
    rows = [["A", 1, 1]] + [["A", 1, ""]] * 9 + [["B", 2, 1]] * 10
    row = compared(tmp_path, ["option", "score", "load"], rows)
    assert row["measure"]["differing"] == ["load"], row["measure"]["conditions"]
    matched = compared(tmp_path, ["option", "score", "load"], rows, matched=1)["measure"]
    assert not matched["enough"] and [g["rows"] for g in matched["groups"]] == [1, 10]


@pytest.mark.parametrize(
    "said, quote, value, step, backs",
    [
        ("Sensor never records at 100 Hz.", "100 Hz", 100, 0.01, False),
        ("Sensor logs at 110 Hz.", "Sensor logs at 110 Hz.", 100, 0.011, False),
        ("Sensor logs at 100 Hz.", "100 Hz", 100, 0.01, True),
        ("Sensor logs at 100 Hz.", "Sensor logs at 100 Hz.", 100, 1, True),
    ],
)
def test_a_document_gets_the_verdict_only_for_what_its_sentence_states(
    tmp_path, said, quote, value, step, backs
):
    """Review 2.4 and 2.9: the sentence around the quote is read, denial and
    all, and it must state the very figure that was tested."""
    docs = notes(tmp_path / "docs", {"plugin-readme.md": f"Title: Sensor\n\n{said}\n"})
    sample = telemetry(tmp_path / "sample", step=step)
    plan_ = a_plan(quote)
    plan_["checks"][0]["expect"]["value"] = value
    record = look(tmp_path, "", sample=sample, docs=docs, plan=plan_)
    assert record["analysis"]["assumptions"][0]["source"]["checked"]
    texts = [f["text"] for f in record["analysis"]["findings"] if f["kind"] == "inferred"]
    texts += [c["text"] for c in record["analysis"]["changed"]]
    assert texts
    assert any("`plugin-readme.md` says" in text for text in texts) is backs, texts


def test_an_approach_whose_comparisons_disagree_prefers_nothing(tmp_path):
    """Review 2.5: A is lower in one table and B in the other."""
    sample = tmp_path / "sample"
    table(sample, "one.csv", ["mode", "cost"], [["A", 1]] * 5 + [["B", 2]] * 5)
    table(sample, "two.csv", ["mode", "cost"], [["A", 2]] * 5 + [["B", 1]] * 5)
    checks = [
        {
            "id": name,
            "probe": "table.compare",
            "args": {"file": f"{name}.csv", "outcome": "cost", "by": "mode", "matched": 0},
            "prediction": "Nothing else differs.",
            "expect": {"op": "balanced"},
        }
        for name in ("one", "two")
    ]
    record = look(tmp_path, "", sample=sample, plan=a_choice(checks))
    assert chosen(record) is None and record["analysis"]["result"] is None
    assert option(record, "raw")["status"] == "incomplete"
    assert "disagree" in option(record, "raw")["evidence"]


def test_a_measurement_is_strict_json(tmp_path):
    """Review 2.6: no Infinity in what is saved."""
    rows = [["A", 1, 0]] * 5 + [["B", 2, ""]] * 5
    row = compared(tmp_path, ["option", "score", "load"], rows)
    assert row["measure"]["differing"] == ["load"]
    json.dumps(row, allow_nan=False)


def test_a_quote_does_not_match_inside_a_decimal(tmp_path):
    """Review 2.7."""
    assert not research.locate({"s.md": b"Sensor logs at .5 Hz.\n"}, "s.md", "5 Hz")["checked"]
    assert not research.locate({"s.md": b"Sensor logs at 1.5 Hz.\n"}, "s.md", ".5 Hz")["checked"]
    assert not research.locate({"s.md": b"Sensor logs at 1.5 Hz.\n"}, "s.md", "at 1.")["checked"]
    assert research.locate({"s.md": b"Sensor logs at .5 Hz.\n"}, "s.md", ".5 Hz")["checked"]
    assert research.locate({"s.md": b"It is 5. Sensor logs.\n"}, "s.md", "It is 5.")["checked"]


@pytest.mark.parametrize(
    "text, rates",
    [
        ("Sensor logs at 50 - 100 Hz.", []),
        ("Sensor logs at <50 Hz.", []),
        ("Sensor logs at < 50 Hz.", []),
        ("Sensor logs at 50 Hz or 100 Hz.", []),
        ("Sensor logs at 50 Hz to 100 Hz.", []),
        ("Telemetry - 50FPS.", [50.0]),
        ("Shared memory (100 Hz telemetry, 5 Hz scoring)", [100.0, 5.0]),
        ("Updated at ~2 Hz.", [2.0]),
    ],
)
def test_a_range_a_bound_or_one_of_two_figures_is_not_a_rate(text, rates):
    """Review 2.8."""
    assert [f["per_second"] for f in research.figures(text)] == rates


def test_a_figure_said_many_times_does_not_crowd_out_another_document(tmp_path):
    """Review 2.10."""
    folder = notes(
        tmp_path / "docs",
        {"a.md": "Sensor logs at 10 Hz.\n\n" * 12, "b.md": "Sensor logs at 20 Hz.\n"},
    )
    found = research.search(["How often does the sensor log?"], folder)
    assert {(f["doc"], f["per_second"]) for f in found["figures"]} == {
        ("a.md", 10.0),
        ("b.md", 20.0),
    }
    assert len(found["conflicts"]) == 1
    # And many different figures in one document leave room for the other document.
    many = "".join(f"Sensor logs at {n} Hz.\n\n" for n in range(100, 130))
    folder = notes(tmp_path / "many", {"a.md": many, "b.md": "Sensor logs at 20 Hz.\n"})
    found = research.search(["How often does the sensor log?"], folder)
    assert "b.md" in {f["doc"] for f in found["figures"]}


@pytest.mark.parametrize(
    "text",
    [
        "Rename Save AND sync changes with the inventory server",
        "Rename Save & sync changes with the inventory server",
        "Rename Save plus sync changes with the inventory server",
        "Rename Save as well as sync changes with the inventory server",
        "Rename Save, Then sync changes with the inventory server",
    ],
)
def test_a_second_thing_asked_is_seen_however_it_is_joined(text):
    """Review 2.11."""
    assert triage.triage(text).needed
