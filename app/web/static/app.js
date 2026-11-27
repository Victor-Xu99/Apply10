// Clicking anywhere on a job row expands its breakdown, except on its own controls.
document.addEventListener("click", (event) => {
  const row = event.target.closest(".job-row");
  if (!row) return;
  const onExpand = event.target.closest(".expand");
  if (!onExpand && event.target.closest("a, button, input, label")) return;
  const why = document.getElementById(row.dataset.why);
  const button = row.querySelector(".expand");
  why.hidden = !why.hidden;
  button.setAttribute("aria-expanded", String(!why.hidden));
});

function showLocalTimes(root) {
  root.querySelectorAll("time.local-time").forEach((el) => {
    const parsed = new Date(el.getAttribute("datetime"));
    if (!isNaN(parsed)) el.textContent = parsed.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  });
}
showLocalTimes(document);
document.addEventListener("htmx:afterSwap", (event) => showLocalTimes(event.target));
