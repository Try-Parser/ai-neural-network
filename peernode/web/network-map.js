"use strict";
// The network map on the status page: this machine in the centre, one dot per registered machine, plain SVG.
// Truth rule: this node knows only its own links, so every line starts at the centre; none joins two members.
// Fixed layout (same report and width, same picture), no timer, names as text only.
window.PeerNetworkMap = (function () {
  const SVG = "http://www.w3.org/2000/svg";
  const FRESH = 15 * 60;   // Seconds, store.OFFER_FRESH: how long the node takes a direct statement as current.
  const LINKS = { recent: 0, earlier: 1, relayed: 2, none: 3 };
  // Ellipses around the centre; a cell is the room one machine needs (its dot, and its name when names are shown).
  const NAMED = { cellX: 104, cellY: 60, firstX: 112, firstY: 92, stepX: 106, stepY: 62, stretch: 2, top: 26, bottom: 40 };
  const DOTS = { cellX: 40, cellY: 40, firstX: 50, firstY: 50, stepX: 42, stepY: 42, stretch: 40, top: 24, bottom: 24 };

  const CLEAR = 19;   // Pixels a line keeps from the middle of a machine it passes.
  const BENDS = [];   // How far a line leans at one and two thirds of its way, the straightest first.
  for (let first = -96; first <= 96; first += 12) for (let second = -96; second <= 96; second += 12) BENDS.push([first, second]);
  BENDS.sort((a, b) => Math.abs(a[0]) + Math.abs(a[1]) + Math.abs(a[0] - a[1]) - Math.abs(b[0]) - Math.abs(b[1]) - Math.abs(b[0] - b[1]));

  const TOO_MANY = "Too many machines to draw at this width; the table below lists them all.";

  let current = null;   // { report, tools } of the last render, drawn again when the width changes.
  let drawnWidth = 0;

  function shape(tag, attributes, className) {
    const node = document.createElementNS(SVG, tag);
    if (className) node.setAttribute("class", className);
    for (const [name, value] of Object.entries(attributes || {})) node.setAttribute(name, String(value));
    return node;
  }

  function linkOf(member) {
    if (member.lastDirect) return Date.now() / 1000 - member.lastDirect <= FRESH ? "recent" : "earlier";
    return member.lastExchange || member.live || member.head || member.hidden ? "relayed" : "none";
  }

  function machinesOf(members) {
    // The table has one row per certificate; a machine that renewed its certificate is still one dot.
    const byName = new Map();
    members.forEach((member, row) => {
      const known = byName.get(member.name);
      if (!known || known.member.certificateRevoked || !member.certificateRevoked) {
        byName.set(member.name, { member, row, link: linkOf(member) });
      }
    });
    const order = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
    return [...byName.values()].sort((a, b) => LINKS[a.link] - LINKS[b.link] || order(a.member.name, b.member.name));
  }

  // --- layout ---

  function ellipse(radiusX, radiusY, kind) {   // Its length counted in cells, sampled from the top.
    const steps = 720, lengths = [0], start = -Math.PI / 2;
    const at = (index) => [radiusX * Math.cos(start + index * 2 * Math.PI / steps),
                           radiusY * Math.sin(start + index * 2 * Math.PI / steps)];
    let last = at(0);
    for (let index = 1; index <= steps; index += 1) {
      const next = at(index);
      lengths.push(lengths[index - 1] + Math.max(Math.abs(next[0] - last[0]) / kind.cellX, Math.abs(next[1] - last[1]) / kind.cellY));
      last = next;
    }
    const total = lengths[steps];
    const point = (part) => {
      const wanted = (((part % 1) + 1) % 1) * total;
      let index = 0;
      while (lengths[index] < wanted) index += 1;
      return at(index);
    };
    return { room: Math.max(1, Math.floor(total * 0.92)), point };
  }

  function rings(kind, width, count) {
    const widest = Math.max(1, Math.floor((width / 2 - kind.cellX / 2 - kind.firstX) / kind.stepX) + 1);
    const build = (number, stretch) => {
      const outer = kind.firstX + (number - 1) * kind.stepX;
      const wide = Math.min(1.7, Math.max(0.5, (width / 2 - kind.cellX / 2) / outer));
      return Array.from({ length: number }, (_, index) => ellipse(
        (kind.firstX + index * kind.stepX) * wide, (kind.firstY + index * kind.stepY) * stretch, kind));
    };
    const fits = (list) => list.reduce((sum, ring) => sum + ring.room, 0) >= count;
    for (let number = 1; number <= widest; number += 1) {
      const list = build(number, 1);
      if (fits(list)) return { list, reach: kind.firstY + (number - 1) * kind.stepY };
    }
    for (let stretch = 1.1; stretch <= kind.stretch; stretch += 0.1) {
      const list = build(widest, stretch);
      if (fits(list)) return { list, reach: (kind.firstY + (widest - 1) * kind.stepY) * stretch };
    }
    return null;
  }

  function layout(width, count) {
    let kind = NAMED, found = rings(NAMED, width, count);
    if (!found) {
      kind = DOTS;
      found = rings(DOTS, width, count);
    }
    if (!found) return null;   // Hundreds of machines in a very narrow window: no picture has room for them.
    const room = found.list.reduce((sum, ring) => sum + ring.room, 0);
    const share = found.list.map((ring) => Math.floor(count * ring.room / room));
    let left = count - share.reduce((sum, value) => sum + value, 0);
    for (let index = share.length - 1; left > 0 && index >= 0; index -= 1) {
      const more = Math.min(left, found.list[index].room - share[index]);
      share[index] += more;
      left -= more;
    }
    const points = [];
    found.list.forEach((ring, index) => {
      const turn = share[index] < 3 ? 0.25 : index % 2 ? 0.5 / share[index] : 0;   // One or two machines sit beside.
      for (let slot = 0; slot < share[index]; slot += 1) points.push(ring.point(turn + slot / share[index]));
    });
    const reach = count ? found.reach : 34;
    return { names: kind === NAMED, points, centre: [width / 2, reach + kind.top], height: 2 * reach + kind.top + kind.bottom };
  }

  function route(from, to, others) {
    // A straight line that runs behind another machine would look like a link between the two, so it bends around it.
    const long = Math.hypot(to[0] - from[0], to[1] - from[1]);
    const ahead = [(to[0] - from[0]) / long, (to[1] - from[1]) / long];
    const at = (along, aside) => [from[0] + ahead[0] * along - ahead[1] * aside, from[1] + ahead[1] * along + ahead[0] * aside];
    // The machines beside the way, as distances along it and aside from it.
    const near = others.filter((point) => point !== to).map((point) => {
      const x = point[0] - from[0], y = point[1] - from[1];
      return [x * ahead[0] + y * ahead[1], y * ahead[0] - x * ahead[1]];
    }).filter(([along, aside]) => along > -CLEAR && along < long + CLEAR && Math.abs(aside) < 90);
    let best = null;
    for (const [first, second] of BENDS) {
      let clear = Infinity;
      for (let part = 0.03; part < 1 && (!best || clear > best.clear); part += 0.03) {
        const rest = 1 - part, one = 3 * rest * rest * part, two = 3 * rest * part * part;
        const along = long * (one / 3 + two * 2 / 3 + part ** 3), aside = first * one + second * two;
        for (const point of near) clear = Math.min(clear, Math.hypot(point[0] - along, point[1] - aside));
      }
      if (!best || clear > best.clear) best = { clear, pulls: [at(long / 3, first), at(long * 2 / 3, second)] };
      if (best.clear >= CLEAR) break;
    }
    const text = (point) => point.map((value) => value.toFixed(1)).join(" ");
    return "M" + text(from) + "C" + [...best.pulls, to].map(text).join(" ");
  }

  // --- marks ---

  function mark(member, link) {   // The outline tells the state without colour; the legend draws the same marks.
    const unheard = link === "none" && member.state === "ok";   // Never tried or heard: its state is not known.
    const group = shape("g", {}, "net-map-mark net-map-" + (unheard ? "unheard" : member.state));
    group.append(shape("circle", { r: member.address ? 17 : 13 }, "net-map-clear"));
    if (member.address) group.append(shape("circle", { r: 15.5 }, "net-map-listens"));
    if (unheard) {
      group.append(shape("circle", { r: 10 }, "net-map-hollow"));
    } else if (member.state === "offline") {
      group.append(shape("circle", { r: 10 }, "net-map-hollow"), shape("path", { d: "M-5 0H5" }, "net-map-stroke"));
    } else if (member.state === "forked" || member.state === "flooding") {
      group.append(shape("path", { d: "M0 -11.5L11.5 8.5H-11.5Z" }, "net-map-body"),
        shape("path", { d: "M0 -4.5V2M0 5V5.4" }, "net-map-glyph"));
    } else if (member.state === "revoked") {
      group.append(shape("rect", { x: -10, y: -10, width: 20, height: 20, rx: 2 }, "net-map-body"),
        shape("path", { d: "M-4.5 -4.5L4.5 4.5M4.5 -4.5L-4.5 4.5" }, "net-map-glyph"));
    } else {
      group.append(shape("circle", { r: 11 }, "net-map-body"));
      if (member.live && member.live.sessionCount) {
        const count = shape("text", { y: 4 }, "net-map-count");
        count.textContent = String(member.live.sessionCount);
        group.append(count);
      }
    }
    if (member.live && member.live.busy) group.append(shape("path", { d: "M12 -18L18 -12L12 -6L6 -12Z" }, "net-map-busy"));
    if (member.offer && member.offer.state === "open") {
      group.append(shape("path", { d: "M6 6H18V14H12L8 18V14H6Z" }, "net-map-open"));
    }
    return group;
  }

  function selfMark() {
    const group = shape("g", {}, "net-map-mark net-map-self");
    group.append(shape("circle", { r: 20 }, "net-map-clear"), shape("circle", { r: 18 }, "net-map-self-ring"),
      shape("circle", { r: 12 }, "net-map-self-body"));
    return group;
  }

  function label(group, text) {   // Cut in the middle: machine names often differ only at the end.
    const letters = Array.from(String(text));
    const node = shape("text", { y: 31 }, "net-map-name");
    group.append(node);
    node.textContent = letters.join("");
    for (let keep = Math.min(14, letters.length - 1); keep > 1 && node.getComputedTextLength() > NAMED.cellX - 6; keep -= 1) {
      const head = Math.ceil(keep * 0.6);
      node.textContent = letters.slice(0, head).join("") + "\u2026" + letters.slice(letters.length - (keep - head)).join("");
    }
  }

  // --- words ---

  function facts(machine, tools) {
    const member = machine.member;
    const links = { recent: "Exchanged directly " + tools.ago(member.lastDirect),
      earlier: "Last exchanged directly " + tools.ago(member.lastDirect),
      relayed: "Known only through other machines", none: "Registered, nothing heard from it yet" };
    const words = [links[machine.link]];
    if (machine.link === "none" && member.state === "ok") return words;
    words.unshift(tools.states[member.state] || member.state);
    words.push(member.address ? "Accepts connections" : "Connects outward");
    if (member.live) {
      words.push((member.live.busy ? "Busy" : "Idle") + ", " + member.live.sessionCount +
        (member.live.sessionCount === 1 ? " session" : " sessions"));
    } else words.push("No live status");
    const offers = { open: "Open for prompts", limited: "At its usage limit", off: "Not open for prompts" };
    if (member.offer && offers[member.offer.state]) words.push(offers[member.offer.state]);
    return words;
  }

  function summary(machines) {
    if (!machines.length) return "No other machines known yet. They appear after the first exchange.";
    const count = (link) => machines.filter((machine) => machine.link === link).length;
    const parts = [[count("recent"), "exchanged directly in the last 15 minutes"], [count("earlier"), "directly before that"],
      [count("relayed"), "known only through other machines"], [count("none"), "not heard from yet"]];
    const troubled = machines.filter((machine) => machine.member.state !== "ok").length;
    return machines.length + (machines.length === 1 ? " other machine: " : " other machines: ") +
      parts.filter((part) => part[0]).map((part) => part.join(" ")).join(", ") + "." +
      (troubled ? " " + troubled + (troubled === 1 ? " needs a look." : " need a look.") : "");
  }

  // --- drawing ---

  function draw() {
    const { report, tools } = current;
    const svg = document.getElementById("net-map");
    const detail = document.getElementById("net-map-detail");
    drawnWidth = svg.parentNode.clientWidth;
    const machines = machinesOf(report.members);
    const place = layout(drawnWidth, machines.length);
    const focused = svg.contains(document.activeElement) ? document.activeElement.dataset.key : null;
    svg.replaceChildren();
    svg.toggleAttribute("hidden", !place);
    if (!place) {
      detail.textContent = detail.dataset.hint = TOO_MANY;
      document.getElementById("net-map-summary").textContent = summary(machines);
      return;
    }
    for (const [name, value] of [["width", drawnWidth], ["height", place.height],
                                 ["viewBox", "0 0 " + drawnWidth + " " + place.height]]) svg.setAttribute(name, String(value));
    svg.setAttribute("aria-label", "Network map. " + summary(machines));
    const lines = shape("g", { "aria-hidden": "true" });
    svg.append(lines);
    const items = [];

    function put(x, y, key, picture, name, words, line, open) {
      const item = shape("g", { transform: "translate(" + x.toFixed(1) + " " + y.toFixed(1) + ")", role: "option",
        tabindex: -1, "aria-selected": "false", "data-key": key, "aria-label": name + ". " + words.join(". ") + "." }, "net-map-node");
      item.append(shape("circle", { r: key === "self" ? 23 : 20 }, "net-map-hit"), picture);
      svg.append(item);
      if (place.names) label(item, key === "self" ? "This machine" : name);
      const show = (on) => {
        if (line) line.classList.toggle("net-map-on", on);
        const strong = document.createElement("bdi");   // A name in another writing direction stays inside.
        strong.textContent = name;
        if (on) detail.replaceChildren(strong, " " + words.join(" · "));
        else detail.textContent = detail.dataset.hint;
      };
      item.addEventListener("pointerenter", () => show(true));
      item.addEventListener("pointerleave", () => show(false));
      item.addEventListener("focus", () => { select(items.indexOf(item)); show(true); });
      item.addEventListener("blur", () => show(false));
      item.addEventListener("click", open);
      item.addEventListener("keydown", (event) => {
        const at = items.indexOf(item);
        const next = { ArrowRight: at + 1, ArrowDown: at + 1, ArrowLeft: at - 1, ArrowUp: at - 1, Home: 0,
          End: items.length - 1 }[event.key];
        if (event.key === "Enter" || event.key === " ") open();
        else if (next === undefined) return;
        else items[Math.min(items.length - 1, Math.max(0, next))].focus();
        event.preventDefault();
      });
      items.push(item);
    }

    function select(chosen) {   // One Tab stop for the whole map; the arrow keys move inside it.
      items.forEach((item, index) => {
        item.setAttribute("tabindex", index === chosen ? "0" : "-1");
        item.setAttribute("aria-selected", index === chosen ? "true" : "false");
      });
    }

    const [middleX, middleY] = place.centre;
    put(middleX, middleY, "self", selfMark(), report.machine.name || "Not joined",
      ["This machine", report.machine.sharing ? "Accepts connections" : "Connects outward"], null, tools.openSelf);
    const spots = place.points.map(([x, y]) => [middleX + x, middleY + y]);
    machines.forEach((machine, index) => {
      const [x, y] = spots[index];
      let line = null;
      if (machine.link !== "none") {
        line = shape("path", { d: route(place.centre, spots[index], spots) }, "net-map-link net-map-link-" + machine.link);
        lines.append(line);
      }
      put(x, y, "row-" + machine.row, mark(machine.member, machine.link), machine.member.name, facts(machine, tools), line,
        () => tools.openRow(machine.row));
    });
    select(0);
    detail.dataset.hint = "Point at a machine for its details, or press Tab and then the arrow keys. Select it to go to its row.";
    detail.textContent = detail.dataset.hint;
    document.getElementById("net-map-summary").textContent = summary(machines) +
      (place.names || !machines.length ? "" : " Names are left out here to save space.");
    const again = focused && items.find((item) => item.dataset.key === focused);
    if (again) again.focus({ preventScroll: true });
  }

  function legend() {
    const list = document.getElementById("net-map-legend");
    if (list.childElementCount) return;
    const line = (link) => shape("line", { x1: -17, y1: 0, x2: 17, y2: 0 }, "net-map-link net-map-link-" + link);
    const plain = { state: "ok" };
    const rows = [[line("recent"), "Exchanged directly, last 15 min"], [line("earlier"), "Exchanged directly, longer ago"],
      [line("relayed"), "Known only through others"], [mark(plain, "none"), "Not heard from yet"],
      [selfMark(), "This machine"], [mark(plain), "OK"], [mark({ state: "offline" }), "Offline: last try failed"],
      [mark({ state: "forked" }), "Forked or flooding"], [mark({ state: "revoked" }), "Revoked"],
      [mark({ state: "ok", address: "x" }), "Outer ring: accepts connections"],
      [mark({ state: "ok", live: { sessionCount: 2 } }), "Number: open sessions"],
      [mark({ state: "ok", live: { busy: true } }), "Diamond: busy"],
      [mark({ state: "ok", offer: { state: "open" } }), "Bubble: open for prompts"]];
    for (const [picture, words] of rows) {
      const sample = shape("svg", { width: 36, height: 36, viewBox: "-20 -20 40 40", "aria-hidden": "true" });
      sample.append(picture);
      const item = document.createElement("li");
      item.append(sample, words);
      list.append(item);
    }
  }

  function render(report, tools) {
    const card = document.getElementById("net-map-card");
    const first = !current;
    current = { report, tools };
    card.hidden = false;
    legend();
    draw();
    if (first) {
      new ResizeObserver(() => {
        if (document.getElementById("net-map").parentNode.clientWidth !== drawnWidth) draw();
      }).observe(document.getElementById("net-map").parentNode);
    }
  }

  return { render };
})();
