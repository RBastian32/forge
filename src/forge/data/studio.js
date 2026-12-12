// Selection is a hint from an opaque-origin guest. Only a workspace button may
// request an edit. All changes remain in the server's draft until approval.
const studio = (() => {
  const frame = $("siteframe"), draftFrame = $("draftframe"), picker = $("selectelement");
  const source = $("previewsource"), panel = $("editpanel"), input = $("editrequest");
  let state = {}, live = null, target = null, draft = null, picking = false, busy = false;
  let pagePath = "", active = false, mode = "after", original = null;
  const info = text => { $("studiostatus").textContent = text; };

  function controls() {
    const main = source.value === "main";
    source.disabled = busy || !!target;
    picker.hidden = !!target;
    picker.disabled = !live?.url || !main || busy || !!target;
    $("vite").hidden = !!target || !main || !state.vite && !state.running;
    $("vite").textContent = state.running ? "Stop Vite" : "Start Vite";
    $("vite").title = state.running ? "Stop the local build watcher" : "Run the project’s installed Vite in watch mode";
    $("vite").disabled = busy || !!target;
    $("undoedit").hidden = !main || !state.undo || !!target;
    $("undoedit").disabled = busy;
    $("undoedit").title = state.undo ? "Restore " + state.undo.file : "";
    $("approveedit").disabled = busy || !draft?.passed;
    $("discardedit").disabled = $("sendedit").disabled = $("canceledit").disabled = busy;
    input.disabled = $("edittheme").disabled = $("editmode").disabled = busy;
    $("canceledit").hidden = !!draft;
    $("sendedit").textContent = busy ? "Working…" : "Preview edit";
    $("editresult").hidden = $("comparebar").hidden = !draft;
    panel.hidden = !active || !target;
    document.querySelector(".rail .chat").hidden = !panel.hidden;
    if (!main) info("Worker preview · read only");
  }

  let scroll = {x:0,y:0};
  function align(destination) {
    if (target) destination.contentWindow.postMessage({type:"forge:align", ...scroll}, "*");
  }
  function alignBoth() {
    align(frame);
    align(draftFrame);
  }
  [frame, draftFrame].forEach(f => f.addEventListener("load", () => align(f)));
  window.addEventListener("message", e => {
    if (!active || !target || e.data?.type !== "forge:scrolled" || mode === "split") return;
    const current = draft && mode === "after" ? draftFrame : frame;
    if (e.source !== current.contentWindow) return;
    const {x,y} = e.data;
    if (Number.isFinite(x) && Number.isFinite(y)) scroll = {x,y};
  });
  $("canvas").addEventListener("wheel", e => {
    if (!draft || mode !== "split") return;
    e.preventDefault();
    scroll = {x:Math.max(0,scroll.x + e.deltaX),y:Math.max(0,scroll.y + e.deltaY)};
    alignBoth();
  }, {passive:false});

  function compare(next) {
    mode = next;
    $("comparebar").querySelectorAll("button").forEach(b =>
      b.setAttribute("aria-pressed", String(b.dataset.compare === mode)));
    $("split").hidden = mode !== "split";
    $("canvas").classList.toggle("comparing", mode === "split");
    $("canvas").style.setProperty("--cut", Number($("split").value) / 100);
    draftFrame.hidden = !draft || mode === "before";
    draftFrame.style.clipPath = mode === "split" ? "inset(0 0 0 " + $("split").value + "%)" : "";
    draftFrame.style.pointerEvents = mode === "split" ? "none" : "";
    frame.style.visibility = draft && mode === "after" ? "hidden" : "";
    frame.style.pointerEvents = draft && mode === "split" ? "none" : "";
    if (draft) alignBoth();
  }
  $("split").oninput = () => compare("split");
  $("comparebar").querySelectorAll("button").forEach(b => b.onclick = () => compare(b.dataset.compare));

  function pick(on) {
    picking = on;
    picker.setAttribute("aria-pressed", String(on));
    frame.contentWindow.postMessage({type:"forge:pick", enabled:on}, "*");
    info(on ? "Click an element · Esc to cancel" : "");
  }
  picker.onclick = () => pick(!picking);
  frame.addEventListener("load", () => { if (picking) pick(true); });
  document.addEventListener("keydown", e => { if (picking && e.key === "Escape") pick(false); });

  function showSelection(selection, base) {
    target = selection;
    original = base;
    pagePath = selection.path.slice(1);
    const title = el("b", "", target.tag + (target.text ? " · " + target.text : ""));
    title.title = target.selector;
    $("selected").replaceChildren(title);
    preview.collapse();
    controls();
  }
  window.addEventListener("message", e => {
    if (e.source !== frame.contentWindow || !active || !picking || !live?.url) return;
    if (e.data === "forge:cancel-pick") { pick(false); return; }
    if (e.data?.type !== "forge:element") return;
    const {tag, text, selector, path, position, x, y} = e.data;
    if (!Number.isFinite(x) || !Number.isFinite(y) || typeof position !== "string") return;
    scroll = {x,y};
    if (![tag,text,selector,path].every(s => typeof s === "string" && s.length <= 512)) return;
    pick(false);
    showSelection({tag, text, selector, path, position}, live);
    (input.hidden?$("edittheme"):input).focus();
  });

  function reset() {
    scroll = {x:0,y:0};
    draft = target = original = null;
    input.value = "";
    $("editlog").replaceChildren();
    $("editerror").hidden = true;
    draftFrame.removeAttribute("src");
    compare("after");
    controls();
  }
  $("canceledit").onclick = reset;
  function showDraft(data) {
    draft = data;
    showSelection(data.selection, data.original);
    $("editlog").append(el("div","msg you",data.request));
    $("editchecks").textContent = data.checks.replace(/^gate passed/, "Checks passed").replace(/^gate failed/, "Checks failed");
    $("editchecks").className = data.passed ? "passed" : "failed";
    $("editfile").textContent = "View changes · " + data.file;
    $("editdiff").textContent = data.diff;
    draftFrame.src = data.url + data.selection.path.slice(1);
    compare("after");
    controls();
    if (compact.matches) $("preview").scrollIntoView({block:"start"});
  }
  $("editmode").onchange = () => {
    const theme=$("editmode").value==="design";
    input.hidden=theme;
    $("edittheme").hidden=!theme;
    $("edithelp").textContent = theme ? "Applies colors and typography to the shared style.css. Preview before saving." : $("editmode").value === "local" ?
      "Plain HTML · Try “Change text to Publish” or “Make it larger and blue”." :
      "Sends the selection, request, project notes and relevant source files to Claude. Up to $1 per request.";
  };
  $("editmode").onchange();

  async function run(verb, extra={}) {
    if (busy) return;
    pick(false);
    busy = true;
    controls();
    $("editerror").hidden = true;
    try {
      const out = await post("studio", {verb, ...extra});
      if (!out.ok) throw new Error(out.text);
      if (verb === "draft") {
        input.value = "";
        showDraft(out.data);
      } else {
        state = out.data;
        if (verb === "inspect") {
          if (state.pending && source.value === "main" && draft?.id !== state.pending.id) {
            showDraft(state.pending);
            preview.reload();
          } else if (!state.pending && draft) reset();
          if (state.problem) info(state.problem);
        } else {
          reset();
          preview.reload();
          info(({approve:"Saved locally",discard:"Draft discarded",undo:"Edit undone",
            start:"Vite is watching for changes",stop:"Vite stopped"})[verb]);
        }
      }
    } catch (err) {
      if (target) {
        $("editerror").hidden = false;
        $("editerror").textContent = err.message;
      } else info(err.message);
    } finally {
      busy = false;
      controls();
    }
  }
  $("sendedit").onclick = () => {
    const request=input.hidden?$("edittheme").value:input.value.trim();
    if (!request || !target) return;
    run("draft", {id:draft?.id, request, selection:target, source:source.value,
      engine:$("editmode").value, url:original.url, revision:original.revision});
  };
  $("approveedit").onclick = () => run("approve", {id:draft.id});
  $("discardedit").onclick = () => run("discard", {id:draft.id});
  $("undoedit").onclick = () => run("undo", {id:state.undo.id});
  $("vite").onclick = () => run(state.running ? "stop" : "start");
  return {
    open() { active = true; run("inspect"); },
    close() { active = false; if (!target) pagePath = ""; pick(false); controls(); },
    path() { return pagePath; },
    change() { pick(false); pagePath = ""; live = null; controls(); },
    live(data) {
      live = data;
      if (target && (original.url !== data.url || original.revision !== data.revision)) {
        info("Original changed · select again");
      }
      controls();
    }
  };
})();
