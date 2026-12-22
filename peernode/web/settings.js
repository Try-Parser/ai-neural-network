// Settings view of the chat page (section 20). Text goes in with textContent only; no polling (Refresh reads again).
// There is no passphrase field: the network key's steps show one command to run in a terminal. Uses api(), $ and
// openSide/closeSide from chat.js, which loads this file at the first Settings click and then calls showSettings.
'use strict';

const set = {state: null, out: {}, busy: false, after: null};
const STALE = 'This page belongs to an earlier chat start. Start chat again in the terminal and open the address it prints.';
// A refusal that names one field marks it (aria-invalid, the message tied with aria-describedby) and focuses it.
const FIELDS = {
  init: [[/member name/i, 'set-name']],
  accept: [[/prompts a day/i, 'set-daily']],
  join: [[/member certificate|belong to this machine|certificate names|not issued by/i, 'set-cert'],
    [/network certificate|holds a network key/i, 'set-netcert'], [/fingerprint/i, 'set-fp']],
  seeds: [[/^A seed is|^At most 20/, 'set-seed']],
  share: [[/listen host/i, 'set-host'], [/port is/i, 'set-port'], [/allowed range/i, 'set-allow']],
  register: [[/names a different member|member name|already issued/i, 'set-reg-name'],
    [/request|private key/i, 'set-reg-req']],
  revoke: [[/keep its entries/i, 'set-rev-seq'], [/no active certificate/i, 'set-rev-name']],
};
const STATES = {ok: 'Working', offline: 'Not reachable', revoked: 'Revoked', forked: 'Conflicting history',
  flooding: 'Sending too much', active: 'Active'};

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
    ? copyBlock('Connect an MCP assistant to this machine (optional)', set.after.lines.join('\n'), id + '-after') : null;
  return el('section', {id, className: 'set-card', 'aria-labelledby': id + '-title'},
    el('h2', {id: id + '-title', tabindex: '-1', text: title}), description ? el('p', {className: 'set-desc', text: description}) : null,
    after, ...kids);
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
function action(key, label, run, solid) {
  const button = el('button', {type: 'button', id: key + '-go', className: 'btn' + (solid ? ' btn-solid' : ''), text: label,
    'aria-describedby': key + '-msg'});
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
    if (result.connector) set.after = {card: result.next.replace(/-title$/, ''), lines: result.connector};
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

function choice(name, legend, options, current) {
  return el('fieldset', {className: 'set-choices'}, el('legend', {text: legend}), ...options.map(([key, label]) =>
    el('label', {className: 'set-choice'}, el('input', {type: 'radio', name, value: key, checked: key === current}), label)));
}

const picked = (name) => (document.querySelector('input[name="' + name + '"]:checked') || {}).value;

function machineCard(m) {
  const name = m.hasKey
    ? el('div', {}, el('p', {className: 'set-fact'}, 'Name: ', el('strong', {text: m.name || '(no name)'}), '.'),
      m.rotate ? el('p', {className: 'set-help', text: 'To make a new key for this machine (for example if the old one '
        + 'may have leaked), run this in ' + m.shell + '. The new key waits until you join again with its certificate.'}) : null,
      m.rotate ? copyBlock('Command to run in ' + m.shell, m.rotate, 'set-rotate') : null)
    : el('div', {}, field('set-name', 'Name of this machine', input({maxlength: '40', autocapitalize: 'none'}),
      '1 to 40 of a–z, 0–9 and "-". The key is made on this machine and never leaves it.'),
    action('init', 'Make this machine\'s key', async () => ({text: 'Key made.', next: 'set-join-title', lines: [],
      connector: (await post('init', {name: value('set-name').trim()})).connector}), true));
  const daily = input({type: 'number', min: '1', max: '500', value: String(m.accept.daily), inputmode: 'numeric'});
  return card('set-machine', 'This machine', 'Its name, the assistant that answers here, prompts from members and your browser.',
    name,
    el('h3', {text: 'Assistant'}),
    ...m.about.map((text, index) => el('p', {className: index ? 'set-help set-more' : 'set-fact', text})),
    choice('set-assistant', 'Who answers prompts on this machine', [['claude', 'Claude Code on this machine'],
      ...(m.assistantLabel ? [['api', m.assistantLabel]] : []), ['none', 'None: search shared knowledge only']], m.assistant),
    action('assistant', 'Save assistant', () => saveAsked('assistant', {kind: picked('set-assistant')}, 'Saved.',
      'Delete the stored key?', 'Delete key and save', true)),
    m.hasKey && m.apiCommand ? el('p', {className: 'set-help set-more', text: 'To use another model, online or on this '
      + 'computer, run this in ' + m.shell + ' with its web address and model name in place of ADDRESS and MODEL. Any key '
      + 'is typed there, never on this page. Then press Refresh.'}) : null,
    m.hasKey && m.apiCommand ? copyBlock('Command to run in ' + m.shell, m.apiCommand, 'set-api') : null,
    el('h3', {text: 'Prompts from members'}),
    el('label', {className: 'set-choice'}, el('input', {type: 'checkbox', id: 'set-accept', checked: m.accept.on}),
      'Let members of my network send prompts to this machine'),
    field('set-daily', 'At most this many prompts a day', daily, '1 to 500. Only a listening machine receives them.'),
    action('accept', 'Save prompts setting', () => saveAsked('accept', {state: $('set-accept').checked ? 'on' : 'off',
      daily: Number(value('set-daily'))}, 'Turned on.', 'Let members send prompts to this machine?', 'Turn on')),
    el('h3', {text: 'Browser'}),
    el('label', {className: 'set-choice'}, el('input', {type: 'checkbox', id: 'set-browser', checked: m.browser,
      'aria-describedby': m.assistant === 'claude' ? null : 'set-browser-help'}),
      'Let my own chat use my Chrome browser; I approve every step. It does not work if Claude Code is set to never ask.'),
    m.assistant === 'claude' ? null : el('p', {id: 'set-browser-help', className: 'set-help',
      text: 'Browser steps need Claude Code on this machine.'}),
    action('browser', 'Save browser setting', async () => ({text: 'Saved.', lines: (await post('browser',
      {state: $('set-browser').checked ? 'on' : 'off'})).lines})));
}

function joinCard(m) {
  const kids = [];
  if (!m.hasKey) kids.push(el('p', {className: 'set-fact', text: 'Make this machine\'s key first (This machine, above).'}));
  else if (m.joined || m.rejoinPending) {
    kids.push(el('p', {className: 'set-fact', text: m.joined ? 'Joined as ' + m.name + '.'
      : 'A new key waits for its certificate from the network owner.'}),
    m.joined ? copyBlock('Network fingerprint', m.networkFingerprint || 'unknown', 'set-netfp') : null,
    m.rejoin ? el('p', {className: 'set-help', text: 'To join again with a new certificate, save the one the network '
      + 'owner sends as ' + m.name + '.crt in the folder you run this from, then run this in ' + m.shell + '.'}) : null,
    m.rejoin ? copyBlock('Command to run in ' + m.shell, m.rejoin, 'set-rejoin') : null);
  } else {
    kids.push(el('h3', {text: '1. Send this to the network owner'}),
      copyBlock('Request', m.request, 'set-request'), copyBlock('Request fingerprint', m.requestFingerprint, 'set-reqfp'),
      el('p', {className: 'set-help', text: 'Read the fingerprint to the owner by phone or in person, not in the same message.'}),
      el('h3', {text: '2. Paste what the owner sends back'}),
      field('set-cert', 'This machine\'s certificate', box({}), 'One BEGIN CERTIFICATE block. Never paste a key here.'),
      field('set-netcert', 'Network certificate', box({}), 'One BEGIN CERTIFICATE block (network.crt).'),
      field('set-fp', 'Network fingerprint the owner told you', input({}), '64 hexadecimal characters; spaces and colons are fine.'),
      action('join', 'Join the network', async () => ({text: 'Joined.', next: 'set-conn-title', lines: [], connector: (await post('join',
        {certificate: value('set-cert'), networkCertificate: value('set-netcert'), fingerprint: value('set-fp')})).connector}), true));
  }
  return card('set-join', 'Join a network', 'Joining pins the network certificate as the only one this machine trusts.',
    ...kids);
}

function connectionsCard(m) {
  if (!m.joined) {
    return card('set-conn', 'Connections', null, el('p', {className: 'set-fact', text: 'Join a network first.'}));
  }
  const list = el('ul', {className: 'set-list'}, ...m.seeds.map((seed) => el('li', {className: 'set-item'},
    el('span', {className: 'set-mono set-grow', text: seed}),
    el('button', {type: 'button', className: 'btn btn-small', text: 'Remove', 'aria-label': 'Remove ' + seed,
      on: () => perform('seeds', async () => ({text: 'Removed ' + seed + '.', lines: (await post('seeds',
        {action: 'remove', seed})).lines}))}))));
  const share = m.share;
  const mode = share ? share.mode : 'off';
  return card('set-conn', 'Connections', 'Where this machine starts its exchanges, and whether it listens.',
    el('h3', {text: 'Machines to contact first'}),
    m.seeds.length ? list : el('p', {className: 'set-fact', text: 'None yet.'}),
    field('set-seed', 'Add a machine to contact first', input({placeholder: '203.0.113.7:7700'}),
      'The address and port of a member that listens, for example 203.0.113.7:7700.'),
    action('seeds', 'Add machine', async () => ({text: 'Added.', lines: (await post('seeds', {action: 'add',
      seed: value('set-seed').trim()})).lines})),
    el('h3', {text: 'Sharing (listening for other members)'}),
    el('p', {className: 'set-fact', text: share ? 'Sharing ' + share.mode + ' at ' + share.host + ':' + share.port
      + '. Background listener: ' + m.service + '.' : 'Not sharing: this machine connects outward only.'}),
    choice('set-mode', 'Listen', [['off', 'Off'], ['local', 'Local network (private address)'],
      ['public', 'Public (a router-forwarded port or a cloud machine)']], mode),
    field('set-host', 'Listen address', input({value: share ? share.host : ''}), 'A specific address, never 0.0.0.0.'),
    field('set-port', 'Port', input({type: 'number', min: '1', max: '65535', inputmode: 'numeric',
      value: share ? String(share.port) : ''})),
    field('set-allow', 'Allowed source ranges (optional)', input({placeholder: '198.51.100.0/24, 2001:db8::/48'}),
      'Only used in the firewall step shown after saving; the node never runs a firewall command.'),
    action('share', 'Save sharing', async () => {
      const chosen = picked('set-mode');
      const body = chosen === 'off' ? {state: 'off'} : {state: 'on', mode: chosen, host: value('set-host').trim(),
        port: Number(value('set-port')), allow: value('set-allow').trim()};
      return {text: chosen === 'off' ? 'Sharing off.' : 'Sharing on. Run the firewall step below yourself.',
        lines: (await post('share', body)).lines};
    }));
}

function ownerCard(s) {
  const shell = s.machine.shell;
  if (!s.owner) {
    return card('set-owner', 'Network owner', 'Start a new network with this machine holding its key.',
      el('p', {className: 'set-fact', text: 'Only on the one machine that will own the network; do this before joining. '
        + 'Skip this if you are joining someone else\'s network.'}),
      copyBlock('Command to run in ' + shell, s.create, 'set-create'),
      el('p', {className: 'set-help', text: 'It asks for a new passphrase twice in the terminal. Keep this machine off the '
        + 'internet if you can. Then press Refresh.'}));
  }
  const issued = s.owner.issued;
  const active = issued.filter((row) => row.state === 'active');
  const register = set.out.register && set.out.register.preview;
  const revoke = set.out.revoke && set.out.revoke.preview;
  const select = el('select', {}, ...active.map((row) => el('option', {value: row.name, text: row.name})));
  select.addEventListener('change', () => {   // The chosen machine's newest known entry number to start from.
    $('set-rev-seq').value = String((active.find((row) => row.name === select.value) || {head: 0}).head);
  });
  return card('set-owner', 'Network owner', 'This machine holds the network key. Signing and revoking run in a terminal.',
    copyBlock('Network fingerprint', s.owner.networkFingerprint, 'set-ownfp'),
    copyBlock('Network certificate', s.owner.networkCertificate, 'set-owncert'),
    el('h3', {text: 'Register a machine'}),
    field('set-reg-req', 'The machine\'s request', box({}), 'One BEGIN CERTIFICATE REQUEST block.'),
    field('set-reg-name', 'Its name', input({maxlength: '40', autocapitalize: 'none'}), 'The name inside the request.'),
    action('register', 'Check request', async () => {
      forget('register');
      const preview = await post('register', {request: value('set-reg-req'), name: value('set-reg-name').trim()});
      set.out.register = {preview};
      return {text: 'Checked. Run the command below.', lines: []};
    }),
    register ? el('div', {id: 'register-result', className: 'set-result'}, el('p', {className: 'set-fact'}, 'Request of ',
      el('strong', {text: register.name}), ', fingerprint:'), el('p', {className: 'set-mono', text: register.fingerprint}),
      copyBlock('Command to run in ' + shell, register.command, 'set-reg-cmd'),
      el('p', {className: 'set-help', text: 'The terminal asks the passphrase and prints the request fingerprint again '
        + 'before it signs: compare that terminal line with the machine\'s owner, out of band. Then press Refresh.'})) : null,
    el('h3', {text: 'Issued certificates'}),
    issued.length ? el('ul', {className: 'set-list'}, ...issued.map((row) => el('li', {className: 'set-item set-issued'},
      el('div', {className: 'set-grow'}, el('strong', {text: row.name}), ' ', el('span', {className: 'chip chip-' + row.state,
        text: STATES[row.state] || row.state}), el('p', {className: 'set-help set-mono', text: row.fingerprint}),
      el('p', {className: 'set-help', text: 'Issued ' + row.date + (row.state === 'active' ? ', newest entry number '
        + 'known: ' + row.head : '')})), row.certificate ? copyButton(row.name + '\'s certificate', row.certificate) : null)))
      : el('p', {className: 'set-fact', text: 'None yet.'}),
    active.length ? el('div', {}, el('h3', {text: 'Revoke a machine'}), field('set-rev-name', 'Machine', select),
      field('set-rev-seq', 'Keep its entries up to number', input({type: 'number', min: '0', inputmode: 'numeric',
        value: String(active[0].head)}), 'Its newest entry number known here is shown above; its entries after this '
        + 'number are dropped.'),
      action('revoke', 'Show revoke command', async () => {
        forget('revoke');
        const preview = await post('revoke', {name: value('set-rev-name'), afterSeq: Number(value('set-rev-seq'))});
        set.out.revoke = {preview};
        return {text: 'Run the command below.', lines: []};
      }), revoke ? el('div', {id: 'revoke-result', className: 'set-result'}, el('p', {className: 'set-fact', text: 'Newest entry number known for '
        + revoke.name + ': ' + revoke.head}), copyBlock('Command to run in ' + shell, revoke.command, 'set-rev-cmd'))
        : null) : null);
}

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

function liveText(live) {
  if (!live) return 'No status in the last 15 minutes.';
  const rows = (live.sessions || []).map((row) => row.folder + ' (' + row.client + ')').join(', ');
  return (live.busy ? 'Busy' : 'Idle') + ', ' + live.sessionCount + ' session' + (live.sessionCount === 1 ? '' : 's')
    + (rows ? ': ' + rows : '') + ', as of ' + live.age + ' s ago.';
}

function membersCard(members) {
  const when = (seconds) => (seconds ? new Date(seconds * 1000).toLocaleString() : 'never');
  return card('set-members', 'Members', members.length + ' other member' + (members.length === 1 ? '' : 's')
    + ' known to this machine. Read again with Refresh.', members.length ? el('ul', {className: 'set-list'},
    ...members.map((m) => el('li', {className: 'set-item set-member'}, el('div', {className: 'set-grow'},
      el('strong', {text: m.name}), ' ', el('span', {className: 'chip chip-' + m.state, text: STATES[m.state] || m.state}),
      el('p', {className: 'set-help', text: (m.address ? m.mode + ' at ' + m.address : 'Connects outward') + ' · newest entry '
        + m.head + ' · last exchange ' + when(m.lastExchange)}),
      el('p', {className: 'set-help', text: liveText(m.live)}),
      el('p', {className: 'set-help set-mono', text: m.fingerprint})))))
    : el('p', {className: 'set-fact', text: 'No other member yet. Members appear after this machine exchanges with the network.'}));
}

function render() {
  const s = set.state;
  const cards = [machineCard(s.machine), joinCard(s.machine), connectionsCard(s.machine)];
  if (s.owner || s.create) cards.push(ownerCard(s));
  cards.push(membersCard(s.members));
  $('set-body').replaceChildren(...cards);
}

async function load() {
  const response = await api('/api/settings');
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error || 'Settings could not be read.');
  set.state = await response.json();
  if (page.state) page.state.machine = set.state.machine.name;
  $('machine').textContent = set.state.machine.name || 'this machine';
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
  try {
    await load();
    $('set-notice').hidden = true;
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
