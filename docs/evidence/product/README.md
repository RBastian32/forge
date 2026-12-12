# Five app builds in Forge

Five one-pass builds completed in **136.39 seconds** of generation time. Claude reported **$0.280942** of model usage. These are reported costs and do not establish a subscription charge. All ten interaction and layout checks passed against the original generated files after a correction to the bakery test. There were no manual edits to the generated apps.

| App | Seconds | Reported USD | What worked | Captures |
| --- | ---: | ---: | --- | --- |
| Spending dashboard | 41.12 | 0.074930 | Log 37 and 12, check the remaining 951, see the chart, reload | [Desktop](finance-desktop.png) · [Phone](finance-mobile.png) |
| Workout tracker | 21.71 | 0.051224 | Log two workouts and recover 49 minutes after reload | [Desktop](fitness-desktop.png) · [Phone](fitness-mobile.png) |
| Study planner | 16.86 | 0.042108 | Add an assignment, mark it complete, reload and find it again | [Desktop](study-desktop.png) · [Phone](study-mobile.png) |
| Bakery | 31.42 | 0.061178 | Find hours and menu, submit a local quote request, see confirmation | [Desktop](business-desktop.png) · [Phone](business-mobile.png) |
| Stock manager | 25.28 | 0.051502 | Receive 37, dispatch 12, preserve 25 after trying to dispatch 26 | [Desktop](inventory-desktop.png) · [Phone](inventory-mobile.png) |

## What changed after looking at the apps

The [first test](initial.json) filled just an email for the bakery quote. The generated site also requested a name and date. The test now supplies required text fields and a future date. A regression fixture checks that the confirmation really appears. We replayed the same files without a second model call.

The finance chart stayed inside the mobile viewport but its numbers were difficult to read. Forge now measures SVG text after scaling. The [replay](results.json) flags seven labels under 11 CSS pixels on the phone and zero on desktop. Health keeps visual advice separate from functional results. The generated example is unchanged so the warning remains reproducible.

Three prototypes used paper colors, dark outlines and offset shadows. They differ in purpose but look related. Explicit themes and optional reference colors give the user more control. This run establishes a baseline. It does not measure a before-and-after design improvement.

## Scope and replay

Forge used its Claude adapter with `claude-sonnet-5-5`, one tool-free turn per prompt and a $1 cap per case. Each plain-language brief included a test contract for selectors, browser storage and single-file output. The quotes are simulated. Chromium rendered the first view at 1440 × 900 and 390 × 844 with network requests blocked. Captures show the initial state. Layout means visible content and no horizontal overflow. The checks cover the listed interactions, not every feature or accessibility criterion.

This measures prototype generation. It excludes planning, independent review, merge and deployment. A useful follow-up is to compare the same briefs through the full team workflow, with a second user rating clarity and visual quality.

From the repository root, replay the [saved sources](sources.zip) in a temporary directory with Chrome installed.

```sh
run_dir=$(mktemp -d)
unzip -q docs/evidence/product/sources.zip -d "$run_dir"
uv run --extra visual python -m forge.product_benchmark "$run_dir"
```

A new paid run requires a signed-in Claude CLI and an output directory that does not yet exist. Run `uv run --extra visual python -m forge.product_benchmark /tmp/forge-new-run --live` only when you intend to start five model sessions.
