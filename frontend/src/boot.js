import("./app.js").catch(() => {
  const status = document.getElementById("notice");
  status.classList.add("error");
  status.textContent = "The workspace could not load its modules. Open /app/ through the API, verify npm ci completed, then refresh.";
});
