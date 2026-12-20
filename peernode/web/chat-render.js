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
