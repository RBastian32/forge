"""``.forge/precedents.md``: the human's past rulings as short rules.

The judge reads the whole file before ruling. Each decision the human makes on
an escalated bead adds one line. The file is plain Markdown, so it can be
edited by hand; forge only ever appends.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path

from forge.config import Config

HEADER = """# Precedents

Rulings by {human} on review findings. The judge follows these when it rules on
a finding. One rule per line, newest last. Edit freely: remove a rule that no
longer holds, or reword one to make it more general.

"""

MAX_RULE = 400


def seed_text() -> str:
    """The general rules shipped with forge, drawn from the sandbox evidence."""
    return resources.files("forge.data").joinpath("precedents.seed.md").read_text()


def ensure(cfg: Config, *, seed: bool = True) -> Path:
    """Create the file if it is missing, with the shipped rules when ``seed``."""
    path = cfg.precedents_path
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        body = seed_text() if seed else ""
        path.write_text(HEADER.format(human=cfg.project.human) + body)
    return path


def load(cfg: Config) -> str:
    """The rules as text, without the header. Empty when there are none."""
    try:
        text = cfg.precedents_path.read_text()
    except FileNotFoundError:
        return ""
    lines = [line.rstrip() for line in text.splitlines() if line.lstrip().startswith(("-", "##"))]
    return "\n".join(lines).strip()


def rules(cfg: Config) -> list[str]:
    return [line[1:].strip() for line in load(cfg).splitlines() if line.lstrip().startswith("-")]


def as_rule(text: str) -> str:
    """A decision text as one line, cut at a sentence end when it is long."""
    flat = " ".join(text.split())
    if len(flat) <= MAX_RULE:
        return flat
    cut = flat[:MAX_RULE]
    stop = max(cut.rfind(". "), cut.rfind("; "))
    return (cut[: stop + 1] if stop > MAX_RULE // 2 else cut.rstrip() + "…").strip()


def append(cfg: Config, rule: str, *, bead: str = "", source: str = "") -> str:
    """Add one rule. Returns the line written, or "" if the same rule is there."""
    line = as_rule(rule)
    if not line:
        return ""
    tags = ", ".join(t for t in (bead, source) if t)
    entry = f"- {line}" + (f" ({tags})" if tags else "")
    path = ensure(cfg, seed=False)
    existing = path.read_text()
    if f"- {line}" in existing:
        return ""
    with path.open("a") as fh:
        if not existing.endswith("\n"):
            fh.write("\n")
        fh.write(entry + "\n")
    return entry
