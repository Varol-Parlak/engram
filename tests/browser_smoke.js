// Loaded only by the disposable headless-browser test.
(async () => {
  const one = (selector) => document.querySelector(selector);
  const errors = [];
  window.addEventListener("error", e => errors.push(e.message));
  window.addEventListener("unhandledrejection", e => errors.push(String(e.reason)));
  const wait = async (test, name) => {
    const deadline = Date.now() + 7500;
    while (!test()) {
      if (errors.length) throw Error(errors.join(", "));
      if (Date.now() > deadline) {
        throw Error("Timed out waiting for " + name + " on " + one(".nav-item.active")?.dataset.view +
          " " + one("#toast-stack").innerText + " " + one("#stage").innerText.slice(-280));
      }
      await new Promise(resolve => setTimeout(resolve, 30));
    }
  };
  const visible = (selector) => wait(() => one(selector)?.getClientRects().length, selector);
  const scan = async (action) => {
    const res = await fetch("/__scan", { method: "POST", body: JSON.stringify({ action }),
      headers: { "X-Engram-Token": one("meta[name=engram-token]").content } });
    if (!res.ok) throw Error("Capture failed " + action);
  };
  const click = async (selector) => {
    await visible(selector);
    if (one(selector).disabled) throw Error("Disabled control " + selector);
    one(selector).click();
  };
  const key = (key, ctrlKey = true, shiftKey = false) =>
    document.activeElement.dispatchEvent(new KeyboardEvent("keydown", { key, ctrlKey, shiftKey, bubbles: true }));
  const type = (selector, value) => {
    one(selector).value = value;
    one(selector).dispatchEvent(new Event("input", { bubbles: true }));
  };
  const check = async () => {
    await visible("#dash-open-project");
    await click("#dash-open-timeline");
    await click("#tl-stale");
    await click("#tl-close");
    const tabs = ["#dash-folders", "#search-input", "#ask-input", "#conv-jump", "#rf-title",
                  "#pr-new", "#cn-scan", "#st-add-folder"];
    const focus = ["[data-pid].selected", "#search-input", "#ask-input", "#conv-search",
                   "[data-prop].selected", "[data-prid].selected", "#cn-scan", "#st-add-folder"];
    for (const dark of [false, true]) {
      if (dark) key("D", true, true);
      await wait(() => document.documentElement.classList.contains("dark") === dark, "theme toggle");
      for (const [i, selector] of tabs.entries()) {
        key(String(i + 1));
        await visible(selector);
        await wait(() => document.activeElement.matches(focus[i]), "focus " + focus[i]);
        if (document.querySelectorAll(".nav-item")[i] !== one(".nav-item.active")) throw Error("Wrong tab " + i);
        if (document.documentElement.scrollWidth > window.innerWidth) throw Error("Horizontal overflow " + selector);
      }
    }
    key("Tab");
    await visible("#dash-folders");
    key("F1", false);
    await click("#modal-close");
    key("l");
    await visible("#search-input");
    type("#search-input", "greenhouse");
    await wait(() => one("#search-prose")?.textContent.includes("copper roof"), "search result");
    await visible("#search-prose mark");
    one("#search-input").focus();
    key("ArrowDown", false);
    await wait(() => document.activeElement.matches("#search-list .selected"), "result focus");
    key("k");
    await visible("#ask-input");
    const ask = async (question) => {
      type("#ask-input", question);
      await click("#ask-send");
      await visible("#ask-send");
    };
    const drawerLabels = () => Array.from(document.querySelectorAll("[data-src-idx]"),
      (row) => row.textContent.trim()).join("|");
    await ask("What is the roof?");
    if (drawerLabels() !== "[2]Roof|[2]Roof") throw Error("Expected two distinct cited roof passages");
    await click('[data-src-idx="1"]');
    if (one(".sources-drawer .prose").textContent !== "for the greenhouse") throw Error("Wrong second excerpt");
    await ask("Which color is the door?");
    if (drawerLabels() !== "[1]Door") throw Error("Uncited source in the drawer");
    await wait(() => document.querySelectorAll("[data-cite-src]").length === 4, "two answers");
    await click('[data-cite-turn="0"][data-cite-claim="1"]');
    await wait(() => one("#ev-prose mark")?.textContent === "for the greenhouse", "first turn citation");
    if (!one('[data-src-idx="1"].selected')) throw Error("Wrong earlier passage selected");
    await click("#modal-close");
    await click('[data-cite-turn="0"][data-cite-claim="2"]');
    await wait(() => one("#ev-prose mark")?.textContent === "copper roof", "repeated citation");
    await click("#modal-close");
    await ask("Any pattern?");
    await visible(".inference-label");
    for (const [idx, quote] of ["yellow door", "copper roof"].entries()) {
      await click(`[data-cite-turn="2"][data-cite-src="${idx}"]`);
      await wait(() => one("#ev-prose mark")?.textContent === quote, "inference citation " + idx);
      await click("#modal-close");
    }
    await ask("Was a budget chosen?");
    if (drawerLabels() !== "[1]Door|[2]Roof") throw Error("Missing fallback passages");
    await click("#ask-clear");
    if (one("[data-cite-src], [data-src-idx]")) throw Error("Clear left a stale citation");
    key("4");
    await click("#conv-open-cur");
    await wait(() => one("#modal-card").textContent.includes("copper roof"), "saved conversation");
    await click("#modal-close");
    await click('[data-ckey="gemini::sample"]');
    await click('[data-history-idx="1"]');
    await click("#cf-ok");
    await wait(() => one("#conv-head").textContent.includes("2 in history only"), "hidden exchange");
    if (one("#turn-0").textContent.includes("History only")) throw Error("Neighboring turn hidden");
    await click('[data-history-idx="2"]');
    await click("#cf-ok");
    await wait(() => !one("#conv-head").textContent.includes("2 in history only"), "restored exchange");
    key("5");
    await click("#rf-accept");
    await wait(() => !one("#rf-accept"), "proposal acceptance");
    await click("#rev-activity");
    await visible("[data-undo]");
    await click("#modal-close");
    key("8");
    await click("#st-add-folder");
    await click("#cf-cancel");
    if (one("[data-rm-folder]")) throw Error("Cancelled folder was approved");
    await click("#st-add-folder");
    await click("#cf-ok");
    await click("[data-rm-folder]");
    await click("#cf-cancel");
    await click("#st-restore");
    await visible("#cf-cancel");
    if (!one("#modal-card").textContent.includes("original.sqlite3")) throw Error("Missing backup path");
    await click("#cf-cancel");
    key("7");
    await click("#cn-scan");
    await visible("#cn-combine");
    await scan("add");
    await wait(() => !one("#cn-combine") && one("#stage").textContent.includes("Library changed"), "stale findings removed");
    await click("#cn-scan");
    await click("#cn-combine");
    await click("#cf-ok");
    await wait(() => !one("#cn-combine"), "merge duplicate evidence");
    key("l");
    await visible("#search-input");
    type("#search-input", "Windows");
    await wait(() => one("#search-meta")?.textContent.includes("windows.md"), "capture");
    await scan("rename");
    await wait(() => one("#search-meta")?.textContent.includes("moved.md"), "rename");
    await scan("edit");
    await wait(() => one("#search-list")?.textContent.includes("new ending"), "edit");
    await scan("delete");
    await wait(() => one("#search-meta")?.textContent.includes("Deleted"), "deletion");
    key("8");
    await click("#st-pause");
    await wait(() => one("#st-pause").textContent.includes("Resume"), "pause capture");
    await click("#st-model");
    await click("#modal-close");
    await click("#st-automation");
    await click("#au-index-only");
    await click("#au-filter");
    await click("#au-organize");
    await click("#au-save");
    await wait(() => !one("#au-save")?.getClientRects().length, "save automation");
    key("5");
    await click("#rev-switch");
    await wait(() => one("#rev-switch")?.textContent.includes("Needs review"), "optional reports");
    key("8");
    await click("#st-automation");
    await visible("#au-organize");
    if (!one("#au-organize").checked || !one("#au-index-only").checked || !one("#au-filter").checked)
      throw Error("Organizer setting was lost");
    await click("#modal-close");
    key("l");
    await visible("#search-input");
    type("#search-input", "Exclude this phrase");
    await wait(() => one("#search-prose mark")?.textContent.includes("Exclude this phrase"), "Windows passage");
    if (one("#search-prose").textContent !== "📚 A Windows note.\r\nExclude this phrase.\r\nAnother line.") {
      throw Error("Preview changed the original Windows passage");
    }
    const node = one("#search-prose mark").firstChild;
    const phrase = "Exclude this phrase.";
    const offset = node.textContent.indexOf(phrase);
    if (offset < 0) throw Error("Missing target phrase in highlighted block");
    const range = document.createRange();
    range.setStart(node, offset);
    range.setEnd(node, offset + phrase.length);
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(range);
    await click("#s-exclude");
    await click("#cf-ok");
    await wait(() => one("#toast-stack").textContent.includes("excluded from AI"), "exclusion after CRLF");
    await click("#exit-btn");
    await click("#cf-cancel");
    if (errors.length) throw Error(errors.join(", "));
  };
  let error = "";
  try { await check(); } catch (e) { error = e.message + "\n" + e.stack; }
  await fetch("/__result", { method: "POST", body: JSON.stringify({ error }),
    headers: { "X-Engram-Token": one("meta[name=engram-token]").content } });
})();
