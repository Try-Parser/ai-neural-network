// Settings view of the chat page (section 20): actions, refusals and focus; settings-cards.js draws the cards. Text goes
// in with textContent only; no polling (Refresh reads again). There is no passphrase field: the network key's steps show
// one command to run in a terminal. Uses api(), $ and openSide/closeSide from chat.js, which loads both files at the
// first Settings click and then calls showSettings.
'use strict';

const set = {state: null, out: {}, busy: false, after: null, open: {}};
const STALE = 'This page belongs to an earlier chat start. Start chat again in the terminal and open the address it prints.';
// A refusal that names one field marks it (aria-invalid, the message tied with aria-describedby) and focuses it.
const FIELDS = {
  init: [[/machine name/i, 'set-name']],
  accept: [[/prompts a day/i, 'set-daily']],
  join: [[/machine code|certificate names|not issued by/i, 'set-cert'],
    [/network code box|holds a network key/i, 'set-netcert'], [/fingerprint|check code/i, 'set-fp']],
  seeds: [[/^Type the address and port|^At most 20/, 'set-seed']],
  share: [[/allowed range/i, 'set-allow'], [/port is/i, 'set-port'], [/address/i, 'set-host']],
  register: [[/another name|machine name|already issued/i, 'set-reg-name'], [/request code|private key/i, 'set-reg-req']],
  revoke: [[/keep its entries/i, 'set-rev-seq'], [/no active certificate/i, 'set-rev-name']],
};
const STATES = {ok: 'Working', offline: 'Not reachable', revoked: 'Removed', forked: 'Conflicting history',
  flooding: 'Sending too much', active: 'Signed'};

function el(name, props, ...kids) {
  const node = document.createElement(name);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'text') node.textContent = value;
    else if (key === 'className') node.className = value;
    else if (key === 'on') node.addEventListener('click', value);
    else node.setAttribute(key, value === true ? '' : value);
  }
  node.append(...kids.filter((kid) => kid !== null && kid !== undefined && kid !== false));
  return node;
}

function speak(text) {
  $('set-live').textContent = $('set-live').textContent === text ? text + ' ' : text;
}

function card(id, title, description, ...kids) {
  const after = set.after && set.after.card === id   // The last step's result stays beside the next step's heading.
    ? [el('p', {className: 'set-msg set-done', text: set.after.text}), fold(id + '-app',
      'Connect another assistant app to this machine (optional)', copyBlock('Lines for the app', set.after.lines.join('\n'),
        id + '-after'))] : [];
  return el('section', {id, className: 'set-card', 'aria-labelledby': id + '-title'},
    el('h2', {id: id + '-title', tabindex: '-1', text: title}), description ? el('p', {className: 'set-desc', text: description}) : null,
    ...after, ...kids);
}

// A part folded away until its owner opens it; it stays as it was left when the cards are drawn again.
function fold(id, title, ...kids) {
  const node = el('details', {id, className: 'set-fold', open: Boolean(set.open[id])}, el('summary', {}, title),
    el('div', {className: 'set-fold-body'}, ...kids));
  node.addEventListener('toggle', () => { if (node.isConnected) set.open[id] = node.open; });
  return node;
}

function field(id, label, input, help) {
  input.id = id;
  if (help) input.setAttribute('aria-describedby', id + '-help');
  return el('div', {className: 'set-field'}, el('label', {for: id, text: label}), input,
    help ? el('p', {id: id + '-help', className: 'set-help', text: help}) : null);
}

const input = (props) => el('input', {type: 'text', autocomplete: 'off', spellcheck: 'false', ...props});
const box = (props) => el('textarea', {className: 'set-text', rows: '6', spellcheck: 'false', autocomplete: 'off', ...props});

function copyBlock(label, text, id) {
  const button = el('button', {type: 'button', className: 'btn btn-small', 'aria-label': 'Copy ' + label, text: 'Copy'});
  button.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(text);
    } catch (error) {   // No clipboard here: the text is selected so Ctrl+C copies it.
      getSelection().selectAllChildren($(id));
      speak('Select-all done; press Ctrl+C to copy ' + label + '.');
      return;
    }
    button.textContent = 'Copied';
    speak(label + ' copied.');
    setTimeout(() => { button.textContent = 'Copy'; }, 2000);
  });
  return el('div', {className: 'set-copy'}, el('div', {className: 'set-copy-head'},
    el('span', {className: 'set-label', text: label}), button), el('pre', {id, className: 'set-code', text}));
}

// One action: a button, the result or refusal beside it, the lines kept across the re-render that follows.
function action(key, label, run, solid, spoken) {
  const button = el('button', {type: 'button', id: key + '-go', className: 'btn' + (solid ? ' btn-solid' : ''), text: label,
    'aria-label': spoken, 'aria-describedby': key + '-msg'});
  const out = set.out[key];
  const message = el('p', {id: key + '-msg', className: 'set-msg', text: out && out.text ? out.text : ''});
  button.addEventListener('click', () => perform(key, run));
  const lines = out && out.lines && out.lines.length ? copyBlock('Result', out.lines.join('\n'), key + '-out') : null;
  return el('div', {className: 'set-action'}, el('div', {className: 'set-row'}, button, message), lines);
}

function clearInvalid() {
  for (const node of document.querySelectorAll('#set-body [aria-invalid]')) {
    node.removeAttribute('aria-invalid');
    if (node.dataset.describedby) node.setAttribute('aria-describedby', node.dataset.describedby);
    else node.removeAttribute('aria-describedby');
  }
}

function markInvalid(key, text) {   // The field the refusal names, marked and tied to the message; else null.
  const found = (FIELDS[key] || []).find(([pattern, id]) => pattern.test(text) && $(id));
  if (!found) return null;
  const node = $(found[1]);
  for (let part = node.closest('details'); part; part = part.parentElement.closest('details')) part.open = true;
  node.dataset.describedby = node.getAttribute('aria-describedby') || '';
  node.setAttribute('aria-invalid', 'true');
  node.setAttribute('aria-describedby', (key + '-msg ' + node.dataset.describedby).trim());
  return node;
}

async function perform(key, run) {
  if (set.busy) return;
  set.busy = true;
  const pressed = document.activeElement && document.activeElement.tagName === 'BUTTON' ? document.activeElement : null;
  const buttons = [...new Set([$(key + '-go'), pressed].filter(Boolean))];
  const message = $(key + '-msg');
  let moved = false;
  let invalid = null;
  for (const button of buttons) {
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
  }
  clearInvalid();
  message.className = 'set-msg';
  message.textContent = 'Working…';
  try {
    const result = await run();
    if (result === null) {   // Cancelled in the confirm dialog: nothing was sent.
      message.textContent = 'Nothing was changed.';
      speak(message.textContent);
      return;
    }
    set.out[key] = {...set.out[key], text: result.text || 'Done.', lines: result.lines || []};
    if (result.connector) set.after = {card: result.next.replace(/-title$/, ''), text: result.text, lines: result.connector};
    try {
      await load();
    } catch (error) {
      if (error.message === 'key') throw error;
      message.textContent = 'Saved. The view could not be read again: press Refresh.';
      speak(message.textContent);
      return;
    }
    speak(set.out[key].text);
    // The same button again, else the next step's heading (a step's form goes once it is done).
    ($(key + '-go') || (result.next && $(result.next)) || $('settings-title')).focus();
    moved = true;
  } catch (error) {
    const text = error.message === 'key' ? STALE : error.message;
    if (error.message === 'key') {
      $('set-notice').textContent = STALE;
      $('set-notice').hidden = false;
    } else {
      invalid = markInvalid(key, text);
    }
    if (message.isConnected) {
      message.className = 'set-msg set-error';
      message.textContent = text;
    }
    speak(text);
  } finally {
    set.busy = false;
    for (const button of buttons.filter((node) => node.isConnected)) {
      button.disabled = false;
      button.removeAttribute('aria-busy');
    }
    const back = buttons.find((node) => node.isConnected);   // The pressed button first, else the action's.
    if (invalid) invalid.focus();
    else if (!moved && back && !($('confirm').open && $('confirm').contains(document.activeElement))) {
      back.focus({preventScroll: true});
    }
  }
}

async function post(path, body) {
  const response = await api('/api/settings/' + path, body);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || 'The change was refused.');
  return data;
}

function confirmChange(lines, title, button, danger) {
  return new Promise((resolve) => {
    const dialog = $('confirm');
    const ok = $('confirm-ok');
    $('confirm-title').textContent = title;
    $('confirm-text').textContent = lines.join('\n\n');
    $('confirm-text').classList.add('set-lines');
    ok.textContent = button;
    if (!danger) ok.classList.replace('btn-danger', 'btn-solid');
    const finish = (value) => {
      ok.onclick = $('confirm-cancel').onclick = dialog.oncancel = null;
      ok.classList.replace('btn-solid', 'btn-danger');
      $('confirm-text').classList.remove('set-lines');
      dialog.close();
      resolve(value);
    };
    ok.onclick = () => finish(true);
    $('confirm-cancel').onclick = () => finish(false);
    dialog.oncancel = (event) => { event.preventDefault(); finish(false); };
    dialog.showModal();
    $('confirm-cancel').focus();
  });
}

// Saves a choice the server may ask about first: nothing changes until the second post carries the owner's yes.
async function saveAsked(path, body, done, ...dialog) {
  const first = await post(path, body);
  if (!first.confirm) return {text: first.text || 'Saved.', lines: first.lines};
  if (!await confirmChange(first.confirm, ...dialog)) return null;
  return {text: done, lines: (await post(path, {...body, confirm: true})).lines};
}

const value = (id) => ($(id) ? $(id).value : '');

// Radio buttons; each option is [value, label, lines that say what choosing it means].
function choice(name, legend, options, current, hidden) {
  return el('fieldset', {className: 'set-choices'}, el('legend', {className: hidden ? 'sr-only' : null, text: legend}),
    ...options.map(([key, label, lines]) => el('div', {}, el('label', {className: 'set-choice'}, el('input', {type: 'radio', name,
      value: key, checked: key === current, 'aria-describedby': lines ? name + '-' + key + '-help' : null}), label),
    lines ? el('div', {id: name + '-' + key + '-help', className: 'set-about'},
      ...lines.map((text) => el('p', {className: 'set-help', text}))) : null)));
}

const picked = (name) => (document.querySelector('input[name="' + name + '"]:checked') || {}).value;

function forget(key) {   // A new check removes the previous command first, so a refusal never leaves an old one shown.
  set.out[key] = {};
  if ($(key + '-result')) $(key + '-result').remove();
}

function copyButton(label, text) {
  const button = el('button', {type: 'button', className: 'btn btn-small', 'aria-label': 'Copy ' + label, text: 'Copy'});
  button.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(text); button.textContent = 'Copied'; speak(label + ' copied.'); } catch (e) {
      speak('Copy is not available here.');
    }
    setTimeout(() => { button.textContent = 'Copy'; }, 2000);
  });
  return button;
}

async function load() {
  const response = await api('/api/settings');
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error || 'Settings could not be read.');
  set.state = await response.json();
  await readState();
  render();
}

function showSettings() {
  closeSide(false);
  $('main').hidden = true;
  $('settings').hidden = false;
  $('open-settings').setAttribute('aria-current', 'page');
  $('settings-title').focus();
  refresh();
}

async function refresh() {
  if (set.after) set.after.text = '';   // Said once.
  try {
    await load();
    $('set-notice').hidden = true;
    if (document.activeElement === document.body) $('settings-title').focus();   // The button pressed was drawn again.
  } catch (error) {
    $('set-notice').textContent = error.message === 'key' ? STALE : error.message;
    $('set-notice').hidden = false;
  }
}

function hideSettings(focus) {
  if ($('settings').hidden) return;
  $('settings').hidden = true;
  $('main').hidden = false;
  $('open-settings').removeAttribute('aria-current');
  if (focus) $('prompt').focus();
}

const closeChats = closeSide;
closeSide = function (focus) {   // eslint-disable-line no-global-assign
  $('settings').inert = false;
  $('set-side-open').setAttribute('aria-expanded', 'false');
  const settingsOpen = !$('settings').hidden && $('side').classList.contains('open');
  closeChats(focus && !settingsOpen);
  if (focus && settingsOpen) $('set-side-open').focus();
};

$('open-settings').addEventListener('click', showSettings);
$('set-close').addEventListener('click', () => hideSettings(true));
$('set-refresh').addEventListener('click', async () => { await refresh(); speak('Settings read again.'); });
$('set-side-open').addEventListener('click', () => {
  openSide();
  $('settings').inert = true;
  $('set-side-open').setAttribute('aria-expanded', 'true');
});
for (const id of ['sessions', 'new-chat', 'new-chat-top']) {   // Opening a chat leaves Settings.
  $(id).addEventListener('click', () => hideSettings(false), true);
}
