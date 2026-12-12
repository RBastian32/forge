// The home screen lives alongside the workspace so leaving it preserves unfinished text.
let galleryOpen = location.hash === "#gallery";
const templates = {
  website:["Website","HTML, CSS and JavaScript","What should visitors do first?","Landing page, key details and a clear call to action"],
  react:["Web app","React, TypeScript and Vite","What should someone be able to do first?","One working flow, a useful empty state and input validation"],
  dashboard:["Dashboard","React, Tailwind and Recharts","Where will the data come from?","Summary totals, a trend chart and a date filter"],
  fullstack:["Full-stack app","React, FastAPI and SQLite","What should be saved between visits?","Add and list records, persist them and handle input errors"],
  mobile:["Mobile web app","React and a web app manifest","What should work on the go?","A phone-sized home screen and a touch-friendly primary action"],
  python:["Python","Python, uv and pytest","What inputs and outputs do you expect?","A working command, example input and tests for errors"],
  existing:["Existing repository","Detect local Git checkout","What should change first?","Inspect the existing behavior and plan a focused improvement"]
};
function suggest(text) {
  for (const [key,re] of [
    ["mobile",/mobile|phone|pwa/i],["fullstack",/full.?stack|backend|database|sign.?in|login/i],
    ["dashboard",/dashboard|analytics|chart/i],["python",/python|script|command.line/i],
    ["react",/\bapp\b|tracker|react|calculator|planner/i]
  ]) if (re.test(text)) return key;
  return "website";
}
function gallery(data) {
  const visible = galleryOpen || !!data.empty;
  $("connect").hidden = $("welcome").hidden = !visible;
  $("workspace").hidden = visible;
  $("picker").hidden = $("tools").hidden = $("repo").hidden = visible;
  $("backproject").hidden = !visible || !!data.empty;
  if (!visible) return;
  if (!$("firstform").firstChild) newProject();
  const list = $("recentprojects");
  if (list.dataset.projects === JSON.stringify(data.app.projects)) return;
  list.dataset.projects = JSON.stringify(data.app.projects);
  list.replaceChildren();
  const projects = [...data.app.projects].sort((a,b) => (b.opened||0)-(a.opened||0));
  if (!projects.length) return;
  const grid = el("div","projectgrid");
  list.append(el("h2","","Recent projects"),grid);
  for (const p of projects) {
    const a=el("a","projecttile card");
    a.href="?p="+encodeURIComponent(p.key);
    const cover=el("div","cover",p.name.slice(0,2).toUpperCase());
    const line=el("div","projectline");
    line.append(el("b","",p.name),el("span","small soft",p.running?"Working":p.opened?new Date(p.opened*1000).toLocaleDateString():"Open →"));
    a.append(cover,line);
    grid.append(a);
    if (p.picture) loadPicture(cover,p.picture,"desktop",p.key);
  }
}
function openGallery() {
  if(view==="preview") preview.close();
  galleryOpen=true;
  $("switch").open=false;
  gallery(last);
  window.scrollTo(0,0);
}
$("projectsbtn").onclick=openGallery;
$("backproject").onclick=()=>{
  galleryOpen=false;
  history.replaceState(null,"",location.pathname+location.search);
  gallery(last);
  renderTop(last);
  if(view==="preview") preview.open();
};
function newProject() {
  const form=el("form","form");
  function field(id,title,hint,tag="input") {
    const wrap=el("div","createfield");
    const label=el("label","",title);
    const input=el(tag);
    input.id=id;
    if(tag==="input") input.type="text";
    label.htmlFor=id;
    input.placeholder=hint;
    wrap.append(label,input);
    return [wrap,input];
  }
  const [intro,idea]=field("idea","Project idea","A dashboard that shows where my money goes each month…","textarea");
  idea.maxLength=4500;
  const template=el("select");
  template.id="template";
  template.setAttribute("aria-label","Project type");
  template.add(new Option("Auto · choose a starter",""));
  for(const [key,[title]] of Object.entries(templates)) template.add(new Option(title,key));
  const choices=el("div","createchoices");
  const stack=el("span","small soft","Choose a starter or describe your idea.");
  const review=el("button","primary","Review plan");
  review.type="button";
  choices.append(template,stack,review);
  const design=designSettings();
  design.section.hidden=true;
  const plan=el("section","brief");
  plan.hidden=true;
  const [question,answer]=field("goal","Main goal","Optional");
  const [features,scope]=field("scope","First version","What should be included?","textarea");
  const [look,style]=field("look","Style or constraints","Optional · e.g. high contrast");
  plan.append(question,features,look);
  const [n,name]=field("projectname","Project name","Garden log");
  const [f,folder]=field("folder","Project folder","~/projects/garden-log");
  name.required=folder.required=true;
  name.maxLength=61;
  const options=el("div","createoptions");
  const storage=el("fieldset","savechoices");
  storage.append(el("legend","","Save to"));
  for(const [value,title] of [["off","Local only"],["private","Private GitHub repository"],["public","Public GitHub repository"]]){
    const row=el("label","radio");
    const input=el("input");
    input.type="radio"; input.name="github"; input.value=value; input.checked=value==="off";
    row.append(input,title);
    storage.append(row);
  }
  const notice=el("div","small soft");
  let customName=false,customFolder=false,manual=false,customScope=false;
  folder.oninput=()=>{ customFolder=true; };
  scope.oninput=()=>{ customScope=true; };
  function updateFolder(){
    if(customFolder) return;
    const slug=name.value.toLowerCase().replace(/[^a-z0-9._-]+/g,"-").replace(/^-+|-+$/g,"");
    folder.value=slug?"~/projects/"+slug:"";
  }
  name.oninput=()=>{ customName=true; updateFolder(); };
  function update(){
    const key=template.value;
    design.refresh();
    design.section.hidden=!key || ["python","existing"].includes(key);
    const item=templates[key];
    stack.textContent=item?.[1]||"Choose a starter or describe your idea.";
    question.querySelector("label").textContent=item?.[2]||"Main goal";
    if(!customScope) scope.value=item?.[3]||"";
    notice.textContent=key==="existing"?"Use a trusted checkout. Setup runs its checks. Existing Forge projects keep their settings.":
      ["react","fullstack","dashboard","mobile"].includes(key)?"Installs npm dependencies and starts the Vite watcher.":"";
    if(form.querySelector("input[name=github]:checked")?.value!=="off")
      notice.textContent+=" The project files and brief will be pushed to GitHub.";
  }
  storage.onchange=update;
  template.onchange=()=>{ manual=!!template.value; if(!manual && idea.value.trim())template.value=suggest(idea.value); update(); };
  idea.oninput=()=>{
    if(!manual) template.value=idea.value.trim()?suggest(idea.value):"";
    if(!customName){
      const words=idea.value.replace(/^(please )?(build|make|create|design|i want|i need) (me )?(an? |the )?/i,"")
        .split(/\s+(for|with|to|that|where|so|using|which|and)\s+/i)[0]
        .replace(/[^a-z0-9 ]/gi," ").trim().split(/\s+/).slice(0,4);
      name.value=words.map(w=>w.slice(0,1).toUpperCase()+w.slice(1)).join(" ").slice(0,61);
      updateFolder();
    }
    update();
  };
  review.onclick=()=>{
    if(!template.value) template.value=suggest(idea.value);
    update();
    plan.hidden=false;
    review.textContent="Plan details";
    answer.focus();
  };
  const attach=el("input");
  attach.type="file"; attach.accept=".txt,.md"; attach.id="brief-file";
  const label=el("label","attach","＋ Add notes");
  label.htmlFor=attach.id;
  attach.onchange=async()=>{
    const file=attach.files[0];
    if(!file) return;
    if(file.size>4500 || !/\.(txt|md)$/i.test(file.name)){
      said.textContent="Choose a .txt or .md file under 4,500 bytes."; return;
    }
    const next=(idea.value+"\n"+await file.text()).trim();
    if(next.length>idea.maxLength){ said.textContent="Shorten the notes to fit the project idea."; return; }
    idea.value=next; idea.oninput(); said.textContent="";
  };
  const tools=el("div","ideatools");
  tools.append(label,attach);
  intro.append(tools);
  const go=el("button","primary","Create project");
  const said=el("div","reply");
  said.setAttribute("role","status");
  form.onsubmit=async e=>{
    e.preventDefault();
    if(go.disabled) return;
    const github=form.querySelector("input[name=github]:checked").value;
    const body={name:name.value,folder:folder.value,github};
    if(template.value || idea.value.trim()){
      body.template=template.value||suggest(idea.value);
      if(!design.section.hidden) body.design=design.value();
      body.idea=[idea.value.trim(),...(!plan.hidden? [answer.value&&question.querySelector("label").textContent+" "+answer.value,scope.value&&"First version — "+scope.value,style.value&&"Constraints — "+style.value]:[])].filter(Boolean).join("\n\n");
    }
    said.className="reply";
    said.textContent="Setting up your project and running checks. This can take a few minutes.";
    const controls=[...form.elements];
    controls.forEach(x=>x.disabled=true);
    try {
      const out=await post("new-project",body);
      if(!out.ok || !out.data.key){ said.className="reply bad"; said.textContent=out.text; return; }
      const key=out.data.key;
      if(body.idea) sessionStorage.setItem("plan:"+key,body.idea);
      const warnings=(out.data.steps||[]).filter(s=>s.status==="failed" || s.step==="github" && github!=="off" && s.status==="skipped").map(s=>s.detail);
      if(out.data.gate && !out.data.gate.passed) warnings.push("Project checks failed. Open Health for details.");
      if(out.data.vite){
        const start=await post("studio",{project:key,verb:"start"});
        if(!start.ok) warnings.push(start.text);
      }
      if(warnings.length) sessionStorage.setItem("warnings:"+key,warnings.join(" "));
      location.href="?p="+encodeURIComponent(key)+(out.data.preview?"#preview":"#plan");
    } catch(err){ said.className="reply bad"; said.textContent=err.message; }
    finally { controls.forEach(x=>x.disabled=false); }
  };
  options.append(n,f);
  form.append(intro,choices,plan,design.section,options,storage,notice,go,said);
  $("firstform").append(form);
}
function resumeBrief(){
  const idea=sessionStorage.getItem("plan:"+KEY);
  if(idea && !last.chat.messages.length && !$("say").value){
    $("say").value="Help me plan this project. Ask about missing decisions, then show me the tasks for approval.\n\n"+idea;
    $("say").style.height="112px";
  }
  const warning=sessionStorage.getItem("warnings:"+KEY);
  if(warning){
    $("chaterror").textContent=warning;
    $("chaterror").hidden=false;
    sessionStorage.removeItem("warnings:"+KEY);
  }
}
