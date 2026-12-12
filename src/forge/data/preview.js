// Keep the same browser document during resize and ordinary status polls.
// Discard replies from the previous source or a view that has already closed.
const preview = (() => {
  const frame = $("siteframe"), canvas = $("canvas"), panel = $("preview");
  const source = $("previewsource"), expand = $("expandsite"), status = $("sitestatus");
  const devices = {desktop: [1440, 900], tablet: [768, 1024], mobile: [390, 844]};
  let device = innerWidth < 700 ? "mobile" : "desktop";
  let generation = 0, timer, loaded = "";

  function fit() {
    const [w, h] = devices[device];
    const scale = Math.min(1, (canvas.clientWidth - 24) / w, (canvas.clientHeight - 24) / h);
    if (scale <= 0) return;
    for (const page of [frame, $("draftframe")]) {
      page.width = w;
      page.height = h;
      page.style.transform = "translate(-50%, -50%) scale(" + scale + ")";
    }
    canvas.style.setProperty("--site-width", w * scale + "px");
    canvas.style.setProperty("--site-height", h * scale + "px");
    $("dimensions").textContent = w + " × " + h + " · " + Math.round(scale * 100) + "%";
  }
  new ResizeObserver(() => requestAnimationFrame(fit)).observe(canvas);
  const sizes = panel.querySelectorAll("[data-device]");
  function resize(name) {
    device = name;
    sizes.forEach(b => b.setAttribute("aria-pressed", String(b.dataset.device === name)));
    fit();
  }
  sizes.forEach(b => b.onclick = () => resize(b.dataset.device));
  resize(device);

  function wide(on) {
    panel.classList.toggle("wide", on);
    expand.title = on ? "Exit expanded preview" : "Expand preview";
    expand.setAttribute("aria-label", expand.title);
    expand.replaceChildren(icon(on ? "shrink" : "expand"));
    fit();
  }
  expand.onclick = () => wide(!panel.classList.contains("wide"));
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && panel.classList.contains("wide")) wide(false);
  });

  window.addEventListener("message", e => {
    if ((e.source === frame.contentWindow || e.source === $("draftframe").contentWindow) &&
        e.data === "forge:exit-expanded-preview" &&
        panel.classList.contains("wide")) wide(false);
  });

  function unload() {
    loaded = "";
    frame.hidden = true;
    frame.removeAttribute("src");
    status.className = "";
  }
  function message(title, detail, state) {
    unload();
    $("previewhint").hidden = false;
    $("previewtitle").textContent = title;
    $("previewhelp").textContent = detail;
    $("askbuild").hidden = state !== "Watching";
    status.textContent = state;
  }
  async function update(id, force) {
    try {
      const result = await post("preview", {source: source.value});
      if (generation !== id) return;
      if (!result.ok) throw new Error(result.text);
      const {url, root, revision} = result.data;
      studio.live(result.data);
      if (!url) {
        message("Waiting for a web build",
          "This view will open automatically when an index.html appears in dist, build, out, site or public. You can also choose another source.", "Watching");
      } else if (force || loaded !== url + revision) {
        loaded = url + revision;
        $("previewhint").hidden = true;
        frame.hidden = false;
        frame.src = url + studio.path();
        fit();
        status.textContent = "Live · " + root + "/index.html";
        status.className = "live";
      }
    } catch (err) {
      if (generation === id) message("Preview unavailable", err.message, "Retrying");
    } finally {
      if (generation === id) timer = setTimeout(() => update(id, false), 1800);
    }
  }
  function restart() {
    clearTimeout(timer);
    update(++generation, true);
  }
  source.onchange = () => { studio.change(); unload(); restart(); };
  $("reloadsite").onclick = restart;
  $("askbuild").onclick = () => {
    wide(false);
    startPlanning();
    if (!$("say").value.trim()) {
      $("say").value = "Help me plan a local web preview. Put the site and its assets in dist/ with an index.html entry page.";
    }
  };

  return {
    collapse() { wide(false); },
    reload() { if (view === "preview") restart(); },
    open() {
      const selected = source.value || "main";
      const choices = [new Option("Main project", "main")];
      for (const a of last.agents) {
        if (a.role === "coder" && a.slot) {
          choices.push(new Option("Worker " + a.slot.split("-")[1], a.slot));
        }
      }
      source.replaceChildren(...choices);
      source.value = selected;
      studio.open();
      restart();
    },
    close() {
      studio.close();
      ++generation;
      clearTimeout(timer);
      wide(false);
      unload();
    }
  };
})();
