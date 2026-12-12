"""Project themes and evidence from rendered pages. No model or network calls."""

from __future__ import annotations

import importlib
import io
import re
from pathlib import Path
from typing import Any

THEMES = {
    "garden": ("#185c49", "#eff3ef", "#193831", "system-ui, sans-serif", "20px"),
    "editorial": ("#923d24", "#f6efe4", "#34241e", "Georgia, serif", "6px"),
    "signal": ("#224fa5", "#eef3fd", "#142445", "system-ui, sans-serif", "12px"),
    "midnight": ("#9de1ca", "#101820", "#f5f8fc", "system-ui, sans-serif", "16px"),
}
START = "/* Forge theme */"
END = "/* End Forge theme */"


def choose(kind: str, idea: str, options: object) -> tuple[str, str]:
    if not isinstance(options, dict) or set(options) - {"theme", "accent"}:
        raise ValueError("Invalid design settings.")
    theme = str(options.get("theme", "auto"))
    if theme == "auto":
        if re.search(r"\b(dark|night)\b", idea, re.I):
            theme = "midnight"
        elif re.search(r"\b(blog|editorial|portfolio|bakery)\b", idea, re.I):
            theme = "editorial"
        else:
            theme = "signal" if kind in ("dashboard", "fullstack") else "garden"
    if theme not in THEMES:
        raise ValueError("Choose a supported theme.")
    accent = str(options.get("accent") or THEMES[theme][0])
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", accent):
        raise ValueError("Expected a six-digit hex color.")
    return theme, accent


def stylesheet(source: str, theme: str, accent: str = "") -> str:
    theme, accent = choose("", "", dict(theme=theme, accent=accent))
    _, paper, ink, font, radius = THEMES[theme]
    rgb = [int(accent[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    luminance = sum(
        c * (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4)
        for c, v in zip((0.2126, 0.7152, 0.0722), rgb, strict=True)
    )
    text = "#000" if luminance > 0.179 else "#fff"
    panel = "#1b2937" if theme == "midnight" else "#fff"
    block = f"""{START}
:root {{ --accent: {accent}; --ink: {ink}; --paper: {paper}; --surface: {panel};
 --on-accent: {text}; --title: {font}; --radius: {radius}; }}
body {{ background:var(--paper); color:var(--ink); font-family:system-ui,sans-serif; }}
main {{ background:var(--surface); border-radius:var(--radius); overflow-wrap:anywhere; }}
h1,h2,h3 {{ font-family:var(--title); text-wrap:balance; }}
main small {{ color:var(--ink); }}
img,svg,video,canvas,input,select,textarea {{ max-width:100%; }}
button,input,select,textarea {{ min-height:44px; font-size:1rem; }}
button {{ background:var(--accent); color:var(--on-accent); border-radius:var(--radius); }}
button:hover {{ background:var(--accent); filter:brightness(.94); }}
:focus-visible {{ outline:3px solid currentColor; outline-offset:4px; }}
@media(max-width:600px) {{ main {{ margin-block:1rem; padding:1rem; }} }}
@media(prefers-reduced-motion:reduce) {{
  *,*::before,*::after {{ animation-duration:.01ms!important;
    transition-duration:.01ms!important; }}
}}
{END}"""
    if START in source:
        if (
            source.count(START) != 1
            or source.count(END) != 1
            or source.index(END) < source.index(START)
        ):
            raise ValueError("Resolve the existing theme markers first.")
        return source[: source.index(START)] + block + source[source.index(END) + len(END) :]
    return source.rstrip() + "\n\n" + block + "\n"


def audit(page: Any, png: bytes) -> dict[str, Any]:
    script = Path(__file__).with_name("data").joinpath("audit.js").read_text()
    info: dict[str, Any] = page.evaluate(script)
    image = importlib.import_module("PIL.Image")
    with image.open(io.BytesIO(png)) as shot:
        colors = shot.convert("RGB").resize((100, 100)).getcolors(10000)
        info["pixels"] = 10000 - max(n for n, _ in colors)
    suggestions = {
        "unlabelled": "Add descriptive labels to controls and alt text to images.",
        "contrast": "Increase text contrast on solid backgrounds.",
        "tinyLabels": "Increase chart label size or use fewer ticks at narrow widths.",
        "smallTargets": "Enlarge controls or increase their spacing.",
        "overflow": "Constrain wide elements and wrap long text.",
        "heading": "Add one clear main heading.",
        "sparse": "Check the capture for missing or invisible content.",
    }
    info["sparse"] = info["pixels"] < 10
    info["advice"] = [text for k, text in suggestions.items() if info.get(k)]
    return info
