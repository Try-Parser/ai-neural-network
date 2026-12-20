// Peer chat page. Text goes in with textContent only, never as markup; no polling; the owner key lives in this tab's sessionStorage.
'use strict';

const KEY_NAME = 'peer-chat-key';
const SVG = 'http://www.w3.org/2000/svg';
const $ = (id) => document.getElementById(id);
const page = {key: '', state: null, session: null, messages: [], controller: null, lastPrompt: '', atLimit: false};
const narrow = window.matchMedia('(max-width: 899px)');
const coarse = window.matchMedia('(pointer: coarse)');   // Touch keyboards: Enter adds a line, Send sends.

function takeKey() {
  const match = /(?:^#|&)k=([A-Za-z0-9_-]{20,100})/.exec(location.hash);
  if (match) {
    sessionStorage.setItem(KEY_NAME, match[1]);
    history.replaceState(history.state, '', location.pathname + location.search);   // The key leaves the address bar.
  }
  page.key = sessionStorage.getItem(KEY_NAME) || '';
}

function say(text) {   // One polite live region; a repeated message still changes, so it is read again.
  $('live').textContent = $('live').textContent === text ? text + '\u00a0' : text;
}

function notice(text) {
  $('notice').textContent = text || '';
  $('notice').hidden = !text;
}

async function api(path, body, signal) {
  const options = {headers: {'X-Peer-Chat-Key': page.key}, signal, cache: 'no-store'};
  if (body !== undefined) {
    options.method = 'POST';
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  if (response.status === 401) {
    notice('This page belongs to an earlier chat start. Start chat again in the terminal and open the address it prints.');
    throw new Error('key');
  }
  return response;
}

function icon(paths) {   // A small line icon; paths are fixed strings from this file, never page data.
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
const ICONS = {
  trash: ['M4 7h16', 'M10 11v6M14 11v6', 'M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12', 'M9 7V4h6v3'],
  alert: ['M12 3l9.5 17h-19z', 'M12 10v4', 'M12 17.5v.01'],
  pause: ['M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18z', 'M10 9v6M14 9v6'],
  away: ['M5 12h12', 'M13 7l5 5l-5 5', 'M3 5v14'],
};

const isMember = (value) => value !== 'local' && value !== 'search';
const machine = () => (page.state && page.state.machine) || 'this machine';

function targetName(value) {
  if (value === 'local') return machine() + ' (this machine)';
  if (value === 'search') return 'Shared knowledge';
  return value;
}

function stateWords(state) {
  if (state.startsWith('limited')) return 'usage limit reached' + state.slice('limited'.length);
  if (state === 'off') return 'not taking prompts';
  if (state === 'unknown') return 'not reached yet';
  return state;
}

function renderTargets(keepPick) {
  const select = $('target');
  const picked = select.value;
  select.replaceChildren();
  const here = document.createElement('optgroup');
  here.label = 'On this machine';
  const away = document.createElement('optgroup');
  away.label = 'Other machines (the chat leaves this machine)';
  const others = [];
  for (const item of page.state.targets) {
    const option = document.createElement('option');
    option.value = item.value;
    const member = isMember(item.value);
    option.textContent = member ? item.label + (item.state === 'open' ? '' : ' - ' + stateWords(item.state)) : item.label;
    option.disabled = item.state !== 'open';
    if (member && item.state !== 'open') others.push(item.label + ': ' + stateWords(item.state));
    (member ? away : here).append(option);
  }
  select.append(here);
  if (away.children.length) select.append(away);
  document.querySelector('.choice[data-target="member"]').closest('li').hidden = !away.children.length;
  select.value = page.state.default;   // Never a member: a prompt leaves the machine only when the owner picks one.
  if (keepPick && [...select.options].some((option) => option.value === picked && !option.disabled)) select.value = picked;
  $('machine').textContent = page.state.machine ? '- ' + page.state.machine : '';
  $('others').textContent = away.children.length ? 'Other machines take prompts' : 'No other machines yet';
  $('others').hidden = others.length > 0;
  $('others-more').hidden = !others.length;
  $('others-sum').textContent = others.length + (others.length === 1 ? ' machine' : ' machines') + ' unavailable';
  $('others-list').textContent = others.join('. ') + '.';
  updateSend();
}

// While an answer streams, chats cannot be opened, started or deleted; the reason shows under the prompt box.
function lockChats() {
  const busy = Boolean(page.controller);
  for (const button of document.querySelectorAll('.session-open, .session-del, #new-chat, #new-chat-top')) {
    button.disabled = busy;
  }
  for (const [id, note] of [['new-chat', 'side-busy'], ['new-chat-top', 'busy-note']]) {   // The reason, only while busy.
    if (busy) $(id).setAttribute('aria-describedby', note); else $(id).removeAttribute('aria-describedby');
  }
  $('busy-note').hidden = $('side-busy').hidden = !busy;
}

function updateSend() {
  const button = $('send');
  lockChats();
  if (page.controller) {
    button.textContent = 'Stop';
    button.className = 'btn';
    return;
  }
  button.className = 'btn btn-primary';
  const target = $('target').value;
  const note = $('target-note');
  note.className = 'target-note' + (isMember(target) ? ' away' : '');
  note.replaceChildren();
  if (target === 'local') {
    button.textContent = 'Send';
    note.textContent = 'Answered on ' + machine() + '. Nothing leaves this machine.';
  } else if (target === 'search') {
    button.textContent = 'Search';
    note.textContent = 'Lists lessons others shared. No AI answer; results are untrusted.';
  } else {
    button.textContent = 'Send to ' + target;
    note.append(icon(ICONS.away), target + ' and its owner will read this whole chat.');
  }
}

async function loadState(refresh, keepPick) {
  const response = refresh ? await api('/api/refresh', {}) : await api('/api/state');
  page.state = await response.json();
  renderTargets(keepPick);
}

async function loadSessions() {
  const response = await api('/api/sessions');
  const list = $('sessions');
  list.replaceChildren();
  const items = (await response.json()).sessions;
  for (const [index, item] of items.entries()) {
    const row = document.createElement('li');
    row.className = 'session';
    const open = document.createElement('button');
    open.type = 'button';
    open.className = 'session-open';
    open.textContent = item.title;
    open.title = item.title;
    if (item.id === page.session) open.setAttribute('aria-current', 'page');
    open.addEventListener('click', async () => {
      const drawer = $('side').classList.contains('open');
      closeSide(drawer);   // Phone: the list closes, so focus goes back to Show chats.
      await choose(item.id, true);
      if (!drawer) focusRow();
    });
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'session-del';
    remove.title = 'Delete';
    remove.setAttribute('aria-label', 'Delete chat ' + item.title);
    remove.append(icon(ICONS.trash));
    remove.addEventListener('click', () => removeSession(item, index));
    open.disabled = remove.disabled = Boolean(page.controller);
    row.append(open, remove);
    list.append(row);
  }
  $('sessions-empty').hidden = items.length > 0;
}

function focusRow(index) {   // The chat now open, else the row now at index, else New chat.
  const rows = $('sessions').querySelectorAll('.session-open');
  const current = $('sessions').querySelector('[aria-current="page"]');
  (index === undefined ? current : rows[Math.min(index, rows.length - 1)] || current || $('new-chat')).focus();
}

function tag(text, away) {
  const node = document.createElement('span');
  node.className = 'tag' + (away ? ' tag-away' : '');
  node.textContent = text;
  return node;
}

function article(message) {
  const node = document.createElement('article');
  node.className = 'msg' + (message.role === 'user' ? ' msg-user' : message.role === 'search' ? ' msg-search' : '');
  const who = document.createElement('p');
  who.className = 'msg-who';
  if (message.role === 'user') {
    who.textContent = 'You, to ' + targetName(message.target);
  } else if (message.role === 'search') {
    who.append('Search results', tag('untrusted data, not an AI answer'));
  } else {   // "AI" only on AI text: limited, off, busy, failed and empty stopped answers name the machine only.
    const away = isMember(message.target);
    who.append(away ? message.target : machine(), tag(away ? 'another machine' : 'this machine', away));
    if (message.text) who.lastChild.before(tag('AI'));
  }
  const text = document.createElement('div');
  text.className = 'msg-text';
  text.textContent = message.text;
  node.append(who, text);
  if (message.role !== 'user' && message.status && message.status !== 'ok') showState(node, message);
  return node;
}

function stateText(message) {
  const name = isMember(message.target) ? message.target : message.target === 'search' ? 'The search' : 'The AI on ' +
    machine();
  switch (message.status) {
    case 'limited': return [name + ' reached its usage limit' + (message.until ? ' until ' +
      new Date(message.until * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}) : '') + '.', 'pick', 'warn'];
    case 'busy': return [name + ' is answering another prompt. Try again in a moment.', 'retry', 'warn'];
    case 'off': return [name + ' does not take prompts now.', 'pick', 'warn'];
    case 'stopped': return ['You stopped this answer.', 'retry', 'warn'];
    default: return ['The answer failed' + (message.reason ? ': ' + message.reason : '.'), 'retry', 'bad'];
  }
}

function showState(node, message) {
  const [text, next, tone] = stateText(message);
  const line = document.createElement('div');
  line.className = 'msg-state ' + tone;
  const words = document.createElement('span');
  words.textContent = text;
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'btn';
  if (next === 'pick') {
    button.textContent = 'Pick another machine';
    button.addEventListener('click', () => $('target').focus());
  } else {
    button.textContent = 'Try again';
    button.addEventListener('click', () => { $('prompt').value = page.lastPrompt; updateCount(); $('prompt').focus(); });
  }
  line.append(icon(tone === 'bad' ? ICONS.alert : ICONS.pause), words, button);
  node.append(line);
}

function renderMessages() {
  const box = $('messages');
  box.replaceChildren();
  if (!page.messages.length) box.append(emptyNote);
  for (const message of page.messages) box.append(article(message));
  box.scrollTop = box.scrollHeight;
}

async function choose(id, push) {
  if (page.controller) return;
  page.session = id;
  page.messages = [];
  $('chat-title').textContent = 'New chat';
  if (id !== null) {
    const response = await api('/api/sessions/' + id);
    if (response.ok) {
      const data = await response.json();
      page.messages = data.messages;
      $('chat-title').textContent = data.title;
    } else {
      page.session = null;
    }
  }
  if (push) history.pushState({s: page.session}, '', page.session === null ? '/' : '/?s=' + page.session);
  renderMessages();
  await loadSessions();
  if (id === null && page.state) renderTargets();
}

function confirmDialog(title, text, ok, danger) {
  return new Promise((resolve) => {
    const dialog = $('confirm');
    $('confirm-title').textContent = title;
    $('confirm-text').textContent = text;
    $('confirm-ok').textContent = ok;
    $('confirm-ok').className = 'btn ' + (danger ? 'btn-danger' : 'btn-primary');
    const finish = (value) => {
      $('confirm-ok').onclick = $('confirm-cancel').onclick = dialog.oncancel = null;
      dialog.close();
      resolve(value);
    };
    $('confirm-ok').onclick = () => finish(true);
    $('confirm-cancel').onclick = () => finish(false);
    dialog.oncancel = (event) => { event.preventDefault(); finish(false); };
    dialog.showModal();
    $('confirm-cancel').focus();
  });
}

async function removeSession(item, index) {
  if (page.controller) return;
  if (!await confirmDialog('Delete this chat?', '"' + item.title + '" and its answers are removed from this machine. ' +
    'This cannot be undone.', 'Delete chat', true)) return;
  await api('/api/delete', {session: item.id});
  if (page.session === item.id) await choose(null, true);
  else await loadSessions();
  focusRow(index);   // The trash button the dialog gave focus back to is gone.
}

async function send() {
  const text = $('prompt').value;
  const target = $('target').value;
  if (!text.trim()) {
    $('prompt').focus();
    say('Type a prompt first');
    return;
  }
  const member = isMember(target);
  const sentBefore = page.messages.some((message) => message.role === 'user' && message.target === target);
  if (member && !sentBefore && !await confirmDialog('Send to ' + target + '?', 'This sends your message and this chat ' +
      'so far (your earlier messages and answers) to ' + target + '. Its AI and its owner can read all of it. Nothing ' +
      'leaves this machine until you choose Send to ' + target + '.', 'Send to ' + target)) {
    return;
  }
  notice('');
  page.lastPrompt = text;
  $('prompt').value = '';
  updateCount();
  page.messages.push({role: 'user', target, text});
  const answer = {role: target === 'search' ? 'search' : 'assistant', target, text: '', status: null};
  page.messages.push(answer);
  renderMessages();
  const node = $('messages').lastElementChild;
  const textBox = node.querySelector('.msg-text');
  const waiting = document.createElement('p');
  waiting.className = 'waiting';
  const dot = document.createElement('span');
  dot.className = 'dot';
  waiting.append(dot, target === 'search' ? 'Searching shared knowledge...' : 'Waiting for ' +
    (member ? target : 'the AI on ' + machine()) + '...');
  textBox.append(waiting);
  node.setAttribute('aria-busy', 'true');
  say(target === 'search' ? 'Searching' : 'Sent to ' + targetName(target));
  page.controller = new AbortController();
  updateSend();
  $('messages').scrollTop = $('messages').scrollHeight;   // The busy line under the prompt box took room.
  try {
    const response = await api('/api/send', {session: page.session, text, target}, page.controller.signal);
    if (response.status === 404 && page.session !== null) {   // Deleted in another tab: the next send starts a chat.
      page.session = null;
      history.pushState({s: null}, '', '/');
      $('chat-title').textContent = 'New chat';
      throw new Error('This chat was deleted in another tab. Try again starts a new chat.');
    }
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error || 'The send was refused.');
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    for (;;) {
      const {value, done} = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, {stream: true});
      let cut;
      while ((cut = buffer.indexOf('\n')) >= 0) {
        const item = JSON.parse(buffer.slice(0, cut));
        buffer = buffer.slice(cut + 1);
        if (item.t === 'session' && page.session !== item.id) {
          page.session = item.id;
          history.pushState({s: item.id}, '', '/?s=' + item.id);
        } else if (item.t === 'text') {
          if (!answer.text && answer.role === 'assistant') node.querySelector('.msg-who').lastChild.before(tag('AI'));
          answer.text += item.d;
          textBox.textContent = answer.text;
          $('messages').scrollTop = $('messages').scrollHeight;
        } else if (item.t === 'done') {
          answer.status = item.status;
          answer.until = item.until;
        }
      }
    }
    answer.status = answer.status || 'failed';   // A stream that ended without its done line failed.
  } catch (error) {
    if (page.controller.signal.aborted) answer.status = 'stopped';
    else if (error.message !== 'key') { answer.reason = error.message; answer.status = answer.status || 'failed'; }
  } finally {
    node.removeAttribute('aria-busy');
    if (!answer.text) textBox.replaceChildren();
    page.controller = null;
    updateSend();
  }
  if (answer.status && answer.status !== 'ok') showState(node, answer);
  say(answer.status === 'ok' ? 'Answer finished' : stateText(answer)[0]);
  if (answer.status === 'limited' || answer.status === 'off') loadState(false, true).catch(() => {});   // Picker catches up.
  await loadSessions();
  const title = $('sessions').querySelector('[aria-current="page"]');
  if (title) $('chat-title').textContent = title.textContent;
}

function updateCount() {   // Shown only near the limit; the limit itself is announced once.
  const length = $('prompt').value.length;
  $('count').hidden = length < 7000;
  $('count').textContent = length.toLocaleString() + ' / ' + (8000).toLocaleString();
  if (length >= 8000 && !page.atLimit) say('Character limit reached: ' + (8000).toLocaleString() + '.');
  page.atLimit = length >= 8000;
}

// Chats drawer below 900 px: the list slides over the page, the rest goes inert, Escape or the scrim closes it.
function openSide() {
  $('side').classList.add('open');
  $('scrim').hidden = false;
  $('main').inert = true;
  $('side-open').setAttribute('aria-expanded', 'true');
  ($('new-chat').disabled ? $('side-close') : $('new-chat')).focus();   // New chat is off while an answer streams.
}

function closeSide(focus) {
  if (!$('side').classList.contains('open')) return;
  $('side').classList.remove('open');
  $('scrim').hidden = true;
  $('main').inert = false;
  $('side-open').setAttribute('aria-expanded', 'false');
  if (focus) $('side-open').focus();
}

const emptyNote = $('empty');
takeKey();
$('composer').addEventListener('submit', (event) => {
  event.preventDefault();
  if (page.controller) page.controller.abort();   // The Send button reads Stop while an answer streams.
  else send();
});
$('prompt').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && !coarse.matches) {
    event.preventDefault();
    if (!page.controller) send();
  }
});
$('prompt').addEventListener('input', updateCount);
$('target').addEventListener('change', updateSend);
$('refresh').addEventListener('click', async () => {
  $('refresh').disabled = true;
  $('refresh').textContent = 'Checking...';
  try { await loadState(true, true); } catch (error) { /* The notice already says what to do. */ }
  $('refresh').disabled = false;
  $('refresh').textContent = 'Check again';
});
for (const button of document.querySelectorAll('.choice')) {
  button.addEventListener('click', () => {
    const wanted = button.dataset.target;
    const select = $('target');
    if (wanted === 'member') {
      select.focus();
      return;
    }
    if ([...select.options].some((option) => option.value === wanted && !option.disabled)) select.value = wanted;
    updateSend();
    $('prompt').focus();
  });
}
$('new-chat').addEventListener('click', () => { closeSide(false); choose(null, true); $('prompt').focus(); });
$('new-chat-top').addEventListener('click', () => { choose(null, true); $('prompt').focus(); });
$('side-open').addEventListener('click', openSide);
$('side-close').addEventListener('click', () => closeSide(true));
$('scrim').addEventListener('click', () => closeSide(true));
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && $('side').classList.contains('open')) closeSide(true);
});
narrow.addEventListener('change', () => closeSide(false));
window.addEventListener('popstate', () => {
  if (page.controller) {   // Back and Forward cannot be blocked: keep this chat's address and say why.
    history.pushState({s: page.session}, '', page.session === null ? '/' : '/?s=' + page.session);
    say($('side-busy').textContent.replace(/\s+/g, ' '));
    return;
  }
  const id = new URLSearchParams(location.search).get('s');
  choose(id ? Number(id) : null, false);
});
(async () => {
  if (!page.key) {
    notice('Open the address chat printed in the terminal (it carries this page\'s key).');
    return;
  }
  try {
    await loadState(false);
    const id = new URLSearchParams(location.search).get('s');
    await choose(id ? Number(id) : null, false);
  } catch (error) { /* The notice already says what to do. */ }
})();
