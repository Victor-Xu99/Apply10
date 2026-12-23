// Fills an application form opened from Apply10. It never presses Submit or ticks a checkbox.
(() => {
  const start = location.hash.match(/^#apply10=(\d{1,5})\.([\w-]{20,})$/);
  if (!start) return;
  const [, port, token] = start;
  history.replaceState(history.state, "", location.pathname + location.search);

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const text = (el) => (el ? el.textContent.replace(/\s+/g, " ").trim() : "");
  const visible = (el) => el.getClientRects().length > 0;

  async function ask(path, data) {
    const reply = await chrome.runtime.sendMessage({ path, port, data: { token, ...data } });
    if (!reply || reply.error) throw new Error(reply ? reply.error : "The Apply10 extension stopped. Reload it and try again.");
    return reply.data;
  }

  async function waitFor(check, ms) {
    for (const end = Date.now() + ms; Date.now() < end; await sleep(150)) {
      const found = check();
      if (found) return found;
    }
    return null;
  }

  /** Browsers slow down hidden tabs, and dropdowns stop responding in them, so wait until you're back. */
  async function inFront() {
    while (document.visibilityState !== "visible") await new Promise((r) => document.addEventListener("visibilitychange", r, { once: true }));
  }

  // ---------- Reading the form ----------

  function labelText(el) {
    const copy = el.cloneNode(true);
    copy.querySelectorAll(".required, [aria-hidden=true], input, select, textarea").forEach((n) => n.remove());
    return text(copy);
  }

  /** The question a control belongs to, and the box around it. */
  function question(el) {
    const ashby = el.closest("[data-field-path]");
    if (ashby) return { box: ashby, label: text(ashby.querySelector(".ashby-application-form-question-title")) };
    const lever = el.closest(".application-question");
    if (lever) return { box: lever, label: labelText(lever.querySelector(".application-label") || lever) };
    if (el.type === "radio" || el.type === "checkbox" || el.type === "file") {
      const group = el.closest("fieldset, [role=group]");
      const named = group && (document.getElementById(group.getAttribute("aria-labelledby")) || group.querySelector("legend"));
      if (named) return { box: group, label: labelText(named) };
    }
    const own = (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) ||
      document.getElementById(el.getAttribute("aria-labelledby")) || el.closest("label");
    return { box: el.closest(".field-wrapper, .select__container") || el.parentElement,
             label: own ? labelText(own) : el.getAttribute("aria-label") || "" };
  }

  const optionLabel = (input) =>
    text(document.querySelector(`label[for="${CSS.escape(input.id || "-")}"]`) || input.closest("label")) || input.value;

  function readFields() {
    const fields = [];
    const groups = new Map();
    for (const el of document.querySelectorAll("input, textarea, select")) {
      if (el.disabled || el.closest(".ashby-application-form-autofill-input-root") || /captcha/i.test(el.name + el.id)) continue;
      if (["hidden", "submit", "button", "password"].includes(el.type)) continue;
      const { box, label } = question(el);
      if (!label) continue;
      const required = el.required || el.getAttribute("aria-required") === "true" || !!box.querySelector("[required]") ||
        !!box.querySelector(".ashby-application-form-question-title[class*=required]");
      const base = { el, box, label, required };
      if (el.type === "file") fields.push({ ...base, type: "file" });
      else if (box.querySelector(".ashby-application-form-input-yesno")) {
        const buttons = [...box.querySelectorAll(".ashby-application-form-input-yesno button")];
        fields.push({ ...base, type: "yesno", choices: buttons, options: buttons.map(text) });
      } else if (el.type === "radio" || el.type === "checkbox") {
        const key = el.name || box;
        if (!groups.has(key)) {
          groups.set(key, { ...base, type: el.type, choices: [], options: [] });
          fields.push(groups.get(key));
        }
        groups.get(key).choices.push(el);
        groups.get(key).options.push(optionLabel(el));
      } else if (el.getAttribute("aria-hidden") === "true" || !visible(el)) continue;
      else if (el.tagName === "SELECT") {
        fields.push({ ...base, type: "select", options: [...el.options].filter((o) => o.value).map(text) });
      } else if (el.getAttribute("role") === "combobox") fields.push({ ...base, type: "combobox" });
      else if (el.classList.contains("location-input")) fields.push({ ...base, type: "combobox" }); // Lever
      else fields.push({ ...base, type: el.tagName === "TEXTAREA" ? "textarea" : "text" });
    }
    return fields;
  }

  // ---------- Dropdowns that build their list when opened ----------

  function listed(field) {
    const lever = field.box.querySelector(".dropdown-results");
    if (lever) return [...lever.children].filter(visible);
    const list = document.getElementById(field.el.getAttribute("aria-controls"));
    const scope = list || field.box;
    const found = [...scope.querySelectorAll("[role=option]")];
    // Greenhouse keeps a hidden list of phone countries on the page, so look only inside this dropdown.
    if (found.length || list || field.box.querySelector(".select__control")) return found;
    return [...document.querySelectorAll("[role=listbox] [role=option]")].filter(visible);
  }

  const press = (el, type) => el.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, button: 0 }));
  const isOpen = (field) => field.el.getAttribute("aria-expanded") === "true";
  // Which part of a press opens Greenhouse's dropdowns depends on focus, so stop once one has worked.
  function setOpen(field, open) {
    const button = field.box.querySelector(".select__control button[aria-label='Toggle flyout']");
    for (const step of ["mousedown", "mouseup", "click"]) {
      if (!button || isOpen(field) === open) return;
      press(button, step);
    }
  }

  function closeList(field) {
    if (field.box.querySelector(".select__control")) setOpen(field, false);
    else field.el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    field.el.blur();
  }

  async function readOptions(field) {
    await inFront();
    if (!field.box.querySelector(".select__control")) return []; // Search boxes have nothing to list until you type.
    setOpen(field, true);
    await waitFor(() => listed(field).length, 500);
    const options = listed(field).map(text);
    closeList(field);
    await sleep(30);
    return options;
  }

  /** Greenhouse shows the form before its code runs, and anything typed too early is lost. */
  async function interactive() {
    // Look the field up each time, since the page replaces its fields when its code starts.
    const dropdown = () => readFields().find((f) => f.box.querySelector(".select__control"));
    if (!dropdown()) return sleep(2000);
    await waitFor(() => {
      const field = dropdown();
      if (!field) return false;
      setOpen(field, true);
      if (!isOpen(field)) return false;
      closeList(field);
      return true;
    }, 15000);
    return sleep(200);
  }

  // ---------- Entering answers ----------

  function type(el, value) {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement : HTMLInputElement;
    el.focus();
    // The page's framework watches its own setter, so use the browser's and announce the change.
    Object.getOwnPropertyDescriptor(proto.prototype, "value").set.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function enter(el, value) {
    type(el, value);
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.blur();
    return el.value.trim() !== "";
  }

  async function choose(field, value) {
    await inFront();
    const wanted = value.toLowerCase();
    const find = () => {
      setOpen(field, true); // Search results can arrive with the list still closed.
      const options = listed(field);
      return options.find((o) => text(o).toLowerCase() === wanted) ||
        (!field.options.length && options.find((o) => text(o).toLowerCase().startsWith(wanted.split(",")[0].trim())));
    };
    // Typing narrows long lists, such as schools and cities, that load as you search.
    if (!field.options.length) {
      type(field.el, value);
      // Lever searches on key presses, not on input.
      if (field.el.classList.contains("location-input")) field.el.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true }));
    }
    const option = await waitFor(find, field.options.length ? 800 : 4000);
    if (!option) {
      if (!field.options.length) type(field.el, "");
      closeList(field);
      return false;
    }
    press(option, "mousedown");
    press(option, "mouseup");
    option.click();
    await sleep(60);
    closeList(field);
    // Report it as filled only if the form shows a choice.
    return !field.box.querySelector(".select__control") || !!field.box.querySelector(".select__single-value, .select__multi-value");
  }

  async function apply(field, value) {
    if (field.type === "text" || field.type === "textarea") return enter(field.el, value);
    if (field.type === "combobox") return choose(field, value);
    const index = field.options.indexOf(value);
    if (index < 0) return false;
    if (field.type === "select") {
      field.el.value = [...field.el.options].filter((o) => o.value)[index].value;
      field.el.dispatchEvent(new Event("change", { bubbles: true }));
      return true;
    }
    if (field.type === "yesno") {
      if (field.choices[index].getAttribute("aria-pressed") !== "true") field.choices[index].click();
      return true;
    }
    if (field.type === "radio") {
      field.choices[index].click();
      return true;
    }
    return false;
  }

  async function attach(field, kind) {
    const file = await ask("file", { kind });
    const bytes = Uint8Array.from(atob(file.data), (c) => c.charCodeAt(0));
    const transfer = new DataTransfer();
    transfer.items.add(new File([bytes], file.name, { type: file.type }));
    field.el.files = transfer.files;
    field.el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  // ---------- The panel ----------

  let closed = false;
  const host = document.createElement("div");
  const root = host.attachShadow({ mode: "closed" });
  root.innerHTML = `<style>
    section { position: fixed; right: 16px; bottom: 16px; z-index: 2147483647; width: 300px; max-height: 60vh; overflow: auto;
      box-sizing: border-box; padding: 12px 14px; border-radius: 8px; border: 1px solid #c9ced4; background: #fff; color: #1d2125;
      font: 14px/1.4 system-ui, sans-serif; box-shadow: 0 4px 18px rgb(0 0 0 / .18); }
    header { display: flex; justify-content: space-between; font-weight: 700; }
    p { margin: 6px 0; } ul { margin: 4px 0; padding: 0; list-style: none; }
    button { font: inherit; color: #0b5cad; background: none; border: 0; padding: 2px 0; text-align: left; cursor: pointer; }
    button:hover { text-decoration: underline; } .muted { color: #5c646d; font-size: 12px; }
  </style><section role="status"><header>Apply10 <button id="close" aria-label="Close">✕</button></header><div id="body"></div></section>`;
  root.getElementById("close").addEventListener("click", () => { closed = true; host.remove(); });
  const body = root.getElementById("body");

  function line(tag, value, className = "") {
    const el = document.createElement(tag);
    el.textContent = value; // Labels come from the page, so never as HTML.
    el.className = className;
    body.append(el);
    return el;
  }

  function links(title, fields) {
    if (!fields.length) return;
    line("p", title);
    const list = line("ul", "");
    for (const field of fields) {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.textContent = field.label.length > 80 ? `${field.label.slice(0, 77)}…` : field.label;
      button.addEventListener("click", () => field.box.scrollIntoView({ behavior: "smooth", block: "center" }));
      item.append(button);
      list.append(item);
    }
  }

  function clear() {
    if (!closed && !host.isConnected) document.documentElement.append(host); // Some pages redraw and drop it.
    body.replaceChildren();
  }

  function status(message) {
    clear();
    line("p", message);
  }

  const mark = (field, color) => { field.box.style.outline = `2px solid ${color}`; field.box.style.outlineOffset = "4px"; };

  // ---------- Putting it together ----------

  async function run() {
    status("Waiting for the form…");
    const ready = await waitFor(() => document.readyState === "complete" && readFields().length >= 3, 20000);
    if (!ready) return status("Couldn't find an application form on this page.");
    if (location.hostname.endsWith("greenhouse.io")) await interactive();
    else await sleep(700); // Let the page finish wiring up its fields.

    status("Filling…");
    const { cover_letter: hasLetter } = await ask("fields", { fields: [] });
    const left = [];
    const drafts = [];
    let filled = 0;

    // Files go first, since some sites read the resume and overwrite fields with what they found.
    for (const field of readFields().filter((f) => f.type === "file")) {
      const kind = /cover/i.test(field.label) ? "cover_letter" : /resume|\bcv\b/i.test(field.label) ? "resume" : null;
      if (kind === "resume" || (kind && hasLetter)) {
        try {
          await attach(field, kind);
          filled += 1;
        } catch {
          left.push(field);
        }
      } else if (field.required) left.push(field);
    }
    await sleep(1500);
    await waitFor(() => ![...document.querySelectorAll(".resume-upload-working")].some(visible), 15000);

    const fields = readFields().filter((f) => f.type !== "file");
    for (const field of fields) if (field.type === "combobox") field.options = await readOptions(field);
    const { answers } = await ask("fields", {
      fields: fields.map(({ label, type: kind, options, required }) => ({ label, type: kind, options, required })),
    });
    for (const [i, field] of fields.entries()) {
      const { value, draft } = answers[i];
      if (value && (await apply(field, value))) filled += 1;
      else if (draft && !field.el.value) drafts.push(field);
      else if (field.required && !(["text", "textarea"].includes(field.type) && field.el.value)) left.push(field);
    }

    const written = [];
    for (const [i, field] of drafts.entries()) {
      status(`Filled ${filled}. Drafting answer ${i + 1} of ${drafts.length} on this PC…`);
      let reply = {};
      try {
        reply = await ask("draft", { question: field.label });
      } catch { /* Left for you below. */ }
      // You may have started typing while it was writing.
      if (reply.text && !field.el.value && enter(field.el, reply.text)) {
        mark(field, "#d49a00");
        written.push(field);
      } else if (!field.el.value) left.push(field);
    }

    left.forEach((field) => mark(field, "#c0392b"));
    clear();
    line("p", `Filled ${filled} field${filled === 1 ? "" : "s"}.`);
    links("Drafts to check and edit:", written);
    links("Left for you:", left);
    line("p", "Check everything, then submit it yourself. Mark the job as applied in Apply10 when you're done.", "muted");
  }

  const begin = () => run().catch((error) => status(error.message));
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", begin);
  else begin();
})();
