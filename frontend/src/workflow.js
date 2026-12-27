const $ = id => document.getElementById(id);
const go = (section, field) => {
  if (location.hash !== "#" + section) {
    const saved = history.state;
    location.hash = section;
    if (section === "evidence" && saved?.investigation) history.replaceState(saved,"",location.href);
  }
  requestAnimationFrame(() => {
    if (section === "hypothesis" || (section === "evidence" && field !== "rerun-comparison")) { window.scrollTo(0,0); return; }
    $(field).scrollIntoView({block:"center"});
    if ($(field).matches("input,textarea,select,button")) $(field).focus({preventScroll:true});
  });
};

export function mountWorkflow({models, targets, notice, experiment}) {
  const steps = [...$("workflow").querySelectorAll("button")];
  let chosen = "";
  let guide = "";
  const baseline = "The color of grass is";
  const changed = "The color of snow is";
  const guidance = {
    design: "Run comparison, then open 03 Inspect. Read both continuations even if both exact matches score zero.",
    inspect: "Capture activation summaries at layer 8, position 3 (snow). Wait for the result before opening 04 Test hypothesis.",
    test: "Compare with controls to test whether patching grass into snow increases the probability of “ green”.",
    evidence: "Read the sham control first. Compare the patch with the unmodified snow prompt.",
    reproduce: "Rerun saved plan, then compare the new probabilities with the source run."
  };
  function leaveGuide() {
    guide = "";
    $("step-hint").classList.remove("guided");
    $("token-alignment").hidden = true;
  }
  $("new-investigation").addEventListener("click",leaveGuide);
  for (const id of ["investigation-form","forensics-capture-form","forensics-intervention-form"]) {
    $(id).addEventListener("input", () => {
      if (!guide) return;
      leaveGuide();
      $("step-hint").textContent = "Custom experiment · Check the prompts, token positions and score target before running.";
    });
  }
  const available = () => targets().filter(t => !t.unavailable_reason && t.approved_operations?.length);
  function highlight(step, hint) {
    for (const item of steps) {
      if (item.dataset.step === step) item.setAttribute("aria-current","step");
      else item.removeAttribute("aria-current");
    }
    $("step-hint").classList.toggle("guided",Boolean(guide));
    $("step-hint").textContent = guide && guidance[step] && !hint ? guidance[step] : hint;
  }
  function checkAccess() {
    const target = available().find(t => t.target_id === $("forensics-target").value);
    if (!target) return;
    chosen = target.target_id;
    const internal = target.approved_operations.some(op => op === "capture" || op === "intervention");
    $("forensics-mode").value = internal ? "white_box" : target.access_mode;
    $("forensics-mode").dispatchEvent(new Event("change"));
    $("forensics-capabilities-form").requestSubmit();
  }
  function choose(target, mode) {
    const ops = target.approved_operations;
    const id = target.target_id;
    if (mode === "guide") {
      if ($("new-investigation").disabled) {
        notice("Wait for the current request to finish before opening the example.",true);
        return false;
      }
      if (["investigation-question","baseline-prompt","changed-prompt","expected-output","forensics-prompt","forensics-donor","forensics-score-token"]
        .some(key => $(key).value) && !window.confirm("Replace the current form values with the guided experiment? Saved runs will stay available.")) return false;
      $("new-investigation").click();
      if (!choose(target,"design")) return false;
      guide = id;
      $("investigation-question").value = "Does replacing grass with snow change the predicted color?";
      $("baseline-prompt").value = baseline;
      $("changed-prompt").value = changed;
      $("expected-output").value = "green";
      $("expected-direction").value = "decrease";
      $("comparison-seeds").value = "7";
      $("comparison-budget").value = "120";
      $("forensics-target").value = id;
      $("forensics-mode").value = "white_box";
      $("forensics-mode").dispatchEvent(new Event("change"));
      for (const [key,value] of Object.entries({
        prompt:changed,donor:baseline,layers:"8",tokens:"3","donor-tokens":"3",
        elements:"4096",runtime:"120",retention:"3600",seeds:"7",kind:"patch",
        "score-token":"",job:"","sweep-direction":"increase"
      })) $("forensics-"+key).value = value;
      delete $("forensics-kind").dataset.edited;
      $("inspect-score").value = $("inspect-donor").value = $("inspect-donor-tokens").value = "";
      $("control-direction").value = "increase";
      $("forensics-raw").checked = $("forensics-export").checked = false;
      $("forensics-result").textContent = "Ready for a new capture.";
      $("forensics-viz").hidden = true;
      $("token-alignment").hidden = false;
      highlight("design");
      notice("Guided experiment loaded. Review the prompts and click Run comparison.");
      return true;
    }
    if (guide && (guide !== id || mode === "design" ||
        $("baseline-prompt").value !== baseline || $("changed-prompt").value !== changed)) leaveGuide();
    if (mode === "design") {
      if (!ops.includes("behavioral")) {
        notice("Choose a checkpoint with permission to generate text.", true);
        return false;
      }
      if ($("investigation-target").disabled && $("investigation-target").value !== id) {
        if ($("new-investigation").disabled) return false;
        $("new-investigation").click();
      }
      $("investigation-operation").value = "behavioral";
      $("investigation-operation").dispatchEvent(new Event("change"));
      $("investigation-target").value = id;
      $("investigation-target").dispatchEvent(new Event("change"));
      chosen = id;
      highlight("design","Write your question, compare two prompts and enter the exact answer you expect.");
      go("investigations",$("investigation-question").readOnly ? "baseline-prompt" : "investigation-question");
      return true;
    }
    if (!ops.includes("capture") && !ops.includes("intervention")) {
      notice("This model exposes text only. Choose an internal checkpoint under Models.", true);
      return false;
    }
    if (mode === "test" && !ops.includes("intervention")) {
      notice("Interventions are unavailable for this checkpoint.",true);
      return false;
    }
    const sameModel = $("investigation-target").value === id;
    const changing = $("forensics-target").value && $("forensics-target").value !== id;
    if (changing) {
      for (const key of ["prompt","donor","score-token","donor-tokens","sweep-foil","job"]) $("forensics-" + key).value = "";
      $("inspect-score").value = $("inspect-donor").value = $("inspect-donor-tokens").value = "";
      $("forensics-result").textContent = "No experiment results for this model.";
    }
    $("forensics-target").value = id;
    if (sameModel) {
      $("forensics-prompt").value ||= $("changed-prompt").value;
      $("forensics-donor").value ||= $("baseline-prompt").value;
    }
    if (guide && mode === "test") $("forensics-score-token").value = " green";
    if (mode === "test") {

      if ($("forensics-donor").value && (guide || (experiment !== "ablate" && !$("forensics-kind").dataset.edited))) {
        $("forensics-kind").value = "patch";
        $("forensics-donor-tokens").value ||= $("forensics-tokens").value;
      }
      highlight("test",guide ? "" : "Choose a single token and click Compare with controls. For multiple sites use Run causal sweep.");
    } else {
      highlight("inspect",guide ? "" : "Choose layer and token indices, then capture summaries. Check alignment before patching.");
    }
    go(mode === "test" ? "hypothesis" : "forensics", mode === "test" && $("forensics-prompt").value ? "forensics-kind" : "forensics-prompt");
    checkAccess();
    return true;
  }
  $("investigation-target").addEventListener("change", () => {
    leaveGuide();
    chosen = $("investigation-target").value;
    if (chosen) highlight("design","Compare two prompts or change the experiment type to internal intervention.");
  });
  $("forensics-target").addEventListener("change",() => {
    leaveGuide();
    $("forensics-job").value = "";
    $("forensics-result").textContent = "No experiment results for this selection.";
    checkAccess();
  });
  for (const [a,b] of [["control-direction","forensics-sweep-direction"],["forensics-sweep-direction","control-direction"]]) {
    $(a).addEventListener("change",() => { $(b).value = $(a).value; });
  }
  for (const button of steps) button.addEventListener("click", () => {
    const step = button.dataset.step;
    if (step === "connect") return models.open();
    if (step === "evidence" || step === "reproduce") {
      const replay = step === "reproduce";
      if (!replay && location.hash === "#forensics" && $("forensics-job").value) {
        highlight(step,"Inspect the latest capture below. Saved diagnostic sweeps also appear under Investigations.");
        go("forensics","forensics-result");
        return;
      }
      if (!$("comparison-result").hidden && $("comparison-run").value) {
        highlight(step,guide && $("investigation-operation").value === "intervention" ? "" : replay ? "Review the selected run and click Rerun saved plan to repeat it." : "Inspect measured effects, controls and any unavailable evidence.");
        go("evidence", replay ? "rerun-comparison" : "comparison-result");
      } else {
        highlight(step,"Open a saved run in Recent investigations or run a comparison first.");
        go("investigations","investigation-history");
      }
      return;
    }
    const id = chosen || $("investigation-target").value || $("forensics-target").value;
    const target = available().find(t => t.target_id === id) ?? (available().length === 1 ? available()[0] : null);
    if (!target) return models.open();
    choose(target,step);
  });
  return {
    choose,
    reset() {
      leaveGuide();
      chosen = "";
      $("forensics-job").value = "";
      highlight("connect","Sign in to access your workspace.");
    },
    ready() {
      const target = available().length === 1 ? available()[0] : null;
      if (target && ["#hypothesis","#forensics"].includes(location.hash)) {
        $("forensics-target").value = target.target_id;
        checkAccess();
        highlight(location.hash === "#hypothesis" ? "test" : "inspect","Verify layer and token choices against the selected checkpoint.");
      } else if (target && !$("investigation-target").disabled && target.approved_operations.includes("behavioral")) {
        $("investigation-target").value = target.target_id;
        $("investigation-target").dispatchEvent(new Event("change"));
      } else {
        highlight("connect","Choose Models to select a checkpoint or add one from a private repository.");
      }
    }
  };
}
