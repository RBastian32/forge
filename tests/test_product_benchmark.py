import json
import os

import pytest
from test_visual import browser


def test_five_product_cases_and_no_unrequested_spend(tmp_path, monkeypatch):
    from forge import product_benchmark as bench

    assert set(bench.CASES) == {"finance", "fitness", "study", "business", "inventory"}
    monkeypatch.setattr(bench, "generate", lambda *_: pytest.fail("unexpected model call"))
    before = set(tmp_path.iterdir())
    with pytest.raises(FileNotFoundError):
        bench.run(tmp_path, live=False)
    assert set(tmp_path.iterdir()) == before


def test_benchmark_exercises_interaction_persistence_and_mobile(tmp_path):
    browser()
    from forge import product_benchmark as bench

    (
        tmp_path / "index.html"
    ).write_text("""<!doctype html><meta name="viewport" content="width=device-width">
    <h1>Log</h1><label>Minutes <input id="amount"></label><button id="add">Add</button>
    <output id="total">0</output><script>
    total.textContent=localStorage.minutes||'0';
    add.onclick=()=>total.textContent=localStorage.minutes=Number(total.textContent)+Number(amount.value)
    </script>""")
    checks = bench.evaluate(tmp_path, "fitness")
    assert set(checks) == {"desktop", "mobile"}
    assert all(c["functional"] and c["layout"] for c in checks.values())
    assert (tmp_path / "mobile.png").stat().st_size > 100
    (tmp_path / "index.html").write_text("<h1>Log</h1><output id='total'>0</output>")
    assert not any(c["functional"] for c in bench.evaluate(tmp_path, "fitness").values())


def test_model_can_only_write_a_single_html_response(tmp_path, fake_bin, monkeypatch):
    from forge import product_benchmark as bench

    from conftest import write_script

    monkeypatch.setenv("PATH", str(fake_bin) + os.pathsep + os.environ["PATH"])
    write_script(
        fake_bin / "claude",
        """import json,sys
a=sys.argv
assert a[a.index("--tools")+1]=="" and "--strict-mcp-config" in a
assert float(a[a.index("--max-budget-usd")+1])<=1
print(json.dumps(dict(type="result",is_error=False,result="<html><body>Hi!</body></html>",total_cost_usd=0.12)))""",
    )
    result = bench.generate(tmp_path, "fitness")
    assert result["cost_usd"] == 0.12
    assert "Hi!" in (tmp_path / "index.html").read_text()
    assert not any("token" in k and type(v) is str for k, v in result.items())
    assert json.dumps(result)
    with pytest.raises(FileExistsError):
        bench.generate(tmp_path, "fitness")


def test_bakery_required_fields(tmp_path):
    browser()
    from forge import product_benchmark as bench

    (tmp_path / "index.html").write_text("""<h1 id="menu">Buns</h1><p id="hours">Mon</p>
    <form onsubmit="event.preventDefault();confirmation.textContent='Thanks'">
    <input id="name" required><input id="email" required><input id="date" type="date" required>
    <button id="add">Send</button></form><output id="confirmation"></output>""")
    for c in bench.evaluate(tmp_path, "business").values():
        assert c["functional"] and c["design"]["unlabelled"] >= 3


def test_inventory_must_refuse_overselling(tmp_path):
    browser()
    from forge import product_benchmark as bench

    (tmp_path / "index.html").write_text("""<h1>Stock</h1><input id="amount">
    <button id="add">Receive</button><button id="remove">Dispatch</button>
    <output id="total">0</output><script>
    total.textContent=localStorage.qty||'0';
    function change(sign){
      total.textContent=localStorage.qty=Number(total.textContent)+sign*Number(amount.value)
    }
    add.onclick=()=>change(1)
    document.querySelector('#remove').onclick=()=>change(-1)
    </script>""")
    result = bench.evaluate(tmp_path, "inventory")
    assert all(not check["functional"] for check in result.values())
