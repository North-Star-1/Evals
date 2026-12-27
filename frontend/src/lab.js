const $ = id => document.getElementById(id);
const field = key => $("forensics-" + key);
const el = (tag, text = "", cls = "") => {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  return node;
};
const graphic = (tag, attrs, text = "") => {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name,value] of Object.entries(attrs)) node.setAttribute(name,String(value));
  node.textContent = text;
  return node;
};
export const visibleToken = value => value?.replaceAll(" ","␠").replaceAll("\n","↵").replaceAll("\t","⇥") || "…";
export const number = n => !Number.isFinite(n) ? "Unavailable" : n === 0 ? "0" :
  Math.abs(n) < 0.0001 ? n.toExponential(4) : String(+n.toPrecision(5));
const signed = n => (n > 0 ? "+" : "") + number(n);
// Recompute from measurements for historical records with the old counterexample flag.
export function hypothesisStatus(pair,direction,tolerance) {
  if (pair.control_passed !== true || !Number.isFinite(pair.effect) ||
      !Number.isFinite(tolerance) || tolerance < 0 ||
      !["increase","decrease","no_change"].includes(direction)) return "invalid";
  const inside = Math.abs(pair.effect) <= tolerance;
  if (direction === "no_change") return inside ? "supported" : "contradicted";
  if (inside) return "inconclusive";
  return (pair.effect > 0) === (direction === "increase") ? "supported" : "contradicted";
}

export function verdict(pair,tolerance) {
  if (pair.control_passed === false) return "Sham failed · exclude this comparison";
  if (pair.control_passed !== true || !Number.isFinite(pair.effect)) return "Insufficient evidence";
  if (pair.effect === 0) return "No measured change";
  const direction = pair.effect > 0 ? "Increase" : "Decrease";
  return direction + (Math.abs(pair.effect) <= tolerance ? " within tolerance" : " beyond tolerance");
}

function circuit(layer,from,to,patch) {
  const svg = graphic("svg",{viewBox:"0 0 460 148",role:"img","aria-label":
    (patch ? "Patch donor position " + from + " into" : "Ablate") + " recipient position " + to + " at layer " + layer});
  const label = (x,y,text) => svg.append(graphic("text",{x,y,"text-anchor":"middle"},text));
  const line = (d,cls) => svg.append(graphic("path",{d,class:cls,fill:"none"}));
  for (let i=-2;i<=2;i++) {
    const y = 98 + i*15;
    line("M46 "+y+" C114 "+y+" 134 98 224 98 S340 "+y+" 410 "+y, i ? "wire" : "signal");
    for (const x of [46,410]) svg.append(graphic("circle",{cx:x,cy:y,r:3.5,class:i?"port":"hot"}));
  }
  label(46,33,"Input");
  label(410,33,"Score");
  label(230,17,patch ? "Donor · " + from : "Remove signal");
  line("M230 28 V76 M223 69 L230 76 L237 69","signal");
  svg.append(graphic("circle",{cx:230,cy:98,r:15,class:"ring"}),graphic("circle",{cx:230,cy:98,r:6,class:"hot"}));
  label(230,139,"Layer "+layer+" · Position "+to);
  return svg;
}

export function mountLab(targets) {
  const shared = [["capture-form","lab-input"],["capabilities-form","lab-access"]].map(([key,id]) => {
    const node = field(key), anchor = document.createComment(key);
    node.before(anchor);
    return {node,anchor,id};
  });
  function refresh() {
    const model = targets().find(t=>t.target_id === field("target").value);
    const layers = model?.runtime_profile?.architecture?.layers;
    const patch = field("kind").value === "patch";
    const token = field("score-token").value;
    const direction = $("control-direction").value;
    $("lab-model").textContent = model?.model_id || "Select a model under permissions";
    $("lab-question").textContent = "Will " + (patch ? "patching" : "ablation") +
      (direction === "no_change" ? " preserve" : " " + direction) + " the probability of “" + visibleToken(token) + "”?";
    const first = key => field(key).value.split(",")[0].trim().slice(0,6) || "?";
    $("lab-circuit").replaceChildren(circuit(first("layers"), first("donor-tokens"), first("tokens"),patch));
    $("token-proof").textContent = token ? "Prompt ending   " + visibleToken(field("prompt").value.slice(-23)) + "│" + visibleToken(token) + "   ·   ␠ means space" : "Enter the exact next token, including any space.";
    $("add-space").hidden = !token || /^\s/.test(token) || /\s$/.test(field("prompt").value);
    for (const key of ["donor","donor-tokens"]) field(key).parentElement.hidden = !patch;
    const strip = $("lab-layers");
    if (strip.dataset.count !== String(layers)) {
      strip.dataset.count = String(layers);
      strip.replaceChildren();
      if (Number.isInteger(layers) && layers > 0 && layers <= 256) {
        strip.append(el("p","Select a single layer · diagram shows the first site","hint"));
        for (let i=0;i<layers;i++) {
          const b = el("button",String(i));
          b.type = "button";
          b.setAttribute("aria-label","Layer "+i);
          b.onclick = () => {
            field("layers").value = String(i);
            field("layers").dispatchEvent(new Event("input",{bubbles:true}));
          };
          strip.append(b);
        }
      }
    }
    for (const b of strip.querySelectorAll("button")) b.setAttribute("aria-pressed",String(field("layers").value.split(",").map(v=>v.trim()).includes(b.textContent)));
  }
  field("kind").addEventListener("change",()=>{ field("kind").dataset.edited="1"; });
  $("add-space").onclick = () => {
    const input=field("score-token");
    input.value=" "+input.value;
    input.dispatchEvent(new Event("input",{bubbles:true}));
    input.focus();
  };
  $("next-test").onclick = () => document.querySelector('#workflow [data-step="test"]').click();
  for (const event of ["input","change"]) $("hypothesis").addEventListener(event,refresh);
  new MutationObserver(()=>{if (!$("hypothesis").hidden) refresh();}).observe(field("status"),{childList:true});
  return {route(test,results) {
    $("hypothesis").hidden = !test;
    $("investigations").classList.toggle("evidence-only",results);
    $("inspect-only").hidden = test;
    $("site-title").textContent = test ? "Recipient and patch site" : "Capture activation summaries";
    for (const {node,anchor,id} of shared) {
      if (test) $(id).append(node);
      else if (node.previousSibling !== anchor) anchor.after(node);
    }
    if (test) { refresh(); if (!field("target").value) $("lab-access").parentElement.open = true; }
    const step = test ? "test" : results ? "evidence" : location.hash === "#forensics" ? "inspect" : null;
    if (!step && location.hash === "#investigations" && $("workflow").querySelector('[aria-current="step"]')?.dataset.step === "evidence") {
      $("workflow").querySelector('[aria-current="step"]').removeAttribute("aria-current");
      $("workflow").querySelector('[data-step="design"]').setAttribute("aria-current","step");
      $("step-hint").textContent = "Edit the selected plan or open a saved investigation.";
    }
    if (step) {
      for (const b of $("workflow").querySelectorAll("button")) {
        if (b.dataset.step === step) b.setAttribute("aria-current","step");
        else b.removeAttribute("aria-current");
      }
      $("step-hint").classList.remove("guided");
      $("step-hint").textContent = test ? "Choose a layer and a target token. Compare the original prediction with a control and your edit." :
        results ? "Read the control first. Check the size of the effect before drawing conclusions." :
        "Measure internal activity at a selected layer and token position.";
    }
  }};
}

export function renderTrial(run,pair,arms,input) {
  const view = el("section","","trial");
  const plan = run.plan, threshold = plan.absolute_tolerance, target = plan.metric.target_token;
  const labels = ["Baseline","Sham","Intervention"];
  const values = labels.map(label=>arms.find(a=>a.condition===label.toLowerCase())?.score);
  const status = hypothesisStatus(pair,plan.expected_direction,threshold);
  const header = el("div","","trial-head");
  header.append(el("div","Next-token probability   /   "+visibleToken(target),"lab-eyebrow"),
    el("h2",status[0].toUpperCase()+status.slice(1)+" · "+verdict(pair,threshold)));
  const editName = plan.intervention.kind === "patch" ? "The patch" : "The ablation";
  const ok = pair.control_passed === true && Number.isFinite(pair.effect);
  if (ok) header.append(el("p",editName +
    " changed the score by " + signed(pair.effect) + ". An increase or decrease must exceed " + number(threshold) +
    " in magnitude. " + ({
      supported:"This pair meets the planned criterion.",
      contradicted:"This pair contradicts the planned criterion.",
      inconclusive:"The change is too small to decide either way.",
      invalid:"Check the measurement and control."
    })[status]));
  if (input.prompt && !/\s$/.test(input.prompt) && /^\p{L}/u.test(target)) {
    header.append(el("p","Check spacing · The scored continuation joins directly to the prompt as “" + input.prompt.slice(-30) + target + "”. If you meant a new word, edit the plan and include a leading space.","token-alert"));
  }
  const plot = el("div","","trial-plot");
  const toggle = el("button","Show full scale","btn secondary small");
  toggle.type = "button";
  const chart = el("div");
  function draw(full) {
    const peak = Math.max(0,...values.filter(Number.isFinite));
    const max = full || !peak ? 1 : Math.min(1,peak*1.16);
    const svg = graphic("svg",{viewBox:"0 0 560 194",role:"img","aria-label":labels.map((l,i)=>l+" "+number(values[i])).join(", ")});
    for (let i=0;i<=4;i++) {
      const x=115+i*75;
      svg.append(graphic("path",{d:"M"+x+" 18v135",class:"grid-line"}));
      if (i%2===0) svg.append(graphic("text",{x,y:178,"text-anchor":"middle"},number(max*i/4)));
    }
    labels.forEach((label,i)=>{
      const y=40+i*46,v=values[i];
      svg.append(graphic("text",{x:0,y:y+4},label),graphic("text",{x:555,y:y+4,"text-anchor":"end"},number(v)));
      if (!Number.isFinite(v)) return;
      const x=115+300*v/max;
      svg.append(graphic("path",{d:"M115 "+y+" H"+x,class:i===2?"line-edit":"line-control"}),
        graphic("circle",{cx:x,cy:y,r:6,class:i===2?"hot":"port"}));
    });
    chart.replaceChildren(svg);
    toggle.textContent = full ? "Zoom to values" : "Show full scale";
    toggle.onclick = ()=>draw(!full);
  }
  draw(false);
  plot.append(el("h3","Probability by condition"),chart,toggle);
  const context = el("div","","trial-context");
  const alignment=input.token_alignment;
  context.append(el("h3","Intervention path"),circuit(plan.intervention.layer,alignment.donor_token_index,alignment.recipient_token_index,plan.intervention.kind==="patch"));
  const tokens=arms.find(a=>a.condition==="baseline")?.output?.selected_tokens;
  if (tokens) context.append(el("p",Object.entries(tokens).filter(([,t])=>t.text).map(([key,t])=>key+" “"+visibleToken(t.text)+"”").join("   ·   ")));
  context.append(el("p","Schematic · Nodes show the selected site and signal path, not measured neurons.","hint"));
  const footer = el("div","","trial-foot");
  for (const [key,value] of [["Control",pair.control_passed==null?"Unavailable":pair.control_passed?"Passed":"Failed"],["Sham − baseline",signed(pair.sham_effect)],["Edit − baseline",signed(pair.effect)],["Expected",plan.expected_direction.replaceAll("_"," ")]]) {
    const item=el("div");
    item.append(el("span",key),el("strong",value));
    footer.append(item);
  }
  view.append(header,plot,context,footer);
  const baseline = arms.find(a=>a.condition==="baseline");
  for (const [key,stats] of Object.entries(baseline?.activation_summaries ?? {})) {
    if (!stats || ![stats.min,stats.max,stats.mean].every(Number.isFinite)) continue;
    const range = el("div","","activation-range");
    range.append(el("h3","Baseline activation · " + key + " · " + stats.element_count + " values"));
    const low = Math.min(stats.min,0), high = Math.max(stats.max,0);
    const x = v => high === low ? 300 : 30 + 540*(v-low)/(high-low);
    const graph = graphic("svg",{viewBox:"0 0 600 42","aria-hidden":"true"});
    graph.append(graphic("path",{d:"M30 21H570",class:"wire"}),
      graphic("path",{d:"M"+x(0)+" 3v36",class:"grid-line"}),
      graphic("path",{d:"M"+x(stats.min)+" 21H"+x(stats.max),class:"line-control"}),
      graphic("circle",{cx:x(stats.mean),cy:21,r:7,class:"hot"}));
    range.append(graph,el("p","Minimum "+number(stats.min)+"   ·   Mean (amber) "+number(stats.mean)+"   ·   Maximum "+number(stats.max)));
    view.append(range);
  }
  return view;
}

export function activationDistribution(summaries,histograms) {
  const entries = Object.entries(histograms ?? {}).filter(([key,bins]) =>
    summaries?.[key] && Array.isArray(bins) && bins.length && bins.every(v=>Number.isInteger(v) && v>=0)
    && bins.reduce((a,b)=>a+b,0) === summaries[key].element_count);
  if (!entries.length) return null;
  const section=el("section","","distribution");
  const select=el("select");
  select.setAttribute("aria-label","Captured layer");
  entries.forEach(([key],i)=>select.add(new Option(key,String(i))));
  const bars=el("div","","distribution-bars");
  const readout=el("output");
  const caption=el("p","","hint");
  function plot() {
    const [key,bins]=entries[select.selectedIndex];
    const stats=summaries[key];
    const peak=Math.max(...bins);
    const width=(stats.max-stats.min)/bins.length;
    caption.textContent = stats.element_count+" activation values across selected positions. Each bar counts values in one range. Select a bar to read its count.";
    bars.replaceChildren();
    const buttons=bins.map((count,i)=>{
      const b=el("button");
      b.type="button";
      const low=stats.min+i*width, high=i===bins.length-1?stats.max:low+width;
      const text=number(low)+" to "+number(high)+" · "+count+" values ("+number(100*count/stats.element_count)+"%)";
      b.setAttribute("aria-label",text);
      const svg=graphic("svg",{viewBox:"0 0 12 100",preserveAspectRatio:"none","aria-hidden":"true"});
      const height=100*count/peak;
      svg.append(graphic("rect",{x:0,y:100-height,width:12,height,fill:high<=0?"#93cfcb":"#ffc454"}));
      b.append(svg);
      b.onclick=b.onfocus=b.onpointerenter=()=>{
        readout.textContent=text;
        for (const item of bars.children) item.setAttribute("aria-pressed",String(item===b));
      };
      bars.append(b);
      return b;
    });
    buttons[bins.indexOf(peak)].click();
    axis.replaceChildren(el("span",number(stats.min)),el("span","Activation value"),el("span",number(stats.max)));
  }
  const axis=el("div","","distribution-axis");
  section.append(el("h3","Activation distribution"),select,caption,bars,axis,readout);
  select.onchange=plot;
  plot();
  return section;
}
