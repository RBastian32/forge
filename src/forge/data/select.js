// Runs inside the opaque preview frame. Send labels, never input values or markup.
(() => {
  let selecting = false, box;
  function hide() { box?.remove(); box = null; }
  function highlight(node) {
    if (!node || node === box) return;
    const rect = node.getBoundingClientRect();
    if (!box) {
      box = document.createElement("div");
      box.style.cssText = "position:fixed;pointer-events:none;z-index:2147483647;outline:3px solid #ff692d;background:#ff692d1c";
      document.documentElement.append(box);
    }
    Object.assign(box.style, {left: rect.left+"px", top: rect.top+"px",
      width: rect.width+"px", height: rect.height+"px"});
  }
  window.addEventListener("message", e => {
    if (e.source !== parent) return;
    if (e.data?.type === "forge:align") {
      window.scrollTo({top:e.data.y, left:e.data.x, behavior:"instant"});
      return;
    }
    if (e.data?.type !== "forge:pick") return;
    selecting = e.data.enabled === true;
    if (!selecting) hide();
  });
  window.addEventListener("pointermove", e => { if (selecting) highlight(e.target); }, true);
  window.addEventListener("click", e => {
    if (!selecting || !(e.target instanceof Element)) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    const node = e.target.closest("button,a,[role=button]") || e.target;
    const parts = [];
    for (let current=node; current && parts.length<6; current=current.parentElement) {
      if (current.id) { parts.unshift("#"+CSS.escape(current.id)); break; }
      if (!current.parentElement) break;
      const index = Array.from(current.parentElement?.children || []).indexOf(current)+1;
      parts.unshift(current.localName + ":nth-child(" + index + ")");
    }
    const text = node.matches("input,textarea,select,[contenteditable]") ? "" :
      (node.innerText || node.getAttribute("aria-label") || "").trim().replace(/\s+/g," ").slice(0,180);
    hide();
    const peers = Array.from(document.getElementsByTagName(node.localName));
    const position = peers.indexOf(node) + "/" + peers.length;
    parent.postMessage({type:"forge:element", tag:node.localName, text, position,
      x:scrollX, y:scrollY,
      selector:parts.join(" > ").slice(0,512),path:location.pathname}, "*");
    selecting = false;
    hide();
  }, true);
  window.addEventListener("scroll", () => {
    parent.postMessage({type:"forge:scrolled",x:scrollX,y:scrollY},"*");
  }, {passive:true});
  window.addEventListener("keydown", e => {
    if (e.key === "Escape" && selecting) {
      selecting = false;
      hide();
      parent.postMessage("forge:cancel-pick", "*");
    }
  });
})();
