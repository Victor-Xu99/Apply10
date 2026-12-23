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

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const field = document.getElementById(button.dataset.copy);
  try {
    await navigator.clipboard.writeText(field.value);
    button.textContent = "Copied";
  } catch {
    field.select();
    button.textContent = "Press Ctrl+C to copy";
  }
  setTimeout(() => { button.textContent = "Copy"; }, 2000);
});

// The extension marks Apply10's pages when it's on. Without it, explain the setup instead of opening an empty form.
const extensionOn = () => document.documentElement.dataset.apply10Extension === "on";
document.addEventListener("submit", (event) => {
  if (!event.target.matches("form.fill") || extensionOn()) return;
  event.preventDefault();
  window.location.href = "/answers#setup";
});
function showExtensionState() {
  const on = document.getElementById("extension-on");
  if (!on) return;
  on.hidden = !extensionOn();
  document.getElementById("extension-off").hidden = extensionOn();
}
showExtensionState();
document.addEventListener("apply10-extension", showExtensionState);
