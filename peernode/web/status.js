"use strict";
// Peer status page, standalone (no shared scripts). Loads /api/status on open and on Refresh;
// no polling, no forms, text only (textContent). The chat page's server has it too, at /network: there it sends
// the chat page's key, taken from the link's fragment, links back to the chat page, shows the names of what runs, and
// a press of Refresh (never opening the page) first asks the other machines.
(function () {
  const $ = (id) => document.getElementById(id);
  const STATES = { ok: "OK", offline: "Offline", forked: "Forked", flooding: "Flooding", revoked: "Revoked" };
  const SLOTS = 4;
  const HOSTED = location.pathname === "/network";
  const KEY_NAME = "peer-chat-key";   // The chat page's own name for it, so Back to chat in this tab has the key.
  const KEY_IN_HASH = /(?:^#|&)k=([A-Za-z0-9_-]{20,100})/;
  const number = new Intl.NumberFormat();
  const relative = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });

  function ago(seconds) {
    if (!seconds) return "never";
    const delta = seconds - Date.now() / 1000;
    const steps = [[60, "second"], [3600, "minute"], [86400, "hour"], [Infinity, "day"]];
    let size = 1;
    for (const [limit, unit] of steps) {
      if (Math.abs(delta) < limit) return relative.format(Math.round(delta / size), unit);
      size = limit;
    }
    return relative.format(Math.round(delta / 86400), "day");
  }

  function exact(seconds) {
    return seconds ? new Date(seconds * 1000).toLocaleString() : "";
  }

  function short(text, size) {
    return text ? text.slice(0, size) + "…" : "";
  }

  function day(stamp) {   // "Dec 19 08:20:21 2026 GMT" (certificate notBefore) -> "Dec 19 2026"
    const parts = String(stamp).split(/\s+/);
    return parts.length >= 4 ? parts[0] + " " + parts[1] + " " + parts[3] : String(stamp);
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  }

  function stateBadge(state, words) {
    const badge = element("span", "net-state net-state-" + state);   // The word carries the state; colour only repeats it.
    const dot = element("span", "net-dot");
    dot.setAttribute("aria-hidden", "true");
    badge.append(dot, words[state] || state);
    return badge;
  }

  function cell(row, label, className) {
    const td = element("td", className);
    td.dataset.label = label;
    row.append(td);
    return td;
  }

  function members(list) {
    const body = $("net-members").tBodies[0];
    body.replaceChildren();
    for (const member of list) {
      const row = document.createElement("tr");
      row.tabIndex = -1;   // The map moves the focus here.
      const name = cell(row, "Member", "net-member");
      name.append(element("span", "net-name", member.name), element("span", "net-secondary",
        "fp " + short(member.fingerprint, 12) + " · serial " + short(member.serial, 10) +
        (member.registered ? " · registered " + day(member.registered) : "")));
      name.title = "Fingerprint " + member.fingerprint + "\nSerial " + (member.serial || "") +
        "\nRegistered " + (member.registered || "");
      cell(row, "State").append(stateBadge(member.state, STATES));
      const now = cell(row, "Now");   // What the member says it is doing: busy, session count, age only.
      now.textContent = member.live ? (member.live.busy ? "Busy" : "Idle") + " · " +
        number.format(member.live.sessionCount) + (member.live.sessionCount === 1 ? " session" : " sessions") +
        " · " + ago(Date.now() / 1000 - member.live.age) : "No status";
      if (!member.live) now.classList.add("net-quiet");
      const last = cell(row, "Last exchange");
      last.textContent = ago(member.lastExchange);
      last.title = exact(member.lastExchange);
      cell(row, "Head", "net-num").textContent = number.format(member.head);
      cell(row, "Received today / total", "net-num").textContent =
        number.format(member.receivedToday) + " / " + number.format(member.receivedTotal);
      cell(row, "Hidden", "net-num").textContent = number.format(member.hidden);
      const address = cell(row, "Address", "net-address");
      address.textContent = member.address ? member.address + " · " + member.mode : "connects outward";
      if (!member.address) address.classList.add("net-quiet");
      body.append(row);
    }
    $("net-member-count").textContent = String(list.length);
    $("net-members-empty").hidden = list.length > 0;
    $("net-members").hidden = list.length === 0;
  }

  function clock(seconds) {   // The time today, with the day before that.
    const when = new Date(seconds * 1000);
    const time = when.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    return when.toDateString() === new Date().toDateString() ? time :
      when.toLocaleDateString([], { month: "short", day: "numeric" }) + " " + time;
  }

  // Names Claude Code and the clients give themselves, as an owner says them; any other name stays as it was reported.
  const WORDS = new Map([["workflow-subagent", "Workflow helper"], ["general-purpose", "General helper"],
    ["claude-code", "Claude Code"], ["codex", "Codex"]]);
  const said = (name) => name === "-" ? "Name hidden" : WORDS.get(name) || name;

  function place(folder) {
    return folder === "~" ? "in the home folder" : folder === "-" ? "project name hidden" : "in " + folder;
  }

  function counted(count, word) {
    return number.format(count) + " " + word + (count === 1 ? "" : "s");
  }

  function merged(items, keys) {   // One row for the items that read the same, with the first start of them all.
    const rows = new Map();
    for (const item of items) {
      const key = JSON.stringify(keys.map((name) => item[name]));
      const row = rows.get(key);
      if (!row) rows.set(key, { ...item, count: 1 });
      else Object.assign(row, { count: row.count + 1, since: Math.min(row.since, item.since) });
    }
    return rows.values();
  }

  function runRow(name, kind, item, state) {
    const row = element("li");
    const title = element("span");
    title.append(element("span", "net-run-name", name), element("span", "net-quiet", " (" + kind + ")"));
    const word = element("span");
    word.append(state);
    row.append(title, element("span", "net-quiet", place(item.folder) + " · " + (item.count > 1 ? "first started " : "started ") +
      clock(item.since)), word);
    return row;
  }

  function totals(own, live) {   // "16 agents and 1 workflow running · 3 assistants open"; "" when there is nothing.
    const of = (kind) => live.work.filter((item) => item.kind === kind).length;
    const work = [[of("agent"), "agent"], [of("workflow"), "workflow"]].filter(([count]) => count)
      .map(([count, word]) => counted(count, word)).join(" and ");
    const open = live.sessions.length ? counted(live.sessions.length, "assistant") + " open" + (own ? "" : " then") : "";
    const words = [work && work + " running" + (own ? "" : " then"), open].filter(Boolean).join(" · ");
    return words && live.full ? "at least " + words : words;   // Assistants are sent first: with work they are all there.
  }

  function runBlock(name, own, live) {
    const block = element("div", "net-run");
    const title = element("h3", "", name || "This machine");
    if (own && name) title.append(element("span", "net-quiet", " (this machine)"));
    block.append(title);
    if (!live) {
      block.append(element("p", "net-run-head", "No news in the last 15 minutes."));
      return block;
    }
    const heard = Date.now() / 1000 - live.age;
    const head = [own ? "" : "Last news at " + clock(heard) + " (" + (live.age < 5 ? "a moment ago" : ago(heard)) + ")",
      totals(own, live)].filter(Boolean).join(" · ");
    if (head) block.append(element("p", "net-run-head", head.charAt(0).toUpperCase() + head.slice(1)));
    const rows = element("ul", "net-run-rows");
    for (const item of merged(live.work, ["kind", "name", "folder"])) {
      rows.append(runRow(said(item.name), item.count > 1 ? counted(item.count, item.kind) : item.kind, item,
        own ? stateBadge("ok", { ok: "Running" }) : element("span", "net-quiet", "Was running")));
    }
    for (const item of merged(live.sessions, ["client", "folder"])) {
      rows.append(runRow("Assistant", (item.client === "-" ? "name hidden" : said(item.client)) +
        (item.count > 1 ? ", " + item.count + " open" : ""), item, element("span", "net-quiet", own ? "Open" : "Was open")));
    }
    if (rows.children.length) block.append(rows);
    const say = (words) => block.append(element("p", "net-hint", words));
    if (!live.sessions.length && !live.work.length) say(own ? "No connected assistant is open." : "No connected assistant was open.");
    else if (!live.work.length) {
      say("No agent or workflow is shown. " + (own ? "Either none is running, or names are not set up on this machine."
                                                  : "Either none was running, or names are not set up there."));
    }
    if (live.full) say("Only the first 20 are listed; there may be more.");
    return block;
  }

  function running(report) {   // One block per machine name: a renewed certificate gives a member two table rows.
    const self = report.machine || {};
    $("net-running-key").hidden = HOSTED;
    for (const id of ["net-running-hint", "net-running-note"]) $(id).hidden = !HOSTED;
    $("net-running-each").hidden = !self.joined;   // In no network there is only this one.
    $("net-running-terms").hidden = self.forbiddenTerms !== null;   // Undefined before init: nothing can be named yet.
    const list = $("net-running-list");
    list.replaceChildren();
    if (!HOSTED) return;
    list.append(runBlock(self.name, true, report.here));
    const seen = new Set();
    for (const member of report.members || []) {
      if (member.state === "revoked" || seen.has(member.name)) continue;
      seen.add(member.name);
      list.append(runBlock(member.name, false, member.live));
    }
  }

  function show(target) {
    target.scrollIntoView({ block: "center" });
    target.focus({ preventScroll: true });
  }

  function facts(list, pairs) {
    list.replaceChildren();
    for (const [label, value] of pairs) list.append(element("dt", "", label), element("dd", "", value));
  }

  function machine(report) {
    const self = report.machine;
    $("net-machine-name").textContent = self.name;
    const tags = $("net-machine-tags");
    tags.replaceChildren(element("li", "net-tag", self.sharing ? "Accepts connections · " + self.mode + " at " + self.listen
                                                               : "Connects outward only"));
    if (self.sharing || self.serveRunning) {   // A machine that only connects outward needs no listener: nothing to say.
      const listener = element("li", "net-tag");
      listener.append(stateBadge(self.serveRunning ? "ok" : "offline", { ok: "Listener running", offline: "Listener stopped" }));
      tags.append(listener);
    }
    const known = new Set(report.members.map((member) => member.name)).size;
    const terms = self.forbiddenTerms;
    $("net-machine-meta").textContent = (known ? "In a network; knows " + number.format(known) + " other machine" +
      (known === 1 ? "" : "s") + "." : "In a network; no other machine known yet.") +
      (terms === null ? " It cannot share lessons until its list of forbidden terms is set." : "");
    facts($("net-machine-facts"), [["Own head", number.format(self.ownHead)],
      ["Network chain head", number.format(report.networkChainHead)],
      ["Network fingerprint", self.networkFingerprint || "unknown"],
      ["Forbidden terms", terms === null ? "not set (publishing off)" : number.format(terms)]]);
  }

  function kpis(report) {
    const list = report.members;
    const online = list.filter((member) => member.state === "ok").length;
    $("net-kpi-online").textContent = list.length ? number.format(online) + " / " + number.format(list.length) : "0";
    $("net-kpi-online-note").textContent = !list.length ? "none known yet" : list.length - online ? (list.length - online) + (list.length - online === 1 ? " needs" : " need") + " a look" : "all reachable";
    const today = list.reduce((sum, member) => sum + member.receivedToday, 0);
    const total = list.reduce((sum, member) => sum + member.receivedTotal, 0);
    $("net-kpi-today").textContent = number.format(today);
    $("net-kpi-today-note").textContent = number.format(total) + " in total";
    $("net-kpi-waiting").textContent = number.format(report.waiting.incoming + report.waiting.outgoing);
    $("net-kpi-waiting-note").textContent =
      number.format(report.waiting.incoming) + " incoming · " + number.format(report.waiting.outgoing) + " outgoing";
    const hour = Math.floor(Date.now() / 3600000) * 3600;
    const current = report.hourly.find((bucket) => bucket.hour === hour);
    const listens = report.machine.sharing || report.serve;
    const refused48 = report.hourly.reduce((sum, bucket) => sum + bucket.refused, 0);
    $("net-kpi-refused").textContent = listens ? number.format(current ? current.refused : 0) : "—";
    $("net-kpi-refused-note").textContent = listens ? number.format(refused48) + " in 48 h" : "this machine does not listen";
  }

  function hourly(report) {
    const bars = $("net-bars");
    bars.replaceChildren();
    const now = Math.floor(Date.now() / 3600000) * 3600;
    const byHour = new Map(report.hourly.map((bucket) => [bucket.hour, bucket]));
    const peak = Math.max(1, ...report.hourly.map((bucket) => bucket.accepted + bucket.refused));
    let accepted = 0, refused = 0, busiest = null;
    for (let index = 47; index >= 0; index -= 1) {
      const bucket = byHour.get(now - index * 3600) || { accepted: 0, refused: 0 };
      accepted += bucket.accepted;
      refused += bucket.refused;
      if (!busiest || bucket.accepted + bucket.refused > busiest.accepted + busiest.refused) {
        busiest = Object.assign({ hour: now - index * 3600 }, bucket);
      }
      const column = element("div", "net-bar");
      const bad = element("div", "net-bar-bad");
      const ok = element("div", "net-bar-ok");
      bad.style.height = (bucket.refused / peak) * 100 + "%";
      ok.style.height = (bucket.accepted / peak) * 100 + "%";
      column.append(bad, ok);
      bars.append(column);
    }
    const listens = report.machine.sharing || report.serve;
    let summary;
    if (!listens) summary = "This machine connects outward, so it receives no connections to count.";
    else if (!accepted && !refused) summary = "No connections in the last 48 hours.";
    else summary = number.format(accepted) + " accepted, " + number.format(refused) + " refused. Busiest hour " +
      new Date(busiest.hour * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) + " with " +
      number.format(busiest.accepted + busiest.refused) + ".";
    $("net-hourly-summary").textContent = summary;
    bars.setAttribute("aria-label", "Connections per hour, last 48 hours. " + summary);
    $("net-chart").hidden = !listens;
    $("net-legend").hidden = !listens;
  }

  function listener(report) {
    const serve = report.serve;
    facts($("net-serve"), !report.machine.sharing && !serve ? [["Listener", "None. This machine connects outward."]] : [
      ["Address", report.machine.listen ? report.machine.listen + " · " + report.machine.mode : "not set"],
      ["Started", serve ? ago(serve.started) : "never"],
      ["Connections since start", serve ? number.format(serve.connections) : "0"],
      ["Counters written", serve ? ago(serve.written) : "never"]]);
    $("net-slots").hidden = !serve;
    if (serve) {
      $("net-slots-text").textContent = serve.peakSlots + " of " + SLOTS + " connection slots";
      $("net-slots-fill").style.width = Math.min(100, (serve.peakSlots / SLOTS) * 100) + "%";
    }
  }

  function revoked(list) {
    const target = $("net-revoked");
    target.replaceChildren();
    for (const item of list) {
      const entry = element("li");
      entry.append(element("span", "net-mono", short(item.fingerprint, 16)),
        element("span", "net-quiet", " valid up to entry " + item.afterSeq));
      entry.title = item.fingerprint;
      target.append(entry);
    }
    $("net-revoked-count").textContent = String(list.length);
    $("net-revoked-empty").hidden = list.length > 0;
  }

  function render(report, note) {
    const unread = !report.configured && report.joined === true;   // In a network, but its files cannot be read.
    const alone = !unread && (!report.configured || !report.machine.joined);   // In no network: what to do, no figures.
    document.querySelector("main").classList.toggle("is-alone", alone);
    $("net-alone").hidden = !alone;
    document.querySelector("main").classList.toggle("is-unread", unread);
    if (unread) throw new Error("report not readable");   // load() says so.
    $("net-status").textContent = note || "Updated at " + clock(Date.now() / 1000) + ".";
    $("net-running").hidden = alone && !HOSTED;   // Without the key it could only name another page.
    running(report);
    if (alone) return;
    machine(report);
    kpis(report);
    members(report.members);
    window.PeerNetworkMap.render(report, { ago, states: STATES, openSelf: () => show($("net-machine-title")),
      openRow: (index) => show($("net-members").tBodies[0].rows[index]) });
    hourly(report);
    listener(report);
    revoked(report.revoked);
  }

  function takeKey() {   // As chat.js does: the key is stored for this tab and leaves the address bar.
    const match = KEY_IN_HASH.exec(location.hash);
    if (match) {
      sessionStorage.setItem(KEY_NAME, match[1]);
      history.replaceState(history.state, "", location.pathname);
    }
    const key = sessionStorage.getItem(KEY_NAME);
    $("net-back").href = key ? "/#k=" + key : "/";   // Also right when it is opened in another tab.
    $("net-settings").href = key ? "/#k=" + key + "&settings" : "/#settings";
    $("net-back").hidden = false;
  }

  function lock(locked) {   // Without a valid key: what to do, instead of the report's empty or old numbers.
    document.querySelector("main").classList.toggle("is-locked", locked);
    $("net-locked").hidden = !locked;
    if (locked) $("net-status").textContent = "No valid key.";
  }

  let checked = { at: 0, words: "" };   // This page's last check; another process may have made the newest one.

  async function ask(headers) {   // One exchange with the other machines; what to say about it.
    $("net-status").textContent = "Asking the other machines…";
    const response = await fetch("/api/settings/refresh", { method: "POST", cache: "no-store", body: "{}",
      headers: { ...headers, "Content-Type": "application/json" } });
    const now = Date.now();
    if (response.status === 401) return "";   // Without a valid key the report says so next.
    if (!response.ok) return "Updated at " + clock(now / 1000) + ". The other machines could not be asked; try again.";
    const answer = await response.json();
    if (!answer.contacted) return "";   // In no network: nothing to say about others.
    if (answer.recent) {
      return "Already checked less than 15 seconds ago." + (now - checked.at < 15000 ? " " + checked.words : "");
    }
    const reached = answer.contacted.length, all = reached + answer.offline.length;
    checked = { at: now, words: !reached ? "No other machine answered; this is the last news from them."
      : reached === all ? "All machines asked have answered."
      : number.format(reached) + " of " + number.format(all) + " machines answered." };
    return "Checked at " + clock(now / 1000) + ". " + checked.words;
  }

  async function load(event) {
    const button = $("net-refresh");
    const pressed = document.activeElement === button;   // A disabled button loses the focus: it is given back.
    const main = document.querySelector("main");
    button.disabled = true;
    main.setAttribute("aria-busy", "true");
    $("net-status").textContent = "Loading…";
    try {
      const key = HOSTED ? sessionStorage.getItem(KEY_NAME) : null;
      const headers = key ? { "X-Peer-Chat-Key": key } : {};
      const note = key && event ? await ask(headers) : "";
      const response = await fetch("/api/status", { cache: "no-store", headers });
      lock(response.status === 401);
      if (response.status === 401) return;
      if (!response.ok) throw new Error("status " + response.status);
      render(await response.json(), note);
    } catch (error) {
      $("net-status").textContent = "Could not read the peer status. Try Refresh.";
    } finally {
      button.disabled = false;
      main.removeAttribute("aria-busy");
      if (pressed) ($("net-locked").hidden ? button : $("net-locked-title")).focus();
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    for (const id of ["net-alone-link", "net-settings"]) $(id).hidden = !HOSTED;   // `status --web` has no Settings.
    $("net-alone-words").hidden = HOSTED;
    if (HOSTED) {
      takeKey();
      window.addEventListener("hashchange", () => {   // A new link pasted into this tab changes only the fragment.
        if (KEY_IN_HASH.test(location.hash)) { takeKey(); load(); }
      });
    }
    $("net-refresh").addEventListener("click", load);
    load();
  });
})();
