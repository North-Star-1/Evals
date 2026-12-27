const experiments = {
  compare: ["Compare responses", "Change an instruction, context or output format. Compare the two responses against your expected answer with matched seeds."],
  inspect: ["Inspect activations", "Inspect layer and token summaries for your prompt. Look for changes in attention or predictions that warrant a controlled test."],
  patch: ["Prepare a patch sweep", "Move a representation from a donor prompt to an aligned position in a second prompt. Compare scores against the baseline and sham control."],
  ablate: ["Prepare an ablation", "Remove a selected activation. Measure the effect on a token or sequence across layers and test whether the effect repeats."]
};
function updatePlan() {
  const choice = document.querySelector('input[name="experiment"]:checked').value;
  const [label, description] = experiments[choice];
  document.getElementById("method").textContent = description;
  const link = document.getElementById("draft");
  link.textContent = label + " →";
  link.href = choice === "compare" ? "/app/#investigations" : "/app/?experiment=" + choice + "#forensics";
}
document.querySelector("fieldset").addEventListener("change", updatePlan);
window.addEventListener("pageshow", updatePlan);
updatePlan();

const cells = document.querySelectorAll("#plot button");
const notes = [
  "Layer 00 · The residual stream shifts the margin by 0.08 nats. Compare it with the sham control.",
  "Layer 03 · MLP output shifts the margin by 0.20 nats. Repeat on independent inputs.",
  "Layer 07 · Attention has the largest shift in this example. Test it on unseen pairs.",
  "Layer 11 · The residual stream shifts the margin by 0.26 nats. Check whether the effect depends on position."
];
cells.forEach((cell, index) => {
  cell.addEventListener("click", () => {
    cells.forEach(item => item.setAttribute("aria-pressed", String(item === cell)));
    document.getElementById("readout").textContent = notes[index];
  });
});
if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
  import("../vendor/anime.esm.min.js").then(({animate, stagger}) => {
    animate("#plot i", {scaleX: [0, 1], duration: 460, delay: stagger(70), ease: "outCubic"});
  });
}
