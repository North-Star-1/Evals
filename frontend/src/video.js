const modal = document.getElementById("walkthrough");
const video = modal.querySelector("video");
document.getElementById("watch").addEventListener("click", () => {
  modal.showModal();
  video.play().catch(() => { /* Native controls remain available. */ });
});
modal.addEventListener("close", () => video.pause());
