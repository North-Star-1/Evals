import {action,label,node,renderReport} from "./validation_charts.js";

const base="/workspace/validation";
const options=[
  ["checks","Protocol and interface","Hypothesis rules, control handling and UI regressions. Runs once."],
  ["adapter","Adapter parity","13 conditions and token boundaries against PyTorch."],
  ["worker","Worker parity","45 arm comparisons through the queue, saved evidence and replay."],
  ["heldout","Held-out semantics","30 antonym pairs, five conditions per pair and an adjusted interval."],
  ["sweep","Full layer sweep","Patch every layer and token. Includes adapter parity and adds compute time."]
];
const format=iso=>new Date(iso).toLocaleString();
const active=j=>j?.status==="running";
const choice=(key,title,description,checked)=>{
  const item=node("label","","v-choice");
  const input=node("input");input.type="checkbox";input.value=key;input.checked=checked;
  const body=node("span");body.append(node("strong",title),node("small",description));
  item.append(input,body);
  return item;
};
const selected=container=>[...container.querySelectorAll("input:checked")].map(i=>i.value);

export function mountValidation(){
  const root=document.getElementById("validation"),nav=document.getElementById("validation-nav");
  let client=null,visible=false,timer,epoch=0,loaded=false,selectedId="",snapshot,reportKey="",busy=false;
  const error=node("p","","v-error");error.setAttribute("role","alert");
  const intro=node("p","Run local checks against the pinned checkpoints. Both models run sequentially. The worker uses a temporary database and leaves your investigations untouched.","v-intro");
  const setup=node("details","","v-setup");setup.open=true;
  const title=node("summary","Configure a validation run");
  const models=node("div","","v-models"),suites=node("div","","v-suites");
  const run=action("Run selected tests",start,"btn primary");
  const schedule=node("div","","v-line");
  const cost=node("small");
  schedule.append(cost,run);
  const selectAll=action("All checks",()=>{
    for(const c of suites.querySelectorAll("input")) c.checked=true;
    update();
  });
  const hdr=node("div","","v-line");hdr.append(node("h3","Checks"),selectAll);
  const note=node("p","","v-note");
  setup.append(title,node("h3","Checkpoints"),models,hdr,suites,note,schedule);
  const head=node("div","","v-line v-history");
  const history=node("select");history.setAttribute("aria-label","Saved validation runs");
  const refresh=action("Refresh",()=>poll());
  const cancel=action("Stop run",stop);
  const save=action("Save JSON",download);
  const tools=node("div","","v-tabs");tools.append(refresh,save,cancel);
  head.append(history,tools);
  const progress=node("section","","v-progress"),charts=node("div");
  const signedOut=node("p","Open EVALS with the desktop launcher and use the local developer session for validation.");
  const body=node("div");body.append(intro,setup,head,progress,charts);
  root.append(signedOut,error,body);
  for(const [key,name,hint] of options) suites.append(choice(key,name,hint,key!=="sweep"));
  setup.onchange=update;
  function update(){
    const families=selected(models),checks=selected(suites);
    const missing=[];
    for(const name of families){
      const env=snapshot?.models[name];
      if(!env) continue;
      if(checks.some(x=>x!=="checks")&&!env.python) missing.push(label(name)+" Python environment");
      if(checks.some(x=>["adapter","sweep"].includes(x))&&!env.adapter) missing.push(label(name)+" adapter files");
      if(checks.some(x=>["worker","heldout"].includes(x))&&!env.worker) missing.push(label(name)+" worker cache or dependencies");
    }
    note.textContent=missing.length?"Missing locally · "+missing.join(" / "):
      checks.includes("sweep")?"A sweep includes adapter parity. Free GPU memory before running Neutrino.":
      "File presence is checked here. Checkpoint digests and hardware are verified during execution.";
    cost.textContent=checks.length===1&&checks[0]==="checks"?"Shared tests only":families.map(label).join(" → ")+(checks.includes("heldout")?" · "+families.length*30+" pairs":"");
    const running=snapshot?.jobs.some(active);
    run.disabled=busy||!loaded||!families.length||!checks.length||!!running||missing.length>0;
    run.textContent=busy?"Submitting…":running?"Validation running":"Run selected tests";
  }
  async function start(){
    if(run.disabled||!client) return;
    const gen=++epoch, submitting=client;clearTimeout(timer);
    busy=true;update();error.textContent="";
    try{
      const j=await client.post(base,{models:selected(models),suites:selected(suites)});
      if(gen!==epoch) return;
      selectedId=j.id;setup.open=false;reportKey="";charts.replaceChildren();
    }catch(e){if(gen===epoch) error.textContent=e.message;}
    finally{
      if(client===submitting){
        busy=false;
        update();
        poll(gen===epoch);
      }
    }
  }
  async function stop(){
    const job=snapshot.jobs.find(active);
    if(!job||!window.confirm("Stop the active validation and cancel its remaining checks? Completed reports will remain available.")) return;
    cancel.disabled=true;
    try{await client.post(base+"/"+job.id+"/cancel",{});await poll();}
    catch(e){error.textContent=e.message;}
    finally{cancel.disabled=false;}
  }
  async function download(){
    if(!client||!selectedId) return;
    const id=selectedId,session=client;
    try{
      const data=await client.get(base+"/"+id);
      if(session!==client) return;
      const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
      const a=node("a");a.href=url;a.download="evals-validation-"+id+".json";a.click();
      setTimeout(()=>URL.revokeObjectURL(url),30000);
    }catch(e){error.textContent=e.message;}
  }
  function display(job){
    progress.replaceChildren();
    if(!job){
      progress.append(node("h3","No validation runs yet"),node("p","Choose checkpoints and checks above. You can leave this page while a run is active."));
      charts.replaceChildren();return;
    }
    const done=job.steps.filter(s=>["passed","failed","cancelled","interrupted"].includes(s.status)).length;
    const top=node("div","","v-line");
    top.append(node("h3",job.models.map(label).join(" + ")+" · "+job.status),node("small",done+" / "+job.steps.length+" stages finished"));
    const bar=node("progress");bar.max=job.steps.length;bar.value=done;bar.setAttribute("aria-label","Finished stages");
    progress.append(top,bar);
    if(job.error) progress.append(node("p",job.error,"v-error"));
    for(const step of job.steps){
      const row=node("div","","v-stage");
      const elapsed=step.started?Math.max(0,Math.floor((Date.parse(step.ended||new Date().toISOString())-Date.parse(step.started))/1000)):null;
      const count=step.records?step.records+" records":step.runs?step.runs+" saved runs":"";
      row.append(node("span",label(step.model)),node("strong",label(step.suite)),
        node("small",[count,elapsed!=null?elapsed+" s":""].filter(Boolean).join(" · ")),node("span",step.status,"v-"+step.status));
      progress.append(row);
      if(step.error){
        const d=node("details");d.append(node("summary",step.error+" · View details"),node("pre",step.diagnostic||"Check the local runtime and checkpoint files."));progress.append(d);
      }
    }
  }
  history.onchange=()=>{selectedId=history.value;reportKey="";charts.replaceChildren();poll();};
  async function poll(keepError=false){
    if(!client||!visible||busy) return;
    const gen=++epoch;clearTimeout(timer);
    if(!keepError) error.textContent="";
    try{
      const data=await client.get(base);
      if(gen!==epoch) return;
      snapshot=data;
      if(!loaded){
        models.replaceChildren();
        for(const [key,env] of Object.entries(data.models)) models.append(choice(key,env.model,env.device,true));
        loaded=true;setup.open=!data.jobs.length;
      }
      const job=data.jobs.find(j=>j.id===selectedId)||data.jobs[0];
      selectedId=job?.id??"";
      const choices=data.jobs.map(j=>new Option(format(j.started)+" · "+j.models.map(label).join(" + ")+" · "+j.status,j.id));
      if(document.activeElement!==history||history.options.length!==choices.length){
        history.replaceChildren(...choices);history.value=selectedId;
      }
      history.hidden=!job;save.hidden=!job||active(job);
      cancel.hidden=!active(job);
      display(job);update();
      const key=job&&job.id+job.steps.map(s=>s.status).join();
      if(job&&key!==reportKey){
        charts.replaceChildren();
        if(job.steps.some(s=>s.status==="passed"||s.status==="failed")){
          const report=await client.get(base+"/"+job.id);
          if(gen!==epoch) return;
          charts.append(renderReport(report));
        }
        reportKey=key;
      }
    }catch(e){
      if(gen===epoch)error.textContent=e.status===429?"API is busy. Retrying automatically.":e.message;
    }finally{
      if(gen===epoch&&visible&&client&&(snapshot?.jobs.some(active)||!loaded||error.textContent)) timer=setTimeout(poll,error.textContent?10000:4000);
    }
  }
  function sync(){
    clearTimeout(timer);epoch++;
    nav.hidden=!client;root.hidden=!visible;signedOut.hidden=!!client;body.hidden=!client;
    if(client&&visible) poll();
  }
  return {
    route(on){visible=on;sync();},
    session(next){
      client=next;busy=false;loaded=false;selectedId=reportKey="";snapshot=null;
      for(const item of [history,progress,charts,models,error]) item.replaceChildren();
      update();sync();
    }
  };
}
