# Investigating a goal in a subject Forge does not know

`forge investigate` used to decide by a list of words whether a request needed a look, and its checks only understood course-portal listings. This page describes what replaced that, what it can and cannot do, and how to try it.

## What happens

```
forge investigate "<the goal, in your words>" --docs <dir> --sample <dir>
```

1. **Triage reads the whole request.** A request is routine only when every part of it is a bounded edit to something that exists (a new name, a corrected spelling, another colour). Anything else is a goal. No single word decides: put "import" into a wording change and it stays routine, take any word out of a goal and it stays a goal.
2. **Forge searches the documents you saved.** Every file in `--docs` is read. For each sentence of the goal it quotes the passages that share its words, with the file, the line, and the address and date the copy carries. A passage that shares one word is listed as a mention, not as support. Where a document states how often something happens, the figure is read out. Two documents that state different figures for the same thing are reported as disagreeing.
3. **Forge takes a first look at the sample** and lists its tables and columns.
4. **Forge drafts the checks.** The words of the goal choose the columns. A rate from a document is held against the rows of a table that counts time. Where the goal names a column with a few options and a column of numbers to judge them by, three ways of finding out are compared, cheapest first: the rows as recorded, only the rows where everything else that was recorded matches, and a trial by you.
5. **The report** keeps five kinds of statement apart: what a source says, what was observed, what is inferred, what was blocked or failed, and what is unverified. It lists every document searched, used or not, and says that the web was not searched.

With neither `--docs` nor `--sample`, a goal gets the list of what it asks for and what to bring. Nothing is searched or run.

## What the comparison will and will not say

- A difference between options is an **association** in the rows that were recorded. The report never says an option causes it.
- If another column differs along with the option (one option only ever recorded with less of something), the raw comparison is **ruled out** and only matching rows are compared. Without matching rows there is **no recommendation**, and the next check is a trial with that column held the same.
- A column also differs when the options hardly overlap in it (most rows of one option lie outside what every option has), and when it was left empty for one option far more often than for another. An empty cell is never a match.
- Fewer than 5 rows for an option is **no evidence**.
- "Clearly lower" means really lower, a tie not counted, in at least 9 of 10 pairings of a row of one option with a row of the other. Options with the same median are reported as level. With the minimum of 5 rows each, pure noise passes that bar roughly once in thirty times, so one sample is never called proof.
- A time column whose name carries no unit (`time`, not `time_s`) cannot confirm a rate from a document. Neither can rows that are not evenly spaced.
- A figure in a document is read as a rate only when it is stated plainly. "Never at 50 Hz", "up to 400 Hz", "50-100 Hz" and "50 Hz or 100 Hz" are quoted like any other text and not checked.
- A quote counts as what the source says only when it is found word for word in your copy, as whole words and whole numbers. Otherwise the report says "cited, not checked". A document is given the result of a check only when the sentence around the quote states the very figure that was tested. Otherwise the result is reported for the plan's own prediction.
- An approach holds only when every check through it gave a result, and two comparisons through one approach that disagree give no recommendation.

## For the planning helper

`--json` adds `handoff`: the approach to build on, the approaches that were ruled out and why, the parts of the goal that have support and the parts that have none, acceptance lines, what a plan must not claim, and the next check. `forge investigate show --json` returns it again. The helper's instructions say how to plan from it.

## A written plan can cite sources too

A plan file may list `sources` and give a belief `cites` and `quote`. The table probes are `table.survey`, `table.rate` (`file`, `column`) and `table.compare` (`file`, `outcome`, `by`, `matched`). They are judged with `balanced` and `about`. A plan that compares nothing says why in `no_alternative_reason`.

## Try it

```
.venv/bin/python scripts/discovery_goal_demo.py --show race-less-fuel
```

Four cases run from the request alone: three racing samples (the same code recommends opposite options on two of them, and on the third finds that the quicker option was only ever driven on less fuel) and a bakery question as a control. The racing documents and tables are fictional. Two documents give conflicting rates. No model is used. The answers are in `tests/fixtures/discovery/goal-answers.json`, which the package never reads.

## Public research, when you ask for it

Nothing leaves the machine unless you say so. Two steps make it deliberate:

```
forge investigate "<the goal>" --research preview
forge investigate "<the goal>" --research public --topic "Le Mans Ultimate telemetry shared memory"
```

Preview stays offline. Read the displayed queries before approving them with `--research public --approve <code>`. If a query would reproduce the whole request, Forge requires you to specify the public words with `--topic`. A public topic goes directly to search. Forge rejects common paths, file names, credential labels, addresses and long numbers. These checks cannot recognize every personal name, project name or secret. Only use words you would enter into a public search engine. Files from `--sample` and `--docs` supply no search terms.

The queries go to two public services that need no account: Wikipedia's search and GitHub's repository search (it reads each repository's README). Requests to any other address are refused in code, no redirect is followed, and no credential or cookie is sent. The limits are 4 queries, 6 pages and 20 seconds unless you change them (`--max-queries`, `--max-sources`, `--research-seconds`), and there is a ceiling on each. No model is used, so the cost is $0.00.

What comes back is treated as untrusted text. It is quoted, never followed. In the report every page is called **a lead**: an encyclopedia article anyone can edit, or a repository describing itself. Each quote carries its address and retrieval date. Wikipedia supplies an article revision date. GitHub supplies the repository’s last push date, which may be unrelated to the README. Forge flags pages shortened by either the page or line limit. A sentence in which the author reports their own measurement ("we measured 50 updates per second") is marked as *their* measurement, which is still not something forge observed. Two figures are called a disagreement only when they look like the same quantity. A rate at which something is shown against a rate at which it is recorded, different versions or different units are reported as "different figures, maybe not the same quantity". A page that never mentions the subject you searched for is kept and marked.

The pages are saved under `captures/` beside the report. `--replay <that folder>` builds the report again with the network untouched, and says at the top that it is a recording and when it was made. A page that no longer matches its recording is refused. A recording is still only a folder of files: forge cannot tell whether someone edited it, and says so. `--docs` and public pages are searched together, so your own primary documents take part.

The planning helper cannot start a public search. It can show you the preview and read a recording. In what it is handed, a sentence of your request that only fetched pages speak to is listed under `leads_only`, not under `supported`.

## Generated experiments

Three table checks existed before: what is in a table, how far apart its rows are, and how options compare row by row. Some questions need more. Forge now writes a small experiment for two kinds of them, from the request and the tables alone:

- **How the shape of a curve goes with an outcome.** If one table holds a signal over time for each lap (or shot, or batch) and another holds a number for each, forge measures the shape per unit (how long the signal takes to rise, to fall, how long it is held, its peak) and relates it to the outcome.
- **Which option is better, counted properly.** If every row of a session shares one option, the rows are repeated samples of that session. Fifteen laps in three stints are three observations, not fifteen. Forge compares whole sessions.

The experiment is not a program. It is a short list of steps in a closed language with five kinds of step, shown in full in the report. Before it runs:

1. **A separate validator reads it.** It shares no code with the generator or the interpreter. It refuses unknown fields, files outside the sample, an experiment that does not answer a sentence of your request, a missing prediction, a rule that is too lax, a missing control, and a comparison of repeated rows.
2. **Forge checks isolation before every run.** Harmless probes must work outside the sandbox and be denied inside it. They cover network access, files outside the working directory, process creation and memory. A successful check applies once, to the same rules, for up to 30 seconds. If a check fails or memory use cannot be measured, the experiment stays unexecuted. The report lists what the probes could establish and what remains accessible.
3. **The rule is fixed first.** How many units are needed, how strong the effect must be and how rare by chance, with a fixed seed so the same files give the same numbers.

Three controls run with every experiment. An effect planted on purpose must be found, otherwise the sample could not have shown anything. The units are shuffled 1000 times to see how often chance does as well. And the factor must not move with the order of recording (no option recorded wholly before or after the others), otherwise it cannot be told from whatever else changed meanwhile.

The result is one of: **supported** or **contradicted** (and called an association, not a cause), **no effect shown** (which is not proof of none), **inconclusive** (too few, too weak, or the sample could not have shown it), **withheld** (a control failed) or **not run**. When the table checks had recommended an option and the per-session experiment does not bear it out, the recommendation is withdrawn and the report says what it had been.

```
.venv/bin/python scripts/discovery_lab_demo.py
.venv/bin/python scripts/discovery_lab_demo.py --show setup-three-stints-each
```

Ten fictional samples: a real effect, a negative control with no effect, two inconclusive ones, three misleading ones (a drying track, lucky stints, one setup driven first), and two unrelated subjects (espresso shots and beehives) answered by the same code.

## Going on after the first pass (`--iterate`)

One pass asks its questions once. When a table check finds that something else differs between the options (setup A was mostly driven on more fuel), the per-session experiment the first pass drafts still counts every row, and the matching rows are only compared row by row. The report then says that the experiment on all rows cannot verify the matched subset, and recommends nothing.

With `--iterate`, forge goes on from what it observed:

```
forge investigate "<the goal>" --sample <dir> --iterate
forge investigate "<the goal>" --sample <dir> --iterate --max-rounds 2 --iterate-seconds 30
```

1. **It reads the evidence again.** For each comparison of options: what the rows showed, which recorded columns differ between the options, where the options overlap in them, and what the experiments so far concluded.
2. **It designs at most one follow-up check per round** for a comparison that is still open: the same comparison, each session counted once, on only the rows where every differing column lies where all options have rows (a shared range of numbers, or the values every option has). The rows are chosen from the conditions and never from the outcome. The prediction and the rule are fixed before it runs, and the rule is the one the first pass uses.
3. **The validator works the restriction out again by itself** and refuses anything else: a narrower or wider range, a restriction on the outcome, on the options or on the unit, a differing column left out, and rows that still differ inside the shared range. The check then runs in the same verified cell.
4. **It records what changed** and goes round again, until one of five things: the evidence is sufficient, data are missing, no new experiment would mean anything, a safety check failed, or the budget ran out.

The follow-up is written in `forge-experiment/2`: the first language plus two steps that keep rows (`within` a range, `among` values) and are allowed only before a comparison of options. The interpreter reports how many rows it kept, and the report binds each verdict to its question, options, rows and units.

A check is never run twice. A proposal that would compare the same rows by the same units as something already done is suppressed and listed. A check that could not reach four units for each option is not run at all, because it could only come back inconclusive. The report then says what to record, with numbers (for example two more stints of each setup between 40 and 45 l of fuel).

The limits are shared and small: at most 6 rounds (3 unless you say otherwise), 300 seconds for all rounds together (60 unless you say otherwise), and the follow-up checks draw on what the first pass left of `--max-checks`. When a limit stops the loop, the check that was still to run is named.

The report gains a section, **How the investigation went**: the first pass in a few sentences, then each round with what prompted it, what it would resolve, what was considered and not done, which outcomes would change the decision, the rows and units, what was found, what was unexpected, and the decision before and after. Then why it stopped, what a person needs to supply, what is still uncertain and the smallest next check. The JSON handoff carries the same under `iteration`, and `do_not_claim` gains the claims the rounds ruled out (that the option is better outside the rows compared, and that a result on all rows is a result about the option). An experiment on rows where another column differs says so where it is shown.

Without `--iterate` nothing is different: the same checks, the same experiments, the same record.

```
.venv/bin/python scripts/discovery_iterate_demo.py
.venv/bin/python scripts/discovery_iterate_demo.py --show race-fuel-confounded
```

Twelve fictional cases are investigated both ways by the same code. Ten are racing: a second check that narrows the decision to the stints at the same fuel, one where only fuel differs and the follow-up shows nothing, one where stopping at once is right, three where data are missing (no shared fuel level, too few stints in the shared range, and stints that share a range but sit at opposite ends of it), three traps found in review (lap times that only rise through the session, fuel that burns off within a stint, and one session per setup), and one stopped by the budget. Two are not racing: a cache benchmark in milliseconds, and garden beds where the differing condition is a word (the soil). The script made the tables, so it knows which option really is lower and grades both reports against that. On the machine this was written on, one pass was right in 6 of 12, recommended nothing in 4 where the table could show an option, and in 2 reported an experiment as supporting an option that was not better. Iteration was right in 11 and stopped by its budget in the twelfth, for 4 more experiments (15 against 11) and about a quarter more time (7.4 s against 5.8 s for all twelve).

## What is not done

- **Iteration knows one kind of follow-up.** It restricts a comparison of options to the rows where the differing columns overlap, and counts units. It designs nothing for a curve experiment, for a rate a document states, or for a comparison the first pass could not make. It does not combine conditions in any other way (no weighting, no model, no pairing of single rows).
- **Alike in range is not equal.** Inside the shared range the options can still sit at different levels. Forge refuses to run when the differing column still differs there by its own rule (one option higher in more than seven of ten pairings), and a smaller lean passes. The report says so under what is still uncertain.
- **A column that groups the rows is read by its shape.** When every value of a column has one option, a column of numbers is taken for a unit unless the options lie apart in it; then it is a condition that no two options share (fuel fixed for each stint, with no level driven by both setups), and the report asks for rows at the same level. A column of names has no order to go by, so it is always taken for a unit, and a preference has to be earned by counting at least four of its values for each option. Four or more named levels of a real condition for each option, none of them shared, would therefore be counted as units. The first pass's own experiment keeps its older reading (the coarsest such column is the unit).
- **A follow-up keeps whole units or none.** When the differing condition changes within a unit (fuel that burns off during a stint), the rows at a shared level are the end of some units and the start of others. Whatever else changes in the course of a unit would then go with the option, so the check is not run, and the validator refuses it. The report asks for whole units at the shared level, or for a column that says how far into a unit each row is. On real stints with fuel logged lap by lap this means iteration usually stops here and says so; it does not compare parts of stints.
- **The order of recording is not matched on.** A column that only rises or falls down the file (a lap number, a timestamp) cannot be held equal. Where the table check says it differs on all rows, iteration stops and asks for a mixed order. Among the rows a follow-up would keep, it is not run when one option was recorded later than another in more than seven of ten pairings of rows, by that column or by the unit's own number. A smaller lean is left to the experiment's order control.
- **Some checks cannot be written down or counted:** more than 40 different shared values for a column, a shared value or a column name with a character that could be read as markup, more than three differing columns at once, or more than 500 units among the rows kept. The follow-up is then not designed, and the report says why. Rows that are each their own unit are compared from five for each option, as in the table check; grouped units from four.
- **The shared seconds are looked at between stages,** before a round, after its validation and after the cell was verified. A stage that has begun is finished, so a round can end a little late. A round cut off before its run is recorded as stopped by the budget; one whose run had already finished keeps its result.
- **The follow-up counts the same rows the matched table check looked at.** It corrects how they are counted (sessions, with controls) and is not a second, independent sample. Only new recordings or a trial are.
- **One follow-up per round, the first open comparison first.** With several comparisons in a plan and a small `--max-rounds`, later ones are named as not run.

- **Public research reaches two services.** Wikipedia and GitHub READMEs are leads, not primary documentation. A vendor's own manual, a forum thread or a PDF is found only if you save it into `--docs`. It is not a comprehensive search and the report says so. The planning helper still cannot search: only you can start it.
- **Queries are built from words, not from understanding.** The subject is taken to be the longest run of capitalised words. Search results are taken in the services' own order. In the first real search one of six pages was about a novel series that shares the word "memory"; it was kept and marked as never mentioning the subject.
- **Claim against measurement goes by wording.** "We measured" and similar phrases mark a reported measurement. An author who measured and did not say so is read as claiming.
- **Two kinds of experiment are generated,** from a small vocabulary of cues ("release", "ramp", "hold", "peak" and similar for curve shapes). A question outside them gets no experiment and stays among the unknowns. The language cannot express a model, a simulation or anything with more than one factor. "Compare setup changes virtually" is answered only as a comparison of recorded stints: nothing is simulated.
- **Experiments run only on macOS.** Forge relies on Apple’s deprecated `sandbox-exec`. The interpreter can read parts of the Python runtime and system libraries. A watcher checks memory every 10 ms, so very short spikes can escape detection. The probes run in their own temporary directory. They do not prove that every possible access is blocked. On platforms without descriptor-based directory reads Forge refuses the sample. Linux and Windows have only been simulated.
- **An experiment shows association in one sample.** A factor nobody recorded can go with both. The order control catches drift over the recording; it cannot catch a confounder that is not in the tables.
- **A column that only repeats the option under another name** (a setup's number beside its name) looks like a coarser unit with one observation per option, so the comparison ends inconclusive. That errs on the careful side.
- **Each approach is checked against its own comparisons.** An experiment on all rows cannot confirm a filtered subset. Forge withholds the dependent recommendation until the subset can be tested, which one pass cannot do and `--iterate` can. A remaining approach has to earn its own recommendation. Drafting checks a two-second budget between operations and stops with a refusal if more than three repeated comparisons need experiments. A single operation can run past the deadline.
- **The order of recording** is taken from a signal's own clock when the units follow one another on it, and otherwise from the order of rows in the first table. A table that was sorted after the fact hides drift.
- **The validator and the generator are both rules written by the same hand.** They share no code, and a mistake in how both understand a request would pass. They are independent implementations, not independent minds.
- **Matching is by shared words.** Forge found the two pages that disagree about the refresh rate, and it missed that a note saying "a receipt does not record the hour of a sale" answers a question about selling out before noon. A person or a model reading the same folder would catch that.
- **Only rates are read out of documents and checked.** Other claims are quoted and left unchecked.
- **`--ask` still sends file names only.** Sending the passages and the column names to a model would send your local material out, so that stays a decision for you.
- **Triage goes by the form of the request.** It errs towards a look: "Add a dark mode toggle" counts as a goal, and so does a list of edits whose items do not end on the same word. A request can still be worded to pass as an edit. Triage only advises, and `forge investigate` can always be run.
- **Columns are chosen by the words of the goal.** When the goal does not name the column to judge by, nothing is compared and the report says which columns there are.

See the [stability evaluation](DISCOVERY_STABILITY.md) for the regression cases, replay checks and remaining limits.
