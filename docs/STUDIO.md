# Forge Studio and desktop

[Download the Mac app](https://github.com/RBastian32/forge/releases/latest/download/Forge-macOS-arm64.zip) or [install the CLI](../README.md#install-the-forge-command). Open Forge and choose **Connect tools** on the project gallery. Forge looks up installed commands without running provider CLIs. The selected project determines which providers are required. Choose **Install** or **Sign in** to review the command before opening Terminal. Finish there and refresh the list. Setup offers Claude, Codex and GitHub sign-in. It never opens a Gemini login. Inside a project, use **Setup → Connect tools**. Installing from the Mac panel requires Homebrew.

## Create, inspect and refine

1. Describe a website or web app. Expand **Design settings**. Forge suggests a theme from the idea and template. Choose Garden, Editorial, Signal or Midnight. Set a color or sample an accent from a PNG or JPEG up to 8 MB. Only the color enters the project. The reference image stays in the browser.
2. Review the plan and choose a folder. New web starters get a shared stylesheet and an initial design note in `docs/brief.md`. Importing an existing checkout leaves its design intact.
3. Use [Studio](evidence/product/studio.png) for planning, preview, history, checks and publishing. **Developer** adds source browsing, activity, project Terminal and configured model routes in Connect tools. Switching keeps the current draft mounted. The browser remembers the mode for that server address.
4. In Preview select an element and choose **Page theme**. The change affects the shared stylesheet across the site. It targets the starter's `style.css` or `src/style.css`. Preview the draft, review its diff and checks, then approve or discard. Undo is available after approval.
5. Run **Health** after saving. The visual check needs the visual extra and Chrome or Chromium. It looks at rendered content, screenshots, overflow, labels, headings, contrast on solid colors, small controls and tiny chart labels. Treat the results as prompts for inspection. For example, a gradient or canvas may hide a contrast problem. **Draft a design plan** adds the suggestions to chat for approval before sending.

## Project memory

[Memory](evidence/product/memory.png) keeps preferences, decisions, working features and technical debt. The project map shows tracked files and folders, dependencies, the original brief, recent commits and [lessons from reviews](PROJECT_MEMORY.md). A clean, current version can also show its last passing project check and matching merge review.

Forge writes notes to `.forge/state/memory.json`, ignored in Forge starters. Keep secrets out of these notes. They are included in future planning chat, task briefs and Claude visual edit requests. The map is for inspection. Saving does not send a request to a model. Clear a field and save to remove it from future prompts. Already sent conversations keep their history. The editor asks you to reopen Memory if another save has changed the notes.

## Build the Mac app

With Xcode Command Line Tools and a managed uv Python 3.13, run these from the repository root.

```sh
uv run --managed-python --python 3.13 --extra visual python scripts/build_desktop.py
uv run --extra visual python scripts/check_desktop.py
open dist/Forge.app
```

The native window hosts Forge on a private loopback port. The package includes the Python runtime, Forge, Playwright and Pillow. Install Chrome separately for browser checks. The app is built for the Mac's architecture and signed ad hoc for local testing. Public distribution still requires release signing and notarization. The checker loads a sandboxed preview in WebKit and verifies the server, command line, visual runtime and app signature after startup.

The first build creates a signing key pair under `~/.forge/desktop-signing`. Keep the private key out of the repo and release package. The app includes only the public key. To stage a signed **Python and UI** update for your own matching build, run the following after changing the source.

```sh
uv run --extra visual python scripts/build_desktop.py --update "$HOME/Library/Application Support/Forge/updates"
```

At next launch the app checks the signature, compatible runtime and increasing sequence number. It installs into a versioned runtime outside the sealed app so workers run the same code. Invalid packages are skipped. The default build checks locally. A distributor can set `--feed https://your-host.example/forge.update` at build time to check a hosted signed package on launch. This repository has no live feed. Rebuild the app for changes to Swift, dependencies or the updater itself.

## Windows preview

Use Windows Terminal with Ubuntu on WSL2, Git and uv installed inside Ubuntu. From PowerShell in this checkout run `./scripts/Forge-Windows.ps1`. The launcher sets up a dedicated Linux environment, runs Forge in WSL and opens the local address in the Windows browser. Install providers inside the same distribution and keep the console open. Use trusted repositories. macOS draft checks use sandbox-exec, which is unavailable in WSL. The Windows path has been tested at the Bash environment boundary only. Windows desktop integration still needs a device test.
