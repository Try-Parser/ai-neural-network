// Peer chat page, answers as Markdown: a small parser that builds DOM nodes from fixed tag names and textContent only.
// No markup string is ever parsed. The only attributes set are href, rel and target on links, and href only after the
// address starts with http:// or https://. Images show their alt text. Anything it does not know stays as text.
'use strict';

const renderMarkdown = (() => {
  const EMPHASIS_REACH = 4096;   // A closing ** or * further away than this is not looked for (bounded work).
  const LINK_TEXT_REACH = 1000;
  const URL_REACH = 2048;
  const MAX_DEPTH = 4;   // Blockquotes inside blockquotes, and emphasis inside emphasis.
  const SCAN_BUDGET = 200000;   // indexOf steps for closing emphasis marks per render; then marks stay plain text.
  const MAX_TABLE_COLUMNS = 64;   // A wider header row is drawn as a paragraph.
  const MAX_TABLE_CELLS = 10000;   // Rows stop once rows x columns would pass this; later lines are paragraphs.
  const WEB_ADDRESS = /^https?:\/\/[^\s<>"'`]+$/i;
  const BARE_URL = /https?:\/\/[^\s<>"'`]+/gi;
  const FENCE = /^( {0,3})(`{3,})(.*)$/;
  const HEADING = /^ {0,3}(#{1,3})[ \t]+(.*)$/;
  const RULE = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/;
  const QUOTE = /^ {0,3}> ?(.*)$/;
  const ITEM = /^( *)([-*]|\d{1,9}[.)])[ \t]+(.*)$/;
  const ESCAPABLE = '\\`*_{}[]()#+-.!|>~<';
  let scanLeft = 0;   // What is left of SCAN_BUDGET in the current render call.

  const make = (name, text) => {   // name is always a literal from this file.
    const node = document.createElement(name);
    if (text !== undefined) node.textContent = text;
    return node;
  };

  function safeLink(address) {   // A web address only: javascript:, data:, relative and the rest return null.
    if (address.length > URL_REACH || !WEB_ADDRESS.test(address)) return null;
    let parsed;
    try { parsed = new URL(address); } catch (error) { return null; }
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return null;
    if (parsed.username || parsed.password || address.includes('\\')) return null;   // A user name hides the real host.
    const link = make('a');
    link.setAttribute('href', address);
    link.setAttribute('rel', 'noopener noreferrer');
    link.setAttribute('target', '_blank');
    return link;
  }

  function trimUrl(address) {   // Sentence punctuation after a bare address is not part of it.
    let end = address.length;
    while (end > 0 && '.,;:!?'.includes(address[end - 1])) end -= 1;
    let open = 0;
    let close = 0;
    for (let at = 0; at < end; at += 1) {   // One count, then drop unmatched closing brackets from the end.
      if (address[at] === '(') open += 1; else if (address[at] === ')') close += 1;
    }
    while (end > 0 && address[end - 1] === ')' && open < close) { end -= 1; close -= 1; }
    return address.slice(0, end);
  }

  function appendText(parent, text) {   // Bare web addresses become links; the rest is text.
    let last = 0;
    BARE_URL.lastIndex = 0;
    for (let match; (match = BARE_URL.exec(text));) {
      if (match[0].length > URL_REACH) continue;   // Too long to be a link: stays text.
      const address = trimUrl(match[0]);
      const link = safeLink(address);
      if (!link) continue;
      if (match.index > last) parent.append(text.slice(last, match.index));
      link.textContent = address;
      parent.append(link);
      last = match.index + address.length;
      BARE_URL.lastIndex = last;
    }
    if (last < text.length) parent.append(text.slice(last));
  }

  const isSpace = (character) => character === undefined || /\s/.test(character);
  const isWord = (character) => character !== undefined && /[\p{L}\p{N}]/u.test(character);

  // The closing delimiter of an emphasis run: not after a space, and for _ not inside a word.
  function closer(text, marker, from, missing) {
    if (missing.has(marker) || scanLeft < 0) return -1;
    const limit = Math.min(text.length, from + EMPHASIS_REACH);
    for (let at = text.indexOf(marker, from); at >= 0 && at < limit; at = text.indexOf(marker, at + 1)) {
      scanLeft -= 1;
      if (scanLeft < 0) return -1;   // The render's scan budget is spent: this mark stays text.
      if (at === from || isSpace(text[at - 1])) continue;
      if (marker[0] === '_' && isWord(text[at + marker.length])) continue;
      if (marker.length === 1 && text[at + 1] === marker) { at += 1; continue; }   // Part of a ** run.
      return at;
    }
    if (text.indexOf(marker, from) < 0) missing.add(marker);   // None left: later openers give up at once.
    return -1;
  }

  function linkParts(text, at) {   // [label](address) starting at text[at] === '['; null when it is not one.
    const span = text.slice(at, at + LINK_TEXT_REACH + URL_REACH);   // Bounded: no scan to the end per '['.
    const close = span.indexOf('](', 1);
    if (close < 0 || close > LINK_TEXT_REACH || span.slice(1, close).includes('\n')) return null;
    const end = span.indexOf(')', close + 2);
    if (end < 0) return null;
    const address = span.slice(close + 2, end).trim();
    if (!address || /\s/.test(address)) return null;
    return {label: span.slice(1, close), address, end: at + end + 1};
  }

  // Inline syntax into parent: code, links, images (alt text), bold, italic, escapes, bare addresses, line breaks.
  function inline(parent, text, depth = 0, inLink = false) {
    let plain = '';
    const missing = new Set();   // Delimiters with no occurrence left in text (keeps work linear on stray marks).
    const flush = () => {
      if (!plain) return;
      if (inLink) parent.append(plain); else appendText(parent, plain);
      plain = '';
    };
    for (let at = 0; at < text.length;) {
      const character = text[at];
      if (character === '\\' && ESCAPABLE.includes(text[at + 1] || ' ')) {
        plain += text[at + 1];
        at += 2;
      } else if (character === '\n') {
        flush();
        parent.append(make('br'));
        at += 1;
      } else if (character === '`') {
        let run = 1;
        while (text[at + run] === '`') run += 1;
        const fence = '`'.repeat(run);
        let end = missing.has(fence) ? -1 : text.indexOf(fence, at + run);
        while (end >= 0 && text[end + run] === '`') end = text.indexOf(fence, end + run + 1);
        if (end < 0) { missing.add(fence); plain += fence; at += run; continue; }
        let code = text.slice(at + run, end).replace(/\n/g, ' ');
        if (code.length > 1 && code.startsWith(' ') && code.endsWith(' ') && code.trim()) code = code.slice(1, -1);
        flush();
        parent.append(make('code', code));
        at = end + run;
      } else if (character === '!' && text[at + 1] === '[' && linkParts(text, at + 1)) {
        const parts = linkParts(text, at + 1);   // Never an image: its alt text, as text.
        plain += parts.label;
        at = parts.end;
      } else if (character === '[' && !inLink && linkParts(text, at)) {
        const parts = linkParts(text, at);
        const link = safeLink(parts.address);
        if (!link) { plain += text.slice(at, parts.end); at = parts.end; continue; }   // Any other address: as typed.
        flush();
        inline(link, parts.label, depth + 1, true);
        parent.append(link);
        at = parts.end;
      } else if (character === '<' && /^<https?:\/\/[^\s<>]+>/i.test(text.slice(at, at + URL_REACH + 2))) {
        const end = text.indexOf('>', at);
        const address = text.slice(at + 1, end);
        const link = safeLink(address);
        if (!link) { plain += text.slice(at, end + 1); at = end + 1; continue; }
        flush();
        link.textContent = address;
        parent.append(link);
        at = end + 1;
      } else if ((character === '*' || character === '_') && depth < MAX_DEPTH) {
        const double = text[at + 1] === character;
        const marker = double ? character + character : character;
        const opens = !isSpace(text[at + marker.length]) && !(character === '_' && isWord(text[at - 1]));
        const end = opens ? closer(text, marker, at + marker.length, missing) : -1;
        if (end < 0) { plain += marker; at += marker.length; continue; }
        flush();
        const node = make(double ? 'strong' : 'em');
        inline(node, text.slice(at + marker.length, end), depth + 1, inLink);
        parent.append(node);
        at = end + marker.length;
      } else {
        plain += character;
        at += 1;
      }
    }
    flush();
  }

  function cells(line) {   // | a | b | into ['a', 'b']; a \| stays in its cell.
    let row = line.trim();
    if (row.startsWith('|')) row = row.slice(1);
    if (row.endsWith('|') && !row.endsWith('\\|')) row = row.slice(0, -1);
    const out = [''];
    for (let at = 0; at < row.length; at += 1) {
      if (row[at] === '\\' && row[at + 1] === '|') { out[out.length - 1] += '|'; at += 1; }
      else if (row[at] === '|') out.push('');
      else out[out.length - 1] += row[at];
    }
    return out.map((cell) => cell.trim());
  }

  const isTableRule = (line) => line.includes('-') && cells(line).every((cell) => /^:?-+:?$/.test(cell));

  function tableStart(lines, at) {   // A header row with a | and at most MAX_TABLE_COLUMNS cells, then a --- rule.
    return lines[at].includes('|') && at + 1 < lines.length && isTableRule(lines[at + 1]) &&
      cells(lines[at]).length <= MAX_TABLE_COLUMNS;
  }

  function table(lines, start) {   // A header row, its --- rule, then every following line that holds a |.
    const head = cells(lines[start]);
    const wrap = make('div');   // The only div drawn: it lets a wide table scroll sideways (chat.css .md div).
    const grid = make('table');
    const top = make('thead');
    const headRow = make('tr');
    for (const cell of head) { const th = make('th'); inline(th, cell); headRow.append(th); }
    top.append(headRow);
    const body = make('tbody');
    let at = start + 2;
    for (let rows = 1; at < lines.length && lines[at].includes('|') && lines[at].trim() &&
         rows * head.length <= MAX_TABLE_CELLS; at += 1, rows += 1) {
      const row = make('tr');
      const values = cells(lines[at]);
      for (let index = 0; index < head.length; index += 1) {
        const td = make('td');
        inline(td, values[index] || '');
        row.append(td);
      }
      body.append(row);
    }
    grid.append(top, body);
    wrap.append(grid);
    return [wrap, at];
  }

  const isBlank = (character) => character === ' ' || character === '\t';

  function heading(level, raw) {   // Closing #s and trailing blanks dropped by index (no backtracking regex).
    let end = raw.length;
    while (end > 0 && isBlank(raw[end - 1])) end -= 1;
    let hashes = end;
    while (hashes > 0 && raw[hashes - 1] === '#') hashes -= 1;
    if (hashes < end && (hashes === 0 || isBlank(raw[hashes - 1]))) end = hashes;
    while (end > 0 && isBlank(raw[end - 1])) end -= 1;
    const node = make(level === 1 ? 'h4' : level === 2 ? 'h5' : 'h6');   // Below the page's h3 "Answer".
    inline(node, raw.slice(0, end));
    return node;
  }

  // A list from lines[start]; items indented 2+ spaces more than the first go one level down (no deeper).
  function list(lines, start) {
    const first = ITEM.exec(lines[start]);
    const base = first[1].length;
    const ordered = /\d/.test(first[2]);
    const root = make(ordered ? 'ol' : 'ul');
    if (ordered && Number.parseInt(first[2], 10) !== 1) root.start = Number.parseInt(first[2], 10);
    let item = null;
    let sub = null;
    let at = start;
    const addTo = (target, text) => {
      if (target.lastChild && target.lastChild.nodeName !== 'UL' && target.lastChild.nodeName !== 'OL') {
        target.append(make('br'));
      }
      inline(target, text);
    };
    while (at < lines.length) {
      const line = lines[at];
      const match = ITEM.exec(line);
      if (!line.trim()) {   // A blank line ends the list unless another item of it follows.
        let next = at + 1;
        while (next < lines.length && !lines[next].trim()) next += 1;
        const after = next < lines.length && ITEM.exec(lines[next]);
        if (!after || after[1].length < base || /\d/.test(after[2]) !== ordered && after[1].length <= base + 1) break;
        at = next;
        continue;
      }
      if (FENCE.test(line)) break;   // A code block inside a list ends it; a later item starts a new list.
      if (match && match[1].length >= base + 2 && item) {
        const subOrdered = /\d/.test(match[2]);
        if (!sub || (sub.nodeName === 'OL') !== subOrdered) {
          sub = make(subOrdered ? 'ol' : 'ul');
          item.append(sub);
        }
        const child = make('li');
        inline(child, match[3]);
        sub.append(child);
      } else if (match && match[1].length <= base + 1) {
        if (/\d/.test(match[2]) !== ordered) break;
        item = make('li');
        sub = null;
        inline(item, match[3]);
        root.append(item);
      } else if (item && (/^\s/.test(line) || !blockStart(lines, at))) {
        addTo(sub && sub.lastChild ? sub.lastChild : item, line.trim());   // A continuation line of the item.
      } else {
        break;
      }
      at += 1;
    }
    return [root, at];
  }

  function blockStart(lines, at) {   // Does lines[at] start a block other than a paragraph?
    const line = lines[at];
    return FENCE.test(line) || HEADING.test(line) || RULE.test(line) || QUOTE.test(line) || ITEM.test(line) ||
      tableStart(lines, at);
  }

  function fenced(lines, start) {   // To the closing fence, or to the end while the answer is still streaming.
    const [, indent, fence] = FENCE.exec(lines[start]);
    const code = [];
    let at = start + 1;
    for (; at < lines.length; at += 1) {
      const closing = /^ {0,3}(`{3,})[ \t]*$/.exec(lines[at]);
      if (closing && closing[1].length >= fence.length) { at += 1; break; }
      let line = lines[at];
      for (let strip = 0; strip < indent.length && line.startsWith(' '); strip += 1) line = line.slice(1);
      code.push(line);
    }
    const pre = make('pre');
    pre.append(make('code', code.join('\n')));
    return [pre, at];
  }

  function blocks(parent, lines, depth) {
    for (let at = 0; at < lines.length;) {
      const line = lines[at];
      let match;
      if (!line.trim()) { at += 1; continue; }
      if (FENCE.test(line) && !(FENCE.exec(line)[3].includes('`'))) {
        const [node, next] = fenced(lines, at);
        parent.append(node);
        at = next;
      } else if ((match = HEADING.exec(line))) {
        parent.append(heading(match[1].length, match[2]));
        at += 1;
      } else if (RULE.test(line)) {
        parent.append(make('hr'));
        at += 1;
      } else if (QUOTE.test(line) && depth < MAX_DEPTH) {
        const inner = [];
        for (; at < lines.length && (match = QUOTE.exec(lines[at])); at += 1) inner.push(match[1]);
        const quote = make('blockquote');
        blocks(quote, inner, depth + 1);
        parent.append(quote);
      } else if (ITEM.test(line)) {
        const [node, next] = list(lines, at);
        parent.append(node);
        at = next;
      } else if (tableStart(lines, at)) {
        const [node, next] = table(lines, at);
        parent.append(node);
        at = next;
      } else {   // A paragraph: lines up to a blank line or the start of another block; each line break kept.
        const text = [line.trim()];
        for (at += 1; at < lines.length && lines[at].trim() && !blockStart(lines, at); at += 1) text.push(lines[at].trim());
        const paragraph = make('p');
        inline(paragraph, text.join('\n'));
        parent.append(paragraph);
      }
    }
  }

  // Replaces box's children with source drawn as Markdown.
  return function render(box, source) {
    const fragment = document.createDocumentFragment();
    scanLeft = SCAN_BUDGET;
    blocks(fragment, String(source || '').replace(/\r\n?|[\u2028\u2029]/g, '\n').split('\n'), 0);
    box.replaceChildren(fragment);
  };
})();
