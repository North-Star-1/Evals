const colors=["#ffbd59","#79d6c6"];
export const label = name => ({qwen:"Qwen",neutrino:"Neutrino",shared:"Workspace",
  protocol:"Protocol tests",frontend:"Interface tests",adapter:"Adapter parity",sweep:"Layer sweep",
  worker:"Worker parity",heldout:"Held-out study","worker+heldout":"Worker + held-out study"})[name] ?? name;
export function node(tag,text="",cls=""){
  const el=document.createElement(tag);
  el.textContent=text;
  el.className=cls;
  return el;
}
export function action(text,handler,cls="btn secondary small"){
  const b=node("button",text,cls);
  b.type="button";
  b.onclick=handler;
  return b;
}
export function number(x){
  return !Number.isFinite(x)?"—":x===0?"0":Math.abs(x)<0.0001?x.toExponential(3):String(+x.toPrecision(5));
}
const signed=x=> (x>0?"+":"")+number(x);
const svg=(tag,attrs)=>{
  const el=document.createElementNS("http://www.w3.org/2000/svg",tag);
  for(const [key,value] of Object.entries(attrs)) el.setAttribute(key,String(value));
  return el;
};
export function pairsById(sets){
  const pairs=new Map();
  sets.forEach(({pairs:rows},i)=>rows.forEach(row=>{
    if(!pairs.has(row.item_id)) pairs.set(row.item_id,{id:row.item_id,concept:row.foil_token.trim()+" → "+row.target_token.trim(),values:[]});
    pairs.get(row.item_id).values[i]={...row,effect:row.patched-row.random_control};
  }));
  return Array.from(pairs.values()).sort((a,b)=>a.id.localeCompare(b.id));
}
function table(head,rows){
  const wrap=node("div","","v-table");
  const t=node("table");
  const header=t.createTHead().insertRow();
  for(const value of head) header.append(node("th",value));
  const body=t.createTBody();
  for(const row of rows){
    const tr=body.insertRow();
    for(const x of row) tr.insertCell().textContent=x;
  }
  wrap.append(t);
  return wrap;
}
function plot(values,max){
  const chart=svg("svg",{viewBox:"0 0 300 32",preserveAspectRatio:"none","aria-hidden":true});
  chart.append(svg("path",{d:"M1 16H299 M150 0V32",stroke:"#494946"}));
  values.forEach((v,i)=>{
    const x=150+144*v.effect/max, y=values.length===1?16:9+i*14;
    chart.append(svg("path",{d:"M150 "+y+"H"+x,stroke:colors[i],"stroke-width":3}),
      svg("circle",{cx:x,cy:y,r:4,fill:colors[i]}));
  });
  return chart;
}
function details(title,rows){
  const d=node("details");
  d.append(node("summary",title),rows);
  return d;
}

function comparison(sets){
  const box=node("section","","v-block");
  box.append(node("div","Semantic validation   /   Layer 8","v-overline"),node("h2","Did the patch favor the donor answer?"),
    node("p","Each dot shows the patch minus its matched control in logit margin. Right of zero favors the donor. Left favors the recipient. Select a pair to see all five scores."));
  const summaries=node("div","","v-summaries");
  for(const {model,summary} of sets){
    const s=summary.held_out;
    const item=node("article");
    item.append(node("h3",label(model)+" · "+s.direction),node("strong",signed(s.mean_matched_margin_nats)+" nats"),
      node("p","97.5% interval   "+s.adjusted_interval_97_5.map(number).join(" to ")),
      node("p",s.flips_to_donor+" of "+s.eligible_to_flip+" eligible predictions flipped · "+s.clean_and_changed_correct+" of 30 correct on both original prompts"),
      node("small",s.positive_groups+" positive · "+s.near_zero_groups+" near zero · "+s.negative_groups+" negative"));
    summaries.append(item);
  }
  const pairs=pairsById(sets);
  const max=Math.max(...pairs.flatMap(p=>p.values.map(v=>Math.abs(v.effect))),0.001);
  const split=node("div","","v-contrast");
  const pane=node("div");
  const controls=node("div","","v-line");
  const order=node("select");
  order.setAttribute("aria-label","Sort semantic comparisons");
  order.add(new Option("Pair order","id"));
  order.add(new Option("Largest absolute effect","size"));
  const list=node("div","","v-pair-list");
  const readout=node("div","","v-readout");
  readout.setAttribute("aria-live","polite");
  controls.append(order,node("small","−"+number(max)+"   /   0   /   +"+number(max)));
  pane.append(controls,list);
  split.append(pane,readout);
  function select(p){
    for(const b of list.children) b.setAttribute("aria-pressed",String(b.dataset.id===p.id));
    const row=p.values[0];
    readout.replaceChildren(node("span",p.id,"v-overline"),node("h3",p.concept),
      node("p","Donor · "+row.patch_prompt+row.target_token),
      node("p","Recipient · "+row.prompt+row.foil_token),
      node("p","Scores compare “"+row.target_token.trim()+"” against “"+row.foil_token.trim()+"” in nats."));
    const labels=["Condition",...sets.map(x=>label(x.model))];
    readout.append(table(labels,["clean","changed","sham","patched","random_control","effect"].map(k=>[
      ({clean:"Donor",changed:"Recipient",sham:"Sham",patched:"Patched",random_control:"Matched control",effect:"Net effect"})[k],
      ...p.values.map(v=>signed(v[k]))])));
    for(const [i,v] of p.values.entries()){
      readout.append(node("p",label(sets[i].model)+" · "+(v.changed<0&&v.patched>0?"Prediction flipped to the donor.":v.changed>=0?"The recipient already tied or favored the donor.":"The donor did not take the lead.")+
        " Control position "+v.control_position+(v.control_position<v.position?" was in the shared prefix.":".")));
    }
  }
  function draw(){
    const rows=[...pairs];
    const strength=p=>Math.max(...p.values.map(v=>Math.abs(v.effect)));
    if(order.value==="size") rows.sort((a,b)=>strength(b)-strength(a));
    list.replaceChildren();
    for(const p of rows){
      const b=action("",()=>select(p),"v-pair");
      b.dataset.id=p.id;
      const values=node("span");
      p.values.forEach((v,i)=>values.append(node("span",signed(v.effect),"v-value v-c"+i)));
      b.append(node("span",p.concept),plot(p.values,max),values);
      list.append(b);
    }
    select(rows[0]);
  }
  order.onchange=draw;
  draw();
  box.append(summaries,split,node("p","Scope · 30 fixed English antonym pairs using one template. Shared-prefix controls can be weak comparators. These findings apply to this study."));
  return box;
}

export function sweepCells(arms){
  return arms.filter(a=>a.name?.startsWith("sweep_")||["patched","output_state_restoration"].includes(a.name))
    .map(a=>({layer:a.settings.layer,pos:a.settings.position,delta:a.evals.prob_diff,arm:a}))
    .sort((a,b)=>a.layer-b.layer||a.pos-b.pos);
}
function mapView(cells,show){
  const section=node("div","","v-map");
  section.append(node("h3","Where did the prediction change?"),
    node("p","Each cell is one residual patch. Amber raises the probability of “ green”. Teal lowers it. Brighter cells have larger absolute effects."));
  const grid=node("div","","v-grid");
  const tip=node("div","","v-readout");
  const max=Math.max(...cells.map(c=>Math.abs(c.delta)),1e-15);
  const heads=node("div","","v-layer");
  heads.append(node("small","Layer"));
  for(const [i,t] of ["The","color","of","snow","is"].entries()) heads.append(node("small",i+" "+t));
  grid.append(heads);
  let row;
  function pick(c){
    for(const b of grid.querySelectorAll("button")) b.setAttribute("aria-pressed",String(b.dataset.name===c.arm.name));
    const a=c.arm;
    tip.replaceChildren(node("span","Layer "+c.layer+"   /   Token "+c.pos,"v-overline"),
      node("h3",signed(c.delta)+" probability"),
      node("p","Original   "+number(a.evals.baseline_prob)),
      node("p","Patched   "+number(a.evals.intervened_prob)),
      node("p","Rank   "+a.evals.baseline_rank+" → "+a.evals.intervened_rank),
      node("p",a.name==="output_state_restoration"?"Final output restoration is a control. It cannot localize an internal mechanism.":"An exploratory site measurement on one prompt pair."));
    show(a);
  }
  for(const c of cells){
    if(!row||row.dataset.layer!==String(c.layer)){
      row=node("div","","v-layer");row.dataset.layer=c.layer;
      row.append(node("small",String(c.layer)));grid.append(row);
    }
    const text="Layer "+c.layer+", token "+c.pos+", change "+signed(c.delta);
    const b=action("",()=>pick(c),"v-cell");
    b.dataset.name=c.arm.name;b.title=text;b.setAttribute("aria-label",text);
    const img=svg("svg",{width:"100%",height:"100%","aria-hidden":true});
    img.append(svg("rect",{width:"100%",height:"100%",fill:c.delta===0?"#555":colors[Number(c.delta<0)],opacity:0.15+0.85*Math.sqrt(Math.abs(c.delta)/max)}));
    b.append(img);row.append(b);
  }
  const layout=node("div","","v-contrast");layout.append(grid,tip);
  section.append(layout,node("small","Square-root intensity · Largest absolute change "+number(max)));
  pick(cells.reduce((a,b)=>Math.abs(a.delta)>=Math.abs(b.delta)?a:b));
  return section;
}
function measurements(step){
  const {arms,tokens}=step.result;
  const view=node("div");
  if(!arms?.length) return view;
  const select=node("select");
  select.setAttribute("aria-label","Measurement to inspect");
  const detail=node("div");
  for(const [i,a] of arms.entries()){
    select.add(new Option(a.name?.replaceAll("_"," ")??a.item+" · "+a.arm+" · "+a.run.slice(0,8),String(i)));
  }
  const rows=node("div","","v-pair-list");
  const changes=arms.map(a=>[(a.evals||a.worker).prob_diff,a.reference.prob_diff]);
  if(changes.every(pair=>pair.every(Number.isFinite))){
    const limit=Math.max(...changes.flat().map(Math.abs))||1;
    view.append(node("h3","Change in target probability"),
      node("p","Amber shows EVALS above PyTorch in teal. Aligned dots indicate agreement at this scale. Select a row to inspect exact differences."),
      node("small","−"+number(limit)+"   /   0   /   +"+number(limit)),rows);
    changes.forEach((pair,i)=>{
      const b=action("",()=>show(arms[i]),"v-pair");
      const title=select.options[i].text;
      b.setAttribute("aria-label",title+", EVALS "+signed(pair[0])+", PyTorch "+signed(pair[1]));
      b.append(node("span",title),plot(pair.map(effect=>({effect})),limit),node("span",signed(pair[0]),"v-value"));
      rows.append(b);
    });
  }
  function show(a){
    select.value=String(arms.indexOf(a));
    Array.from(rows.children).forEach((b,i)=>b.setAttribute("aria-pressed",String(i===select.selectedIndex)));
    const actual=a.evals||a.worker;
    detail.replaceChildren(node("p","Largest absolute logit error   "+number(a.max_logit_error)+
      (a.mismatch?.length||a.mismatches?.length?" · Mismatch":"")),
      table(["Metric","EVALS","PyTorch","Difference"],Object.keys(a.reference).map(k=>[
        k.replaceAll("_"," "),number(actual[k]),number(a.reference[k]),signed(actual[k]-a.reference[k])
      ])));
  }
  select.onchange=()=>show(arms[Number(select.value)]);
  const cells=sweepCells(arms);
  if(step.suite==="sweep" && cells.length && step.status==="passed") view.append(mapView(cells,show));
  else show(arms.find(a=>a.mismatch?.length||a.mismatches?.length)||arms[0]);
  if(tokens?.length) view.append(details("Token boundaries · ␠ marks a space",table(["Text","Token IDs","Decision","Probability"],tokens.map(t=>[
    t.text.replaceAll(" ","␠")||"(empty)",t.ids.join(", ")||"—",t.accepted?"Accepted":"Rejected",number(t.probability)
  ]))));
  view.append(node("h3","Inspect a measurement"),select,detail);
  return view;
}
export function renderReport(job){
  const result=node("div");
  const complete=job.steps.filter(s=>s.status==="passed"&&s.result?.summary?.held_out&&s.result?.pairs?.length===30);
  if(complete.length) result.append(comparison(complete.map(s=>({model:s.model,...s.result}))));
  const steps=job.steps.filter(s=>s.result?.arms?.length);
  if(steps.length){
    const section=node("section","","v-block");
    section.append(node("div","Numerical agreement","v-overline"),node("h2","EVALS and independent PyTorch"),
      node("p","The numerical check tests implementation accuracy. A pass makes no claim about the direction of the semantic effect."));
    const tabs=node("div","","v-tabs"), panel=node("div");
    function open(step){
      [...tabs.children].forEach((b,i)=>b.setAttribute("aria-pressed",String(steps[i]===step)));
      panel.replaceChildren(measurements(step));
    }
    for(const s of steps){
      tabs.append(action(label(s.model)+" · "+label(s.suite)+" · "+s.result.arms.length+" arms · "+s.status,()=>open(s),"v-tab"));
    }
    open(steps.find(s=>s.status==="failed")||steps[0]);
    section.append(tabs,panel);result.append(section);
  }
  for(const s of job.steps.filter(x=>x.model==="shared"&&x.result)){
    if(s.result.cases?.length){
      const count=status=>s.result.cases.filter(t=>t.status===status).length;
      result.append(details("Protocol tests · "+count("passed")+" passed · "+count("skipped")+" skipped · "+(count("failure")+count("error"))+" failed",
        table(["Test","Outcome"],s.result.cases.map(t=>[t.name,t.status]))));
    }
    if(s.result.counts?.length) result.append(node("p",s.result.counts.join("   ")));
  }
  return result;
}
