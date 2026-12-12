// Mode switches leave the project, editor, chat and preview mounted.
const workspaceMode=$("mode");
try {
  if(localStorage.getItem("forge.mode")==="developer") workspaceMode.value="developer";
} catch {}
workspaceMode.onchange=()=>{
  for(const item of document.querySelectorAll("[data-dev]")) item.hidden=workspaceMode.value!=="developer";
  try { localStorage.setItem("forge.mode",workspaceMode.value); } catch {}
};
workspaceMode.onchange();

const themes={garden:"Garden · soft green",editorial:"Editorial · warm serif",signal:"Signal · crisp blue",midnight:"Midnight · dark"};
for(const [key,name] of Object.entries(themes)) $("edittheme").add(new Option(name,key));

function designSettings(){
  const section=el("details","design");
  section.append(el("summary","","Design settings"));
  const theme=el("select"),accent=el("input"),ref=el("input");
  const choices=el("div","createoptions");
  theme.add(new Option("Match my idea","auto"));
  for(const [key,name] of Object.entries(themes)) theme.add(new Option(name,key));
  accent.type="color"; accent.id="accent"; accent.value="#185c49";
  ref.type="file"; ref.accept="image/png,image/jpeg";
  const status=el("span","small soft","Using theme colors");
  status.setAttribute("role","status");
  let custom=false;
  const defaults={garden:"#185c49",midnight:"#9de1ca",editorial:"#923d24",signal:"#224fa5"};
  const refresh=()=>{
    if(custom) return;
    const idea=$("idea")?.value||"",type=$("template")?.value;
    const auto=/\b(dark|night)\b/i.test(idea)?"midnight":/\b(blog|editorial|portfolio|bakery)\b/i.test(idea)?"editorial":
      ["dashboard","fullstack"].includes(type)?"signal":"garden";
    const key=theme.value==="auto"?auto:theme.value;
    accent.value=defaults[key];
    status.textContent=themes[key]+" · "+accent.value;
  };
  theme.onchange=refresh;
  const pick=color=>{
    custom=!!color;
    accent.value=color||"#185c49";
    status.textContent=color;
    refresh();
  };
  accent.oninput=()=>pick(accent.value);
  ref.onchange=async()=>{
    const file=ref.files[0];
    if(!file) return;
    ref.disabled=true;
    status.textContent="Sampling…";
    try {
      if(file.size>8000000 || !["image/png","image/jpeg"].includes(file.type)) throw Error();
      const bitmap=await createImageBitmap(file,{resizeWidth:64,resizeHeight:64});
      const canvas=el("canvas");
      canvas.width=canvas.height=64;
      const ctx=canvas.getContext("2d");
      ctx.drawImage(bitmap,0,0,64,64);
      bitmap.close();
      const pixels=ctx.getImageData(0,0,64,64).data,counts=new Map();
      let best=0,color="";
      for(let i=0;i<pixels.length;i+=4){
        if(pixels[i+3]<200) continue;
        const rgb=Array.from(pixels.slice(i,i+3));
        const bin=rgb.map(v=>v>>4).join(",");
        const score=(counts.get(bin)||0)+Math.max(...rgb)-Math.min(...rgb)+1;
        counts.set(bin,score);
        if(score>best){ best=score;color="#"+rgb.map(v=>v.toString(16).padStart(2,"0")).join(""); }
      }
      if(!color) throw Error();
      pick(color);
    } catch { pick(""); status.textContent="Try another PNG or JPEG up to 8 MB."; }
    finally { ref.disabled=false; }
  };
  for(const [title,control] of [["Theme",theme],["Accent color",accent],["Reference image",ref]]){
    const label=el("label","",title);
    control.setAttribute("aria-label",title);
    label.append(control);
    choices.append(label);
  }
  const reset=button("Reset accent",()=>{ref.value="";pick("");});
  choices.append(status,reset);
  section.append(choices,el("p","small soft","Sample an accent from a PNG or JPEG. The image stays on this device."));
  return {section,refresh,value:()=>({theme:theme.value,...(custom?{accent:accent.value}:{})})};
}

async function connections(){
  const token=drawer={kind:"connections"};
  const box=el("div","bench"),note=el("div","reply","Looking for tools…");
  note.setAttribute("role","status");
  showDrawer("Connect tools",[],[box,note]);
  try {
    const {ok,data,text}=await post("onboarding",{verb:"inspect"});
    if(drawer!==token) return;
    if(!ok) throw Error(text);
    note.textContent="";
    box.append(el("p","soft","1. Install Git, uv and beads. Add Node for web apps. "+
      (data.mac?"Install commands use Homebrew.":"Install commands use apt, npm or pipx in Ubuntu on WSL.")),
      el("p","soft","2. Sign in to Claude for planning. Your project settings determine which tools you need. Detected tools may still need sign-in. Gemini is never launched here."));
    for(const [tool,info] of Object.entries(data.tools)){
      const row=el("div","pairing");
      row.append(el("strong","",({bd:"Beads",gh:"GitHub",node:"Node",git:"Git",claude:"Claude",codex:"Codex"})[tool]||tool),
        el("span","small soft",(info.required?"Required · ":"")+(info.found?"Detected":"Missing")));
      const cmd=info.found?info.login:info.install;
      if(cmd) row.append(button(info.found?"Sign in":"Install",async()=>{
        if(!confirm("Run this command in Terminal?\n\n"+cmd)) return;
        try {
          const out=await post("onboarding",{verb:info.found?"login":"install",tool,confirm:true});
          note.textContent=out.text;
        }catch(e){note.textContent=e.message;}
      }));
      box.append(row);
    }
    box.append(button("Refresh tools",connections));
    if(data.desktop) box.append(el("p","small soft","Signed updates in your Forge updates folder apply automatically at launch."));
    if(workspaceMode.value==="developer" && Object.keys(data.routes).length)
      box.append(details("Task models · coder → reviewer",Object.entries(data.routes).map(([k,v])=>k+" · "+v).join("\n")));
  }catch(e){ note.textContent=e.message; }
}
$("connect").onclick=connections;
$("terminal").onclick=async()=>{
  if(!confirm("Open Terminal in the current project folder?")) return;
  const out=await post("onboarding",{verb:"terminal",confirm:true,project:last.key||KEY});
  if(!out.ok) alert(out.text);
};
