// Peer chat page, drawing: messages, the caption naming the machine that answered, and the failure line.
// Text goes in with textContent only, never as markup (answers through renderMarkdown in chat-md.js, which builds nodes
// the same way); icons are fixed strings from this file, never page data.
'use strict';

const SVG = 'http://www.w3.org/2000/svg';
const ICONS = {
  trash: ['M4 7h16', 'M10 11v6M14 11v6', 'M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12', 'M9 7V4h6v3'],
  alert: ['M12 3l9.5 17h-19z', 'M12 10v4', 'M12 17.5v.01'],
  pause: ['M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18z', 'M10 9v6M14 9v6'],
  send: ['M12 19V5', 'M6 11l6-6 6 6'],
  stop: ['M8 8h8v8H8z'],
  search: ['M11 4a7 7 0 1 0 0 14a7 7 0 0 0 0-14z', 'M20 20l-4-4'],
};

function icon(paths) {
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('aria-hidden', 'true');
  for (const d of paths) {
    const path = document.createElementNS(SVG, 'path');
    path.setAttribute('d', d);
    svg.append(path);
  }
  return svg;
}

function tag(text) {
  const node = document.createElement('span');
  node.className = 'tag';
  node.textContent = text;
  return node;
}

const named = (name, here) => name + (name === here ? ' (this machine)' : '');

// Who read the chat and who answered: every machine the stream named (a member reads the whole chat even when it
// answers busy), the one that wrote the text last; "AI" only on AI text. Above the card: the members this machine's
// own run asked (ask_machine) and, on the search card, the members that read the chat. After a reload only the
// answerer is known.
function caption(node, message, here) {
  const line = node.querySelector('.msg-who');
  const others = (message.sent || []).filter((name) => name !== message.machine).map((name) => named(name, here));
  const also = node.querySelector('.msg-also');
  const above = [];
  if ((message.asked || []).length) above.push('Asked ' + message.asked.join(', '));
  if (message.role === 'search' && others.length) above.push('Also sent to ' + others.join(', '));
  also.textContent = above.join('; ');
  also.hidden = !also.textContent;
  line.replaceChildren();
  const dots = node.querySelector('.waiting');   // No animated dots while the run waits for the owner.
  if (dots) dots.hidden = Boolean(message.approving);
  if (message.approving) {
    line.textContent = 'Waiting for your approval';
    return;
  }
  if (message.role === 'search') {
    line.append(icon(ICONS.search), 'Found in your network', ' · ', tag('not an AI answer, not checked'));
    return;
  }
  const sentTo = others.length ? 'Also sent to ' + others.join(', ') + '; ' : '';
  if (message.machine && (message.text || !message.status || message.status === 'ok')) {
    line.append(sentTo + (sentTo ? 'answered' : 'Answered') + ' by ' + named(message.machine, here));
  } else if (message.machine) {   // An older stored row: the machine that wrote no text.
    line.textContent = 'No answer from ' + named(message.machine, here);
  } else if (others.length) {   // Members read the chat; none wrote a word.
    line.textContent = 'Sent to ' + others.join(', ') + (message.status ? '; no answer' : '');
  } else {
    line.textContent = message.status ? 'No answer' : 'Finding a machine to answer...';
  }
  if (message.text) line.append(' · ', tag('AI'));
}

function article(message, here) {
  const node = document.createElement('article');
  const text = document.createElement('div');
  text.className = 'msg-text';
  if (message.role === 'user') {   // What you typed stays as typed.
    text.textContent = message.text;
    node.className = 'msg msg-user';
    const label = document.createElement('h3');
    label.className = 'sr-only';
    label.textContent = 'You said';
    node.append(label, text);
    return node;
  }
  node.className = 'msg ' + (message.role === 'search' ? 'msg-search' : 'msg-ai');
  text.classList.add('md');   // Answers and the search card are drawn as Markdown.
  renderMarkdown(text, message.text);
  const label = document.createElement('h3');
  label.className = 'sr-only';
  label.textContent = 'Answer';
  const also = document.createElement('p');   // Above the search card: the members that read the chat.
  also.className = 'msg-also';
  const body = document.createElement('div');
  body.className = 'msg-body';
  const who = document.createElement('p');
  who.className = 'msg-who';
  body.append(who, text);
  node.append(label, also, body);
  caption(node, message, here);
  return node;
}

// A stored row as the page draws it: 'local' answers carry this machine's name; 'auto' is a row no machine wrote.
function fromRow(row, here) {
  const machine = row.role === 'assistant' && row.target !== 'auto' ? (row.target === 'local' ? here : row.target) : '';
  return {role: row.role, machine, text: row.text, status: row.status};
}

function stateText(message) {
  const name = message.machine || 'The machine';
  switch (message.status) {
    case 'limited': return [name + ' reached its usage limit' + (message.until ? ' until ' +
      new Date(message.until * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}) : '') + '.', 'warn'];
    case 'busy': return [name + ' is answering another prompt. Try again in a moment.', 'warn'];
    case 'off': return [name + ' does not take prompts now.', 'warn'];
    case 'stopped': return ['You stopped this answer.', 'warn'];
    default: return ['The answer failed' + (message.reason ? ': ' + message.reason : '.'), 'bad'];
  }
}

// The failure line: what happened and the one next step. Try again sends the prompt again; the pick runs again.
function showState(node, message, retry) {
  const [text, tone] = stateText(message);
  const line = document.createElement('div');
  line.className = 'msg-state ' + tone;
  const words = document.createElement('span');
  words.textContent = text;
  line.append(icon(tone === 'bad' ? ICONS.alert : ICONS.pause), words);
  if (retry) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn';
    button.textContent = 'Try again';
    button.addEventListener('click', retry);
    line.append(button);
  }
  node.append(line);
}

function waiting(textBox) {
  const line = document.createElement('p');
  line.className = 'waiting';
  for (let index = 0; index < 3; index += 1) {
    const dot = document.createElement('span');
    dot.className = 'dot';
    line.append(dot);
  }
  textBox.append(line);
}

// Browser step approvals (section 21): one card per step the owner's own run wants to take in his Chrome. The card
// shows the step in plain words (from the node's pinned table) and the exact input the run sent; the nonce lives
// only in this card while it waits and goes with it.
const OUTCOMES = {approved: 'You approved this step.', refused: 'You refused this step; it did not run.',
  unanswered: 'Not answered; the step did not run.'};
const approvals = new Map();   // id -> {card, nonce, busy}

function cardLine(label, value, strong) {
  const row = document.createElement('div');
  row.className = 'approve-row';
  const name = document.createElement('dt');
  name.textContent = label;
  const text = document.createElement('dd');
  text.textContent = value;
  if (strong) text.classList.add('approve-strong');
  row.append(name, text);
  return row;
}

function showApproval(node, item) {
  const shown = item.card || {};
  const card = document.createElement('section');
  card.className = 'approve';
  card.setAttribute('role', 'group');
  const heading = document.createElement('h3');
  heading.className = 'approve-head';
  heading.id = 'approve-' + approvals.size + '-' + Date.now();
  heading.textContent = 'Approve this browser step?';
  heading.tabIndex = -1;   // Focus goes here, never to a button: typing must never answer a card.
  card.setAttribute('aria-labelledby', heading.id);
  const title = document.createElement('p');
  title.className = 'approve-title';
  title.textContent = shown.title || item.tool;
  card.append(heading, title);
  if (shown.warn) {
    const warn = document.createElement('p');
    warn.className = 'approve-warn';
    const words = document.createElement('span');
    words.textContent = shown.warn;
    warn.append(icon(ICONS.alert), words);
    card.append(warn);
  }
  const lines = document.createElement('dl');
  lines.className = 'approve-lines';
  for (const [label, value, strong] of shown.lines || []) lines.append(cardLine(label, value, strong));
  if (shown.tab) lines.append(cardLine('Tab', shown.tab));
  card.append(lines);
  const label = document.createElement('p');
  label.className = 'approve-label';
  label.textContent = 'Exact step the assistant sent';
  const input = document.createElement('pre');
  input.className = 'approve-input';
  input.tabIndex = 0;   // Scrollable by keyboard when long.
  input.setAttribute('aria-label', 'Exact step the assistant sent');
  input.textContent = JSON.stringify(item.input, null, 2);
  const actions = document.createElement('div');
  actions.className = 'approve-actions';
  const yes = document.createElement('button');
  yes.type = 'button';
  yes.className = 'btn btn-solid approve-yes';
  yes.textContent = 'Approve';
  const no = document.createElement('button');
  no.type = 'button';
  no.className = 'btn approve-no';
  no.textContent = 'Refuse';
  const status = document.createElement('p');
  status.className = 'approve-status';
  status.setAttribute('role', 'status');
  actions.append(yes, no);
  card.append(label, input, actions, status);
  const entry = {card, nonce: item.nonce, busy: false};
  approvals.set(item.id, entry);
  yes.addEventListener('click', () => answerApproval(item.id, true));
  no.addEventListener('click', () => answerApproval(item.id, false));
  node.append(card);
  yes.scrollIntoView({block: 'nearest'});
  if (document.activeElement !== $('prompt')) heading.focus({preventScroll: true});   // The composer keeps its focus.
  say('A browser step waits for your approval: ' + title.textContent + (shown.warn ? ' ' + shown.warn : ''));
}

async function answerApproval(id, yes) {
  const entry = approvals.get(id);
  if (!entry || entry.busy) return;   // Buttons stay focusable while the answer goes (focus never drops to the page).
  entry.busy = true;
  let text;
  try {
    const response = await api('/api/approve', {id, nonce: entry.nonce, yes});
    text = response.ok ? (yes ? 'Approved; the step runs now.' : 'Refused; the step does not run.')
      : 'This step was already answered or has ended.';
  } catch (error) {
    text = 'The answer could not be sent; the step does not run unless you approve it.';
    entry.busy = false;
  }
  if (approvals.get(id) === entry) entry.card.querySelector('.approve-status').textContent = text;
  if (entry.busy) endApproval(id, null);
}

// The card ends: its buttons and nonce go, one line says what happened, focus returns to the message box.
function endApproval(id, outcome) {
  const entry = approvals.get(id);
  if (!entry) return;
  approvals.delete(id);
  entry.nonce = '';
  const hadFocus = entry.card.contains(document.activeElement);
  const line = document.createElement('p');
  line.className = 'approve-done';
  line.textContent = (entry.card.querySelector('.approve-title').textContent) + ': ' + (OUTCOMES[outcome] ||
    entry.card.querySelector('.approve-status').textContent || OUTCOMES.unanswered);
  entry.card.replaceWith(line);
  if (outcome) say(line.textContent);
  if (hadFocus || document.activeElement === document.body) $('prompt').focus();
}

function endAllApprovals() {
  for (const id of [...approvals.keys()]) endApproval(id, 'unanswered');
}
