// Peer chat page. Text goes in with textContent only, never as markup; no polling; the owner key lives in this tab's
// sessionStorage. The node picks the machine that answers each send; the page never names one (section 18.5).
'use strict';

const KEY_NAME = 'peer-chat-key';
const $ = (id) => document.getElementById(id);
const page = {key: '', state: null, session: null, local: false, messages: [], controller: null, atLimit: false};
const narrow = window.matchMedia('(max-width: 899px)');
const coarse = window.matchMedia('(pointer: coarse)');   // Touch keyboards: Enter adds a line, the arrow sends.
const MAY_LEAVE = $('where').textContent;
const LATER = 'No other machine in your network is known yet. One that appears later may read this chat and answer if this '
  + "machine can't.";
const STAYS = 'This chat stays on this computer. If the model does not answer, it is not sent to another machine.';
const WRITTEN_HERE = 'This chat was written for a model on this computer, so it is not sent to the assistant you have now. '
  + 'Start a new chat.';
const staysHere = () => Boolean(page.state && page.state.staysHere);
const here = () => (page.state && page.state.machine) || 'this machine';

const KEY_IN_HASH = /(?:^#|&)k=([A-Za-z0-9_-]{20,100})/;
const wantsSettings = /(?:^#|&)settings$/.test(location.hash);   // The monitoring page's link to Settings.

function takeKey() {
  const match = KEY_IN_HASH.exec(location.hash);
  if (match) sessionStorage.setItem(KEY_NAME, match[1]);
  if (match || wantsSettings) {
    history.replaceState(history.state, '', location.pathname + location.search);   // The key leaves the address bar.
  }
  page.key = sessionStorage.getItem(KEY_NAME) || '';
  if (page.key) $('open-network').href = '/network#k=' + page.key;   // A new tab has no storage of this one.
}

function say(text) {   // One polite live region; a repeated message still changes, so it is read again.
  $('live').textContent = $('live').textContent === text ? text + ' ' : text;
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

async function readState() {
  page.state = await (await api('/api/state')).json();
  $('machine').textContent = here();
  sayWhere();
}

function answersFrom(state) {
  if (state.assistantLabel) return 'Answers come from ' + state.assistantLabel + '. ';
  if (state.assistant !== 'none' || state.staysHere) return '';   // staysHere without a name: its set-up is not valid.
  return 'This machine has no assistant yet; choose one in Settings. ';
}

function sayWhere() {   // Who answers the next prompt of the open chat and where it can go. Unknown: the notice stays.
  const state = page.state || {};
  const leaves = state.network === 'none' ? '' : state.network === 'alone' ? LATER : MAY_LEAVE;
  $('where').textContent = !staysHere() && page.local ? WRITTEN_HERE
    : (answersFrom(state) + (staysHere() ? STAYS : leaves)).trim();
}

// While an answer streams, chats cannot be opened, started or deleted; the reason shows where the controls are.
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
  const streaming = Boolean(page.controller);
  button.replaceChildren(icon(streaming ? ICONS.stop : ICONS.send));
  button.setAttribute('aria-label', streaming ? 'Stop answer' : 'Send');
  button.classList.toggle('is-stop', streaming);
  button.disabled = !streaming && !$('prompt').value.trim();
}

function grow() {   // The box grows with the text up to about eight lines, then scrolls.
  const field = $('prompt');
  field.style.height = 'auto';
  field.style.height = Math.min(field.scrollHeight, 216) + 'px';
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

function renderMessages() {
  const box = $('messages');
  box.replaceChildren();
  $('main').classList.toggle('is-empty', !page.messages.length);
  let prompt = '';
  for (const message of page.messages) {
    const node = article(message, here());
    if (message.role === 'user') prompt = message.text;
    else if (message.status && message.status !== 'ok') showState(node, message, retryOf(prompt));
    box.append(node);
  }
  box.scrollTop = box.scrollHeight;
}

const retryOf = (text) => (text ? () => { if (!page.controller) send(text); } : null);

async function choose(id, push) {
  if (page.controller) return;
  notice('');
  page.session = id;
  page.local = false;
  page.messages = [];
  $('chat-title').textContent = 'New chat';
  if (id !== null) {
    const response = await api('/api/sessions/' + id);
    if (response.ok) {
      const data = await response.json();
      page.local = data.local;
      page.messages = data.messages.map((row) => fromRow(row, here()));
      $('chat-title').textContent = data.title;
    } else {
      page.session = null;
    }
  }
  if (push) history.pushState({s: page.session}, '', page.session === null ? '/' : '/?s=' + page.session);
  sayWhere();
  renderMessages();
  await loadSessions();
}

function confirmDelete(title) {
  return new Promise((resolve) => {
    const dialog = $('confirm');
    $('confirm-title').textContent = 'Delete this chat?';
    $('confirm-text').textContent = '"' + title + '" and its answers are removed from this machine. This cannot be undone.';
    $('confirm-ok').textContent = 'Delete chat';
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
  if (page.controller || !await confirmDelete(item.title)) return;
  await api('/api/delete', {session: item.id});
  if (page.session === item.id) await choose(null, true);
  else await loadSessions();
  focusRow(index);   // The trash button the dialog gave focus back to is gone.
}

async function send(text) {
  if (!text.trim() || page.controller) return;
  notice('');
  if ($('prompt').value === text) {
    $('prompt').value = '';
    grow();
    updateCount();
  }
  page.messages.push({role: 'user', text});
  const answer = {role: 'assistant', machine: '', sent: [], asked: [], text: '', status: null};
  page.messages.push(answer);
  renderMessages();
  const node = $('messages').lastElementChild;
  const textBox = node.querySelector('.msg-text');
  waiting(textBox);
  node.setAttribute('aria-busy', 'true');
  say('Sent');
  page.controller = new AbortController();
  updateSend();
  let frame = 0;
  let refused = '';
  const stays = staysHere();   // What the line under the box said when the owner sent it.
  try {
    const response = await api('/api/send', {session: page.session, text, stays}, page.controller.signal);
    if (response.status === 404 && page.session !== null) {   // Deleted in another tab: the next send starts a chat.
      page.session = null;
      page.local = false;
      history.pushState({s: null}, '', '/');
      $('chat-title').textContent = 'New chat';
      throw new Error('This chat was deleted in another tab. Try again starts a new chat.');
    }
    if (!response.ok) {
      const reason = (await response.json().catch(() => ({}))).error || 'The send was refused.';
      if (response.status === 409) {   // Nothing was stored or sent: the line under the box is read again first.
        refused = reason;
        await readState().catch(() => {});
      }
      throw new Error(reason);
    }
    page.local = page.local || stays;
    const draw = () => {   // The answer as Markdown, at most once a frame however fast the text comes.
      frame = 0;
      renderMarkdown(textBox, answer.text);
      $('messages').scrollTop = $('messages').scrollHeight;
    };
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
          $('chat-title').textContent = text.split(/\s+/).filter(Boolean).join(' ').slice(0, 60);   // As the server titles it.
          loadSessions().catch(() => {});   // The new chat shows in the list at once (its rows stay locked).
        } else if (item.t === 'machine') {   // Named before each try: it reads the chat even if it answers busy.
          answer.sent.push(item.name);
          caption(node, answer, here());
        } else if (item.t === 'asked') {   // This machine's own run sent the chat on to a member: shown as it goes.
          answer.asked.push(item.name);
          caption(node, answer, here());
        } else if (item.t === 'search') {
          answer.role = 'search';
          node.className = 'msg msg-search';
          caption(node, answer, here());
        } else if (item.t === 'text') {
          const first = !answer.text;
          answer.text += item.d;
          if (!frame) frame = requestAnimationFrame(draw);
          if (first) {   // The last machine named wrote it; "AI" appears with the first AI text.
            if (answer.role !== 'search') answer.machine = answer.sent[answer.sent.length - 1] || '';
            caption(node, answer, here());
          }
        } else if (item.t === 'approve') {   // A browser step of this machine's own run waits for the owner.
          answer.approving = true;
          caption(node, answer, here());
          showApproval(node, item);
        } else if (item.t === 'approve-end') {
          endApproval(item.id, item.outcome);
          answer.approving = false;
          caption(node, answer, here());
        } else if (item.t === 'note') {   // Why the run ended, in the node's fixed words: said here and on the card.
          answer.reason = item.d;
          notice(item.d);
        } else if (item.t === 'done') {
          answer.status = item.status;
          answer.until = item.until;
        }
      }
    }
    answer.status = answer.status || 'failed';   // A stream that ended without its done line failed.
  } catch (error) {
    if (page.controller.signal.aborted) answer.status = 'stopped';
    else if (error.message === 'key') {   // The page's key is from an earlier chat start: say so on the card too.
      answer.reason = 'this page belongs to an earlier chat start. Open the new address the chat command printed.';
      answer.status = 'failed';
    } else { answer.reason = error.message; answer.status = answer.status || 'failed'; }
  } finally {
    node.removeAttribute('aria-busy');
    endAllApprovals();   // A card never outlives its send.
    answer.approving = false;
    if (frame) cancelAnimationFrame(frame);
    frame = 0;
    if (answer.text) renderMarkdown(textBox, answer.text);   // The last text, also in a tab that drew no frames.
    else textBox.replaceChildren();
    page.controller = null;
    updateSend();
  }
  if (refused && !$('prompt').value) {   // The text goes back to the box, unless the owner typed the next one there.
    page.messages.splice(-2);
    renderMessages();
    $('prompt').value = text;
    grow();
    updateCount();
    updateSend();
    notice(refused);   // Read out by itself (role alert).
    return;
  }
  caption(node, answer, here());
  if (answer.status && answer.status !== 'ok') showState(node, answer, retryOf(text));
  say(answer.status === 'ok' ? 'Answer finished' : stateText(answer)[0]);
  await loadSessions();
  const title = $('sessions').querySelector('[aria-current="page"]');
  if (title) $('chat-title').textContent = title.textContent;
}

function updateCount() {   // Shown only near the limit; the limit itself is announced once.
  const length = $('prompt').value.length;
  $('count').hidden = length < 7000;
  $('count').textContent = ' ' + length.toLocaleString() + ' / ' + (8000).toLocaleString();
  if (length >= 8000 && !page.atLimit) say('Character limit reached: ' + (8000).toLocaleString() + '.');
  page.atLimit = length >= 8000;
}

// Chats drawer below 900 px: the list comes over the page, the rest goes inert, Escape or the scrim closes it.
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

function startNew() {
  choose(null, true);
  $('prompt').focus();
}

takeKey();
window.addEventListener('hashchange', () => {   // A new link pasted into this tab changes only the fragment: start again.
  if (!KEY_IN_HASH.test(location.hash)) return;
  takeKey();
  location.reload();
});
$('composer').addEventListener('submit', (event) => {
  event.preventDefault();
  if (page.controller) page.controller.abort();   // The arrow reads Stop while an answer streams.
  else send($('prompt').value);
});
$('prompt').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && !coarse.matches) {
    event.preventDefault();
    if (!page.controller) send($('prompt').value);
  }
});
$('prompt').addEventListener('input', () => { grow(); updateCount(); updateSend(); });
$('new-chat').addEventListener('click', () => { closeSide(false); startNew(); });
$('new-chat-top').addEventListener('click', startNew);
$('side-open').addEventListener('click', openSide);
$('side-close').addEventListener('click', () => closeSide(true));
$('scrim').addEventListener('click', () => closeSide(true));
// The Settings files load at the first Settings click, one after the other, so a page load asks for four files at once (the
// server has 4 for files). settings.js is last: it takes over the click.
const settingsFiles = ['settings-cards.js', 'settings.js'];
$('open-settings').addEventListener('click', function loadSettings() {
  if (document.querySelector('script[src="' + settingsFiles[0] + '"]')) return;   // Still loading from an earlier click.
  const script = document.createElement('script');
  script.src = settingsFiles[0];
  script.onload = () => {
    settingsFiles.shift();
    if (settingsFiles.length) return loadSettings();
    $('open-settings').removeEventListener('click', loadSettings);
    return showSettings();
  };
  script.onerror = () => { script.remove(); notice('Settings could not be loaded; press Settings again.'); };
  document.head.append(script);
});
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && $('side').classList.contains('open')) closeSide(true);
});
narrow.addEventListener('change', () => closeSide(false));
window.addEventListener('focus', () => { if (page.state) readState().catch(() => {}); });   // Changed in the terminal.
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
  updateSend();
  if (!page.key) {
    notice('Open the address chat printed in the terminal (it carries this page\'s key).');
    return;
  }
  try {
    await readState();
    const id = new URLSearchParams(location.search).get('s');
    await choose(id ? Number(id) : null, false);
    if (wantsSettings) $('open-settings').click();
    else $('prompt').focus();
  } catch (error) { /* The notice already says what to do. */ }
})();
