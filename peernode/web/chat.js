// Peer chat page. Text goes in with textContent only, never as markup; no polling; the owner key lives in this tab's sessionStorage.
'use strict';

const KEY_NAME = 'peer-chat-key';
const MAX_CONTEXT = 24000;
const $ = (id) => document.getElementById(id);
const page = {key: '', state: null, session: null, messages: [], controller: null, lastPrompt: ''};

function takeKey() {
  const match = /(?:^#|&)k=([A-Za-z0-9_-]{20,100})/.exec(location.hash);
  if (match) {
    sessionStorage.setItem(KEY_NAME, match[1]);
    history.replaceState(history.state, '', location.pathname + location.search);   // The key leaves the address bar.
  }
  page.key = sessionStorage.getItem(KEY_NAME) || '';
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

function targetName(value) {
  if (value === 'local') return 'This machine';
  if (value === 'search') return 'Shared knowledge';
  return value;
}

function renderTargets() {
  const select = $('target');
  select.replaceChildren();
  for (const item of page.state.targets) {
    const option = document.createElement('option');
    option.value = item.value;
    const member = item.value !== 'local' && item.value !== 'search';
    option.textContent = member ? item.label + ' (' + item.state + ')' : item.label;
    option.disabled = item.state !== 'open';
    select.append(option);
  }
  select.value = page.state.default;   // Never a member: a prompt leaves the machine only when the owner picks one.
  updateSend();
}

function updateSend() {
  const button = $('send');
  if (page.controller) {
    button.textContent = 'Stop';
    return;
  }
  button.textContent = 'Send to ' + targetName($('target').value);
}

async function loadState(refresh) {
  const response = refresh ? await api('/api/refresh', {}) : await api('/api/state');
  page.state = await response.json();
  renderTargets();
}

async function loadSessions() {
  const response = await api('/api/sessions');
  const list = $('sessions');
  list.replaceChildren();
  for (const item of (await response.json()).sessions) {
    const row = document.createElement('li');
    row.className = 'session';
    const open = document.createElement('button');
    open.type = 'button';
    open.className = 'session-open';
    open.textContent = item.title;
    if (item.id === page.session) open.setAttribute('aria-current', 'page');
    open.addEventListener('click', () => choose(item.id, true));
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'session-del';
    remove.textContent = 'Delete';
    remove.setAttribute('aria-label', 'Delete chat ' + item.title);
    remove.addEventListener('click', () => removeSession(item));
    row.append(open, remove);
    list.append(row);
  }
}

function article(message) {
  const node = document.createElement('article');
  node.className = 'msg' + (message.role === 'user' ? ' msg-user' : '');
  const who = document.createElement('p');
  who.className = 'msg-who';
  if (message.role === 'user') who.textContent = 'You, to ' + targetName(message.target);
  else if (message.role === 'search') who.textContent = 'Shared lessons (untrusted data, not an AI answer)';
  else who.textContent = (message.label || ('Answer from ' + targetName(message.target))) + ' (AI)';
  const text = document.createElement('div');
  text.className = 'msg-text';
  text.textContent = message.text;
  node.append(who, text);
  if (message.role !== 'user' && message.status && message.status !== 'ok') showState(node, message);
  return node;
}

function stateText(message) {
  const name = targetName(message.target);
  switch (message.status) {
    case 'limited': return [name + ' is at its usage limit' + (message.until ? ' until ' +
      new Date(message.until * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}) : '') + '.', 'pick'];
    case 'busy': return [name + ' is answering another prompt.', 'retry'];
    case 'off': return [name + ' does not take prompts now.', 'pick'];
    case 'stopped': return ['Stopped.', 'retry'];
    default: return ['The answer failed.', 'retry'];
  }
}

function showState(node, message) {
  const [text, next] = stateText(message);
  const line = document.createElement('div');
  line.className = 'msg-state ' + (message.status === 'stopped' ? 'warn' : 'bad');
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
    button.addEventListener('click', () => { $('prompt').value = page.lastPrompt; $('prompt').focus(); });
  }
  line.append(words, button);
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

function contextChars(prompt) {
  let total = prompt.length;
  for (const message of page.messages) total += message.text.length + 24;
  return Math.min(total, MAX_CONTEXT);
}

function confirmDialog(title, text, ok) {
  return new Promise((resolve) => {
    const dialog = $('confirm');
    $('confirm-title').textContent = title;
    $('confirm-text').textContent = text;
    $('confirm-ok').textContent = ok;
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

async function removeSession(item) {
  if (!await confirmDialog('Delete this chat?', '"' + item.title + '" and its answers are deleted from this machine.',
    'Delete')) return;
  await api('/api/delete', {session: item.id});
  if (page.session === item.id) await choose(null, true);
  else await loadSessions();
}

async function send() {
  const text = $('prompt').value;
  const target = $('target').value;
  if (!text.trim()) return;
  const member = target !== 'local' && target !== 'search';
  const sentBefore = page.messages.some((message) => message.role === 'user' && message.target === target);
  if (member && !sentBefore && !await confirmDialog('Send to ' + target + '?', 'This chat (' + contextChars(text) +
      ' characters) will be read by ' + target + ' and by its owner\'s assistant account.', 'Send')) return;
  notice('');
  page.lastPrompt = text;
  $('prompt').value = '';
  updateCount();
  page.messages.push({role: 'user', target, text});
  const answer = {role: target === 'search' ? 'search' : 'assistant', target, text: '', status: null,
    label: target === 'local' ? 'Answer from ' + (page.state.machine || 'this machine') : null};
  page.messages.push(answer);
  renderMessages();
  const node = $('messages').lastElementChild;
  const textBox = node.querySelector('.msg-text');
  node.setAttribute('aria-busy', 'true');
  page.controller = new AbortController();
  updateSend();
  try {
    const response = await api('/api/send', {session: page.session, text, target}, page.controller.signal);
    if (!response.ok) {
      const failure = await response.json().catch(() => ({}));
      throw new Error(failure.error || 'The send was refused.');
    }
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
          answer.text += item.d;
          textBox.textContent = answer.text;
          $('messages').scrollTop = $('messages').scrollHeight;
        } else if (item.t === 'done') {
          answer.status = item.status;
          answer.until = item.until;
        }
      }
    }
  } catch (error) {
    if (page.controller.signal.aborted) answer.status = 'stopped';
    else if (error.message !== 'key') { notice(error.message); answer.status = answer.status || 'failed'; }
  } finally {
    node.removeAttribute('aria-busy');
    page.controller = null;
    updateSend();
  }
  if (answer.status && answer.status !== 'ok') showState(node, answer);
  $('live').textContent = answer.status === 'ok' ? 'Answer finished' : stateText(answer)[0];
  await loadSessions();
  const title = $('sessions').querySelector('[aria-current="page"]');
  if (title) $('chat-title').textContent = title.textContent;
}

function updateCount() {
  $('count').textContent = String($('prompt').value.length);
}

const emptyNote = $('empty');
takeKey();
$('composer').addEventListener('submit', (event) => {
  event.preventDefault();
  if (page.controller) page.controller.abort();   // The Send button reads Stop while an answer streams.
  else send();
});
$('prompt').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!page.controller) send();
  }
});
$('prompt').addEventListener('input', updateCount);
$('target').addEventListener('change', updateSend);
$('refresh').addEventListener('click', async () => {
  $('refresh').disabled = true;
  try { await loadState(true); } catch (error) { /* The notice already says what to do. */ }
  $('refresh').disabled = false;
});
$('new-chat').addEventListener('click', () => choose(null, true));
window.addEventListener('popstate', () => {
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
