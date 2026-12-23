// Passes requests from a form page to Apply10 on this PC. Pages can't read localhost themselves.
const PATHS = new Set(["fields", "file", "draft"]);

chrome.runtime.onMessage.addListener((message, _sender, reply) => {
  const port = Number(message.port);
  if (!PATHS.has(message.path) || !Number.isInteger(port) || port < 1 || port > 65535) {
    reply({ error: "Bad request" });
    return false;
  }
  fetch(`http://127.0.0.1:${port}/autofill/api/${message.path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(message.data),
  })
    .then(async (response) => {
      const data = await response.json();
      reply(response.ok ? { data } : { error: data.detail || "Apply10 couldn't answer." });
    })
    .catch(() => reply({ error: "Apply10 isn't running. Start it, then click Fill application again." }));
  return true; // Keeps the channel open for the reply.
});
