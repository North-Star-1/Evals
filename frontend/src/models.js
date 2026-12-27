const $ = id => document.getElementById(id);

function provider(link) {
  try {
    const url = new URL(link);
    if (url.protocol !== "https:" || url.username || url.password || url.port || url.search || url.hash) return "";
    if (url.host === "huggingface.co") return "Hugging Face";
    if (url.host === "github.com") return "GitHub";
  } catch {}
  return "";
}

export function mountModels({client, targets, reload, choose, notice}) {
  const dialog = $("model-directory");
  const form = $("import-checkpoint");
  const status = $("import-status");
  let pending = false;
  let current = 0;

  function render() {
    const list = $("model-inventory");
    list.replaceChildren();
    if (!targets().length) list.textContent = client() ? "No checkpoints registered yet." : "Sign in to see the models in this workspace.";
    for (const target of targets()) {
      const row = document.createElement("article");
      const title = document.createElement("h3");
      title.textContent = target.model_id;
      const details = document.createElement("p");
      const ops = target.approved_operations ?? [];
      const profile = target.runtime_profile?.architecture;
      details.textContent = [target.model_revision?.slice(0,12) || "Revision unknown",
        profile && profile.layers + " layers", target.unavailable_reason || ops.join(", ")].filter(Boolean).join(" · ");
      row.append(title,details);
      if (target.access_mode === "gray_box") {
        const warning = document.createElement("p");
        warning.textContent = "Hosted model. Running a comparison sends prompts to the provider.";
        row.append(warning);
      }
      const button = (label, mode) => {
        const action = document.createElement("button");
        action.type = "button";
        action.textContent = label;
        action.className = mode === "inspect" ? "btn secondary" : "btn primary";
        action.onclick = () => {
          if (choose(target, mode)) dialog.close();
        };
        row.append(action);
      };
      if (!target.unavailable_reason) {
        if (target.model_id === "Qwen/Qwen2.5-0.5B" &&
            target.model_revision === "060db6499f32faf8b98477b0a26969ef7d8b9987" &&
            ["behavioral","capture","intervention"].every(op => ops.includes(op))) {
          const example = document.createElement("p");
          example.className = "model-example";
          example.textContent = "Guided experiment · Does changing one word change a color prediction?";
          row.append(example);
          button("Try guided experiment", "guide");
        }
        if (ops.includes("behavioral")) button("Design experiment", "design");
        if (ops.includes("capture") || ops.includes("intervention")) button("Inspect model", "inspect");
      }
      list.append(row);
    }
  }
  function open() {
    render();
    if (!dialog.open) dialog.showModal();
    if (!targets().length && !form.hidden) $("repo-url").focus();
  }
  $("models").onclick = open;
  $("repo-url").addEventListener("input", () => {
    const name = provider($("repo-url").value);
    $("provider-note").textContent = name ? "Send the read token to " + name +
      (name === "GitHub" ? " for the selected release or latest published release." : " for this model revision or the latest main commit.") :
      "Paste an https://huggingface.co/owner/model or https://github.com/owner/repo link.";
    if (!name || name !== $("repo-url").dataset.host) $("repo-secret").value = "";
    $("repo-url").dataset.host = name;
  });
  dialog.addEventListener("close", () => { $("repo-secret").value = ""; });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const api = client();
    if (!api || pending || form.hidden) return;
    const link = $("repo-url").value.trim();
    if (!provider(link)) {
      status.textContent = "Use an HTTPS Hugging Face or GitHub link without query parameters.";
      return;
    }
    const generation = current;
    const active = () => generation === current && client() === api;
    pending = true;
    $("import-fields").disabled = true;
    status.textContent = "Checking the repository and permissions…";
    try {
      const request = api.post("/workspace/imports", {link, key:$("repo-secret").value});
      $("repo-secret").value = "";
      const {id} = await request;
      let delay = 1100;
      while (active()) {
        await new Promise(resolve => setTimeout(resolve,delay));
        if (!active()) return;
        const job = await api.get("/workspace/imports/" + encodeURIComponent(id));
        if (!active()) return;
        if (job.status === "failed") throw new Error(job.message);
        if (job.status === "ready") {
          await reload(api);
          if (!active()) return;
          render();
          const target = targets().find(item => item.target_id === job.target);
          if (!target) throw new Error("Refresh the workspace to see the newly registered checkpoint.");
          status.textContent = target.model_id + " connected. Choose Design experiment or Inspect model.";
          notice(status.textContent);
          form.reset();
          $("provider-note").textContent = "Use a read-only token for the repository host.";
          $("model-inventory").scrollIntoView({block:"nearest"});
          return;
        }
        status.textContent = job.status === "verifying" ? "Verifying files and architecture…" :
          "Importing checkpoint files. You can close this panel and keep working.";
        delay = Math.min(delay * 1.5, 5000);
      }
    } catch (error) {
      if (active()) {
        status.textContent = error.message;
        if (!dialog.open) notice(error.message,true);
      }
    } finally {
      if (active()) {
        pending = false;
        $("import-fields").disabled = false;
        $("repo-secret").value = "";
      }
    }
  });
  return {
    open,
    session(allowed) {
      current++;
      pending = false;
      $("import-fields").disabled = false;
      form.reset();
      status.textContent = "";
      form.hidden = !allowed;
      $("import-disabled").hidden = Boolean(allowed);
      render();
    }
  };
}
