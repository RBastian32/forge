"""Release regressions for public research and generated experiments."""

from __future__ import annotations

import copy

import pytest
from test_investigate_lab import RACE, release_spec, session
from test_investigate_research import GOAL, Web

from forge import discovery
from forge.discovery import experiment, public, recipe, triage, vet
from scripts import discovery_lab_demo as demo


@pytest.mark.parametrize(
    "private",
    [
        "notes/Canary",
        r"notes\Canary",
        "accessToken=Canary",
        "privateKey:Canary",
        "clientSecret=Canary",
    ],
)
def test_private_data_never_leaves_or_echoes(tmp_path, private):
    web = Web()
    for mode in ("preview", "public"):
        result = discovery.investigate(
            GOAL, web=mode, topic=f"project {private}", transport=web, out=tmp_path
        )
        assert not web.calls
        assert result.kind == "refused" and "Canary" not in result.message


def test_short_requests_require_a_separate_topic(tmp_path):
    web = Web()
    for mode in ("preview", "public"):
        result = discovery.investigate(
            "Project Canary",
            web=mode,
            approve=public.code(["Project Canary"]),
            transport=web,
            out=tmp_path,
        )
        assert not web.calls
        assert result.kind == "refused" and "--topic" in result.message
    assert public.queries("Project Canary", request=False) == ["Project Canary"]


def test_even_one_long_line_is_a_truncated_source():
    doc, cut = public._document(
        dict(text="x" * 3000, title="an article", url="https://example.org", modified=""),
        "2026-01-01",
    )
    assert b"x" * 2001 not in doc and cut


def test_repository_push_is_not_an_article_modification_date():
    pages = public.gather(["example"], transport=Web())
    body = next(v for k, v in pages["files"].items() if "github" in k)
    assert b"Modified: 2026-10-02" not in body and b"2026-10-02" in body


@pytest.mark.parametrize(
    "name,key,correct,inverted",
    [
        ("release-matters", "effect", -0.9, 0.9),
        ("espresso-ramp", "effect", 0.9, -0.9),
        ("setup-five-stints-each", "direction", "B", "A"),
        ("hives-feed", "direction", "fondant", "syrup"),
    ],
)
def test_demo_rejects_reversed_effects(name, key, correct, inverted):
    advice = {"alternative": "B" if name.startswith("setup") else ""}
    trial = {"verdict": {"state": "supported"}, "measure": {key: correct}}
    assert demo.matches(name, trial, advice)
    trial["measure"][key] = inverted
    assert not demo.matches(name, trial, advice)


def test_dir_fd_unavailable_is_a_controlled_refusal(tmp_path, monkeypatch):
    monkeypatch.setattr(experiment, "SAFE_DIRECTORY_READS", False, raising=False)
    with pytest.raises(experiment.SampleError, match="platform"):
        experiment.snapshot(session(tmp_path / "s"))


def test_drafting_exhaustion_cannot_return_advice(tmp_path, monkeypatch):
    monkeypatch.setattr(recipe, "DRAFT_SECONDS", 0.0, raising=False)
    outcome = discovery.investigate(RACE, sample=session(tmp_path / "s"), out=tmp_path / "r")
    assert outcome.kind == "refused" and "draft" in outcome.message.lower()


@pytest.mark.parametrize("change", ["duplicate", "unrelated", "wrong_question"])
def test_validator_checks_actual_operands(tmp_path, change):
    sample = session(tmp_path / "s")
    files = experiment.snapshot(sample)
    spec = release_spec(sample)
    asks = triage.triage(RACE).asks
    assert not vet.check(spec, asks, files)
    x, y, _ = spec["steps"]
    if change == "duplicate":
        files["copy.csv"] = files[y["file"]]
        spec["steps"][0] = {**copy.copy(y), "file": "copy.csv", "as": x["as"]}
    elif change == "unrelated":
        asks.append("Investigate speed release separately.")
        spec["ask"] = asks[-1]
    else:
        spec["question"] = "Does an unrelated outcome improve with more torque?"
    assert vet.check(spec, asks, files)


def test_report_shows_isolation_limits(tmp_path):
    from test_investigate_lab import look, report

    record = look(tmp_path, RACE, sample=session(tmp_path / "s"))
    proof = record["experiments"][0]["isolation"]
    if not proof:
        pytest.skip("cell unavailable")
    for detail in proof["not_guaranteed"]:
        assert detail in report(tmp_path, record)


@pytest.mark.parametrize(
    "field",
    [
        "apiToken",
        "dbPassword",
        "githubToken",
        "secretKey",
        "awsSecretAccessKey",
        "myAccessToken",
        "ftp_password",
        "x-api-key",
    ],
)
def test_assigned_credential_labels_are_never_search_terms(tmp_path, field):
    web = Web()
    result = discovery.investigate(
        GOAL, web="public", topic=f"{field}=Canary", transport=web, out=tmp_path
    )
    assert not web.calls and result.kind == "refused" and "Canary" not in result.message


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("supported", [True, False])
def test_every_alternative_depends_on_its_own_results(tmp_path, reverse, supported):
    from test_discovery_binding import A, B, analysis, said, sample, trial, way

    from forge.discovery import lab

    folder = sample(tmp_path, b_effect=-3.0 if supported else 0.0)
    name = "fondant" if supported else "syrup"
    held = analysis([way("a", said(A, "rich")), way("b", said(B, name))], said(A, "rich"))
    trials = [trial(folder, A, "rich"), trial(folder, B, name)]
    lab.revise(held, trials[::-1] if reverse else trials)
    assert [w["status"] for w in held["alternatives"]] == [
        "withdrawn",
        "consistent" if supported else "withdrawn",
    ]
    assert held["recommendation"]["alternative"] is None
    text = held["recommendation"]["text"]
    assert "nothing has counted" not in text
    assert ("Approach b" in text) == supported


@pytest.mark.parametrize("headers", [["batch", "latency", "codec"], ["batch", "codec", "latency"]])
def test_explicit_numeric_target_never_becomes_option(tmp_path, headers):
    from forge.discovery import draft, tables

    goal = "Which codec gives a lower latency across batches? Compare A and B."
    rows = [
        dict(batch=str(i), latency="10" if g == "A" else "20", codec=g)
        for i, g in enumerate("ABBABAABAB")
        for _ in range(4)
    ]
    (tmp_path / "data.csv").write_text(
        "\n".join([",".join(headers), *(",".join(r[h] for h in headers) for r in rows)])
    )
    plan, _ = draft.from_goal(
        goal, triage.triage(goal).asks, None, tables.survey(tmp_path, {})["measure"]
    )
    chosen = next(c for c in plan["checks"] if c["id"] == "recorded")
    assert chosen["args"]["by"] == "codec" and chosen["args"]["outcome"] == "latency"


def test_comparison_must_answer_its_sentence():
    asks = ["Which codec gives lower latency?", "Compare route distance."]
    files = {"data.csv": b"batch,route,distance\n1,R,2\n2,T,7\n"}
    spec = recipe._per_block(
        asks, dict(file="data.csv", by="route", outcome="distance", block="batch"), [], "per-block"
    )
    assert not vet.check(spec, asks, files)
    spec["ask"] = asks[0]
    assert vet.check(spec, asks, files)


def test_curve_outcome_is_not_borrowed_from_another_question():
    asks = ["Does peak voltage predict heating?", "Inspect noise separately."]
    files = {
        "series.csv": b"unit,time_s,voltage\n1,1,0\n1,2,1\n1,3,2\n1,4,0\n"
        b"2,5,0\n2,6,1\n2,7,5\n2,8,0\n",
        "values.csv": b"unit,noise,heating\n1,25,5\n2,10,13\n",
    }
    spec = recipe.draft(asks, files, [])[0]
    assert spec["steps"][1]["column"] == "heating"
    assert not vet.check(spec, asks, files)
    spec["steps"][1]["column"] = "noise"
    spec["question"] = spec["question"].replace("heating", "noise")
    assert vet.check(spec, asks, files)


def test_all_blocks_cannot_support_a_matched_subset(tmp_path):
    folder = tmp_path / "sample"
    folder.mkdir()
    rows = ["batch,codec,latency,region"]
    for i in range(16):
        for j in range(4):
            rows.append(
                f"{i},{'AB'[i % 2]},{10 + 10 * (i % 2) + j / 10},"
                f"{'common' if 4 <= i < 10 else 'xy'[i % 2]}"
            )
    (folder / "data.csv").write_text("\n".join(rows))
    goal = "Which codec gives lower latency across batches?"
    raw = discovery.investigate(goal, sample=folder, out=tmp_path / "raw", experiments=False).record
    assert raw["analysis"]["recommendation"]["alternative"] == "matched-rows"
    assert raw["analysis"]["result"]["kept"] == 24
    final = discovery.investigate(goal, sample=folder, out=tmp_path / "out").record
    assert final["experiments"]
    assert final["handoff"]["approach"] is None
    assert "subset" in final["analysis"]["recommendation"]["text"]


def test_cannot_omit_a_blocked_comparison_to_fit_the_draft_limit(tmp_path):
    from test_discovery_binding import drafts, said, yards

    prior = []
    for i in range(recipe.MAX_DRAFTS + 1):
        name = f"table{i}.csv"
        folder = yards(tmp_path / "s", name, "feed", ("plain", "rich"), -3, i)
        prior.append(said((name, "feed", "weight"), "rich"))
    with pytest.raises(recipe.DraftLimit, match="too many repeated"):
        drafts(folder, prior)


@pytest.mark.parametrize(
    "topic",
    [
        '{"dbPassword": "Canary"}',
        "'githubToken': 'Canary'",
        "“awsSecretAccessKey”: Canary",
        '"apiToken" = Canary',
    ],
)
def test_quoted_assignments_are_not_public(tmp_path, topic):
    web = Web()
    result = discovery.investigate(GOAL, web="public", topic=topic, transport=web, out=tmp_path)
    assert not web.calls and result.kind == "refused" and "Canary" not in result.message


def test_matching_only_the_option_does_not_excuse_a_wrong_metric():
    asks = ["Which codec gives lower latency?", "Does route predict distance?"]
    files = {"data.csv": b"batch,codec,latency,distance\n1,R,4,2\n2,T,5,7\n"}
    spec = recipe._per_block(
        asks, dict(file="data.csv", by="codec", outcome="distance", block="batch"), [], "per-block"
    )
    assert spec["ask"] == asks[0]
    assert vet.check(spec, asks, files)


@pytest.mark.parametrize("missing", ["", "not_measured"])
def test_unmeasured_row_cannot_hide_repeated_samples(tmp_path, missing):
    rows = ["batch,codec,latency"]
    for i, c in enumerate("ABABAB"):
        rows.extend([f"{i},{c},{10 if c == 'A' else 20}"] * 10)
    rows.append(f"0,B,{missing}")
    folder = tmp_path / "sample"
    folder.mkdir()
    (folder / "data.csv").write_text("\n".join(rows))
    goal = "Which codec gives lower latency across batches?"
    result = discovery.investigate(goal, sample=folder, out=tmp_path / "out")
    assert result.kind == "report"
    assert result.record["handoff"]["approach"] is None
    assert result.record["experiments"]


def test_probe_flag_only_admits_probe_programs(monkeypatch):
    from forge.discovery import cell

    monkeypatch.setattr(cell, "_available", lambda: "")
    monkeypatch.setattr(cell, "_runtime", lambda: ("unused", "unused"))
    monkeypatch.setattr(
        cell.tempfile,
        "mkdtemp",
        lambda **kw: pytest.fail("unverified caller reached execution setup"),
    )
    with pytest.raises(cell.Unenforced, match="probe"):
        cell.execute("print(1)", {}, "", 1, _as=cell._PROBE)
