// Each drawer owns its responses. Late replies never replace a different tool.
async function bench(verb,body={}) {
  const out=await post("workbench",{verb,project:last?.key||KEY,...body});
  if(!out.ok) throw new Error(out.text || "Could not complete this action.");
  return out.data;
}
async function loadPicture(target,version,size,project=last.key||KEY) {
  try {
    const {png}=await bench("image",{project,version,size});
    const image=el("img");
    image.alt="";
    image.src="data:image/png;base64,"+png;
    target.replaceChildren(image);
  } catch { if(target.classList.contains("shot")) target.textContent="Capture unavailable"; }
}
function button(text,fn,kind=""){
  const b=el("button",kind,text);
  b.type="button";
  b.onclick=fn;
  return b;
}
function details(title,body){
  const block=el("details");
  block.append(el("summary","",title),el("pre","",body));
  return block;
}
function openBench(which){
  const titles={memory:"Project memory",code:"Project code",health:"Project health",history:"Version history",publish:"Publish and share"};
  const token={kind:which};
  drawer=token;
  const box=el("div","bench");
  const note=el("div","reply");
  note.setAttribute("role","status");
  showDrawer(titles[which],[el("span","",last.project)],[box,note]);
  let busy=false;
  async function run(fn,msg="Loading…"){
    if(busy) return;
    busy=true;
    box.inert=true;
    note.className="reply";
    note.textContent=msg;
    try {
      const reply=await fn();
      note.textContent=reply||"";
    } catch(e){ note.className="reply bad"; note.textContent=e.message; }
    finally { box.inert=false; busy=false; }
  }
  function memory(data){
    box.replaceChildren(el("p","soft","Saved locally for this project. These notes go to planning, edit and task models. Leave out secrets."));
    const fields={};
    for(const [key,title] of Object.entries({preferences:"Preferences",decisions:"Architecture and decisions",features:"Working features",debt:"Technical debt and known issues"})){
      const label=el("label","",title);
      const field=fields[key]=el("textarea");
      field.value=data.notes[key]||"";
      field.maxLength=1200;
      field.rows=3;
      label.append(field);
      box.append(label);
    }
    box.append(button("Save notes",()=>run(async()=>{
      const notes=Object.fromEntries(Object.entries(fields).map(([k,v])=>[k,v.value]));
      data=await bench("remember",{notes,version:data.version});
      return "Saved for future sessions.";
    },"Saving…"),"primary"));
    if(data.verified) box.append(el("p","small good","Project checks passed on "+data.verified.slice(0,8)+"."));
    if(data.review?.summary) box.append(details("Last merged review",data.review.summary));
    if(data.brief) box.append(details("Original brief",data.brief));
    for(const [name,items] of [["Files and folders",data.structure],["Dependencies",data.dependencies],["Recent changes",data.commits],["Lessons from reviews",data.lessons]]){
      box.append(details(name,items.join("\n")||"Nothing recorded yet."));
    }
  }
  function code(data){
    box.append(el("p","soft","Tracked source files · read only"));
    const pick=el("select");
    pick.setAttribute("aria-label","Source file");
    for(const file of data.files) pick.add(new Option(file,file));
    const content=el("pre");
    async function display(){ content.textContent=(await bench("file",{file:pick.value})).text; }
    pick.onchange=()=>run(display);
    if(!data.files.length){ box.append("No source files found."); return; }
    box.append(pick,content);
    return display();
  }
  function health(data){
    const report=data.health;
    const cards=el("div","report");
    const row=(title,passed)=>{
      const line=el("div");
      line.append(el("span","",title),el("b",passed===undefined?"soft":passed?"good":"failed",
        passed===undefined?"Unchecked":passed?"Passed":"Failed"));
      cards.append(line);
    };
    row("Project checks",report.passed);
    row("Desktop layout",report.desktop);
    row("Mobile layout",report.mobile);
    if(data.review?.bead){
      cards.append(details("Task review · "+data.review.bead+" · "+data.review.reviewer,
        data.review.summary||"Review recorded on the merged task."));
    } else row("Task review",undefined);
    box.replaceChildren(cards);
    if(report.at) box.append(el("span","soft small",new Date(report.at*1000).toLocaleString()+" · "+report.summary));
    box.append(el("p","soft","Runs the configured checks in this checkout. Browser checks look for page errors and horizontal overflow on the built home page. Save changes first to keep screenshots in History."));
    const fixes=[];
    for(const [size,d] of Object.entries(report.design||{})){
      if(!d.advice) continue;
      const findings=d.advice.join(" ")||"No obvious issues detected.";
      box.append(details(size+" · "+d.advice.length+" design suggestions",findings+
        "\nPotential contrast issues · "+d.contrast+"   Missing labels · "+d.unlabelled+"   Small targets · "+d.smallTargets+"   Small chart labels · "+(d.tinyLabels||0)));
      if(d.advice.length) fixes.push(size+" · "+findings);
    }
    if(fixes.length) box.append(button("Draft a design plan",()=>{
      const field=$("say");
      field.value=[field.value,"Check these design suggestions and propose fixes.",...fixes].filter(Boolean).join("\n");
      closeDrawer(); startPlanning();
    }));
    if(report.visual) box.append(el("div","reply bad",report.visual));
    if(report.log) box.append(details("Check output",report.log));
    box.append(button("Run checks",()=>run(async()=>health(await bench("check")),"Running project checks and capturing layouts…"),"primary"));
    if(data.pictures.includes(data.head)) box.append(button("See screenshots",()=>openBench("history")));
  }
  function historyView(data){
    const {head,versions,pictures,changed}=data;
    box.replaceChildren();
    if(changed.length){
      box.append(details(changed.length+" tracked files changed",changed.join("\n")),
        button("Save version",()=>{
          if(confirm("Commit the listed files locally? New files will stay untracked."))
            run(async()=>historyView(await bench("save",{head,stamp:data.stamp})),"Saving…");
        },"primary"));
    }
    box.append(button("Duplicate project",()=>{
      const name=prompt("Name the local copy of the latest commit. Unsaved changes stay here.");
      if(!name) return;
      const folder=prompt("New folder for the copy. Forge will run the copied project’s checks.","~/projects/"+name.toLowerCase().replace(/[^a-z0-9]+/g,"-"));
      if(folder) run(async()=>{
        const {key}=await bench("duplicate",{name,folder,head});
        location.href="?p="+encodeURIComponent(key);
      },"Making a local copy…");
    }));
    if(pictures.length){
      const grid=el("div","comparegrid");
      const size=el("select");
      size.setAttribute("aria-label","Screenshot size");
      size.add(new Option("Desktop captures","desktop"));
      size.add(new Option("Mobile captures","mobile"));
      const draw=()=>{
        grid.replaceChildren();
        for(const id of pictures.slice(0,2)){
          const col=el("div");
          const ver=el("select");
          ver.setAttribute("aria-label",grid.childElementCount?"Second version":"First version");
          for(const key of pictures) ver.add(new Option(key.slice(0,8),key));
          ver.value=id;
          const show=()=>{
            const figure=el("div","shot","Loading image…");
            col.replaceChildren(ver,figure);
            loadPicture(figure,ver.value,size.value);
          };
          ver.onchange=show;
          show(); grid.append(col);
        }
      };
      size.onchange=draw; draw();
      box.append(size,grid);
    } else box.append(el("p","soft","Run Health on a clean version to save screenshots for comparison."));
    for(const v of versions){
      const line=el("section","version");
      line.append(el("b","",v.title),el("span","soft small",v.id.slice(0,8)+" · "+new Date(v.date*1000).toLocaleString()));
      if(v.id===head) line.append(el("span","small good","Current"));
      else line.append(button("Restore",()=>{
        if(confirm("Restore tracked files to "+v.id.slice(0,8)+" in a new commit? Forge settings must match."))
          run(async()=>{
            historyView(await bench("restore",{version:v.id,head}));
            return "Restored locally. Restart Forge if project settings changed.";
          },"Restoring…");
      }));
      box.append(line);
    }
  }
  function publish(data){
    if(!data.remote) box.append(el("h4","","GitHub"),button("Connect private repository",()=>{
      if(confirm("Create a private GitHub repository and upload all committed history?"))
        run(async()=>{
          await bench("github",{head:data.head,confirm:"private"});
          if(drawer===token) openBench("publish");
        },"Connecting GitHub…");
    }));
    else box.append(el("p","good","Git remote connected"));
    const site=el("input");
    site.placeholder="Netlify site ID";
    site.setAttribute("aria-label",site.placeholder);
    const dest=el("select");
    dest.setAttribute("aria-label","Deployment type");
    dest.add(new Option("Shareable draft URL","draft"));
    dest.add(new Option("Production site","production"));
    const confirmBox=el("div","bench");
    site.oninput=dest.onchange=()=>confirmBox.replaceChildren();
    box.append(el("h4","","Static site · Netlify"),el("p","soft","Use an existing site and signed-in Netlify CLI. Run Health first to refresh your build. Both destinations can be public. Check the file list for private content."),site,dest,
      button("Review deployment",()=>run(async()=>{
        const opts={site:site.value.trim(),prod:dest.value==="production"};
        const {files,digest}=await bench("manifest",opts);
        const upload=button(opts.prod?"Publish to production":"Deploy and get link",()=>{
          if(!confirm("Upload "+files.length+" files to "+opts.site+" ("+dest.value+")?")) return;
          run(async()=>{
            const {url}=await bench("deploy",{...opts,digest});
            const link=el("a","",url);
            link.href=url;
            link.target="_blank";
            link.rel="noopener";
            confirmBox.replaceChildren(link,button("Copy link",()=>run(async()=>{await navigator.clipboard.writeText(url);return "Copied";})));
          },"Deploying…");
        },"primary");
        confirmBox.replaceChildren(el("pre","",files.join("\n")),upload);
      })),confirmBox);
  }
  run(async()=>{
    const data=await bench(["code","memory"].includes(which)?which:"inspect");
    if(drawer===token) await ({memory,code,health,history:historyView,publish})[which](data);
  });
}
document.querySelectorAll("[data-bench]").forEach(b=>b.onclick=()=>openBench(b.dataset.bench));
