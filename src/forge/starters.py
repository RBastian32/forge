"""Local project starters. Ideas are data in a brief, never executable template text."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from forge import gate, preview

VITE = {"react", "dashboard", "mobile", "fullstack"}
KINDS = VITE | {"website", "python", "existing"}
CSS = """
* {box-sizing:border-box}
body {margin:0;background:#eff3ef;color:#193831;font:17px/1.6 system-ui}
main {width:min(800px,92%);margin:9vh auto;padding:clamp(20px,6vw,60px);border-radius:26px;
background:white;box-shadow:0 18px 70px #19383110;overflow-wrap:anywhere}
small {text-transform:uppercase;font-weight:bold;letter-spacing:.17em;color:#478474}
h1 {font-size:clamp(32px,7vw,66px);line-height:1.04;letter-spacing:-.045em;margin:.35em 0}
button {font:inherit;border:none;cursor:pointer;border-radius:32px;background:#185c49;
color:white;padding:10px 24px}
button:hover {background:#267861}
"""
API = """# /// script
# requires-python = ">=3.11"
# dependencies = ["fastapi", "uvicorn"]
# ///
from contextlib import closing
import sqlite3
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

app = FastAPI()

@app.get("/api/count")
def read_count() -> int:
    return count(False)

@app.post("/api/count")
def add_entry() -> int:
    return count(True)

def count(add: bool) -> int:
    with closing(sqlite3.connect("data.sqlite3")) as db, db:
        db.execute("create table if not exists clicks (created default current_timestamp)")
        if add:
            db.execute("insert into clicks default values")
        return db.execute("select count(*) from clicks").fetchone()[0]

app.mount("/", StaticFiles(directory="dist", html=True), name="site")
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
"""
SITE_TEST = """import unittest
from pathlib import Path


class Site(unittest.TestCase):
    def test_entry(self):
        page = Path("site/index.html").read_text()
        self.assertIn("<h1", page)
        self.assertIn("viewport", page)
"""
IGNORE = "dist/\nnode_modules/\n.env\n.env.*\n*.sqlite3*\n.DS_Store\n"


def write(root: Path, kind: str, name: str, idea: str) -> None:
    """Populate an empty directory. Name is restricted by the creation endpoint."""

    def put(path: str, body: str) -> None:
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("x") as stream:
            stream.write(body.strip() + "\n")

    put(".gitignore", IGNORE)
    put("docs/brief.md", "# First version\n\n" + (idea or name))
    if kind == "python":
        put(
            "main.py",
            f'def title() -> str:\n    return "{name}"\n\n'
            '\nif __name__ == "__main__":\n    print(title())',
        )
        put(
            "tests/test_main.py",
            "from main import title\n\n\ndef test_title():\n    assert title().strip()",
        )
        return
    head = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{name}</title>"
    )
    if kind == "website":
        put(
            "site/index.html",
            head
            + """
<link rel="stylesheet" href="style.css"></head><body>
<main><small>Welcome</small>
<h1>"""
            + name
            + """</h1>
<p>A new project, ready to make your own.</p>
<button id="begin">Get started</button></main>
<script src="app.js"></script></body></html>""",
        )
        put("site/style.css", CSS)
        put(
            "site/app.js",
            """document.querySelector("#begin").onclick = () => {
  document.querySelector("p").textContent = "You’re all set.";
};""",
        )
        put("tests/__init__.py", "")
        put("tests/test_site.py", SITE_TEST)
        return
    deps = {"react": "^19.2.0", "react-dom": "^19.2.0"}
    dev = {
        "vite": "^8.0.0",
        "vitest": "^4.1.0",
        "typescript": "^5.9.0",
        "@types/react": "^19.2.0",
        "@types/react-dom": "^19.2.0",
    }
    hooks = ""
    imports = ""
    extra = ""
    action = "setTotal(next(total))"
    css = CSS
    if kind == "dashboard":
        deps.update({"recharts": "^3.0.0", "react-is": "^19.2.0", "tailwindcss": "^4.1.0"})
        dev["@tailwindcss/vite"] = "^4.1.0"
        put(
            "vite.config.mjs",
            'import tw from "@tailwindcss/vite";\nexport default {plugins:[tw()]};',
        )
        css = '@import "tailwindcss";\n' + CSS
        imports = 'import { ResponsiveContainer, BarChart, Bar, XAxis } from "recharts";'
        extra = """<p className="font-medium">Weekly activity · sample data</p>
    <ResponsiveContainer width="100%" height={180}>
      <BarChart data={["Mon","Tue","Wed","Thu","Fri"].map((day,i) =>
        ({day, value:[7,12,5,10,8+total][i]}))}>
        <XAxis dataKey="day" /><Bar dataKey="value" fill="#31856b" radius={6}/>
      </BarChart>
    </ResponsiveContainer>"""
    if kind == "mobile":
        head += '<link rel="manifest" href="/app.webmanifest">'
        head += '<meta name="theme-color" content="#185c49">'
        put(
            "public/app.webmanifest",
            json.dumps(
                dict(
                    name=name,
                    short_name=name[:12],
                    start_url="/",
                    display="standalone",
                    theme_color="#185c49",
                    background_color="#eff3ef",
                    icons=[dict(src="/icon.svg", sizes="any", type="image/svg+xml")],
                )
            ),
        )
        put(
            "public/icon.svg",
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
            '<rect width="100" height="100" rx="24" fill="#185c49"/>'
            '<circle cx="50" cy="50" r="22" fill="white"/></svg>',
        )
        css += "main {max-width:440px} button {width:100%;min-height:52px}"
    if kind == "fullstack":
        put("api.py", API)
        put(
            "README.md",
            f"# {name}\n\nRun `npm run build` then `uv run api.py`. "
            "Open http://127.0.0.1:8000 for persistent data. "
            "Forge previews use in-memory sample data.",
        )
        imports = 'import { useEffect } from "react";'
        hooks = """  const server = location.hostname === "127.0.0.1" && location.port === "8000";
  const [busy, setBusy] = useState(server);
  const [error, setError] = useState("");
  async function sync(method: "GET" | "POST") {
    setBusy(true);
    try {
      const r = await fetch("/api/count", {method});
      if (!r.ok) throw new Error();
      setTotal(await r.json());
      setError("");
    } catch { setError("Could not reach the database."); }
    finally { setBusy(false); }
  }
  useEffect(() => { if (server) void sync("GET"); }, []);
  if (busy) return <main>Loading…</main>;
"""
        action = 'server ? void sync("POST") : setTotal(next(total))'

        extra = """<p>{error || (server ? "SQLite" : "Local demo")}</p>"""
    put(
        "package.json",
        json.dumps(
            dict(
                name="forge-app",
                private=True,
                type="module",
                scripts=dict(dev="vite", test="vitest run", build="tsc --noEmit && vite build"),
                dependencies=deps,
                devDependencies=dev,
            ),
            indent=2,
        ),
    )
    put(
        "tsconfig.json",
        json.dumps(
            dict(
                compilerOptions=dict(
                    target="ES2022",
                    module="ESNext",
                    moduleResolution="Bundler",
                    jsx="react-jsx",
                    strict=True,
                    skipLibCheck=True,
                    types=["vite/client"],
                ),
                include=["src"],
            ),
            indent=2,
        ),
    )
    put(
        "index.html",
        head
        + '</head><body><div id="root"></div><script type="module" src="/src/main.tsx"></script>'
        "</body></html>",
    )
    put("src/style.css", css)
    put("src/model.ts", "export const next = (value: number) => value + 1;")
    put(
        "src/model.test.ts",
        """import { expect, test } from "vitest";
import { next } from "./model";
test("increments by one", () => expect(next(4)).toBe(5));""",
    )
    put(
        "src/main.tsx",
        """import { useState } from "react";
import { createRoot } from "react-dom/client";
import { next } from "./model";
import "./style.css";
"""
        + imports
        + """
function App() {
  const [total, setTotal] = useState(0);
"""
        + hooks
        + """  return <main>
    <small>Activity</small>
    <h1>"""
        + name
        + """</h1>
    """
        + extra
        + """
    <p aria-live="polite">Entries today · {total}</p>
    <button onClick={() => """
        + action
        + """}>Add entry</button>
  </main>;
}
createRoot(document.getElementById("root")!).render(<App/>);""",
    )


def detect(home: Path) -> str:
    if (home / "package.json").is_file():
        return "npm"
    if (home / "pyproject.toml").is_file() or any(home.glob("*.py")):
        return "python"
    if any((home / part / "index.html").is_file() for part in preview.ROOTS):
        return "static"
    raise ValueError(
        "Choose a Python, npm or static web repository, or configure it with forge init."
    )


def prepare(
    home: Path, kind: str, name: str, idea: str, options: object = None
) -> tuple[bool, str | None]:
    if kind not in KINDS:
        raise ValueError("Unknown project template.")
    if kind == "existing":
        if not (home / ".git").is_dir():
            raise ValueError("Choose an existing Git checkout.")
        kind = detect(home)
    else:
        if home.is_symlink() or (home.exists() and any(home.iterdir())):
            raise ValueError("Choose an empty folder for a new project.")
        required = ["git", "bd"]
        if kind in VITE:
            required.extend(["node", "npm"])
        elif kind == "python":
            required.append("uv")
        else:
            required.append("python3")
        for tool in required:
            if not shutil.which(tool):
                raise ValueError(f"Install {tool} before creating this project.")
        home.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=home.parent, prefix=".starter-") as temp:
            root = Path(temp) / "project"
            write(root, kind, name, idea)
            if kind != "python":
                from forge import design

                theme, accent = design.choose(kind, idea, {} if options is None else options)
                css = root / ("src/style.css" if kind in VITE else "site/style.css")
                css.write_text(design.stylesheet(css.read_text(), theme, accent))
                with (root / "docs/brief.md").open("a") as brief:
                    brief.write(
                        f"\nInitial theme {theme}, accent {accent}. "
                        "Reuse the current stylesheet variables across pages.\n"
                    )
            if kind in VITE:
                result = gate.run_gate(
                    "npm install --package-lock-only --ignore-scripts --no-audit --no-fund",
                    root,
                    timeout=120,
                )
                if not result.passed:
                    raise ValueError(result.tail or result.summary())
            root.rename(home)
    if kind in VITE:
        return False, "npm test && npm run build"
    if kind == "npm":
        return False, "npm test"
    if kind in {"website", "static"}:
        return (
            False,
            "python3 -m unittest discover -s tests"
            if kind == "website"
            else "python3 -c 'from pathlib import Path; assert any("
            'p.is_file() for p in Path().glob("*/index.html"))\'',
        )
    return True, None
