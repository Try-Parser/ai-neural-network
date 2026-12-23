// Settings view of the chat page: its cards, in plain words, only those that matter in this machine's state (settings.js
// has the actions, refusals and focus; it loads after this file and calls render). A part that is rare or technical sits
// in a closed fold; a line that says who may read a chat, or what a change costs, never does.
'use strict';

const COMMAND = (m) => 'Command to run in ' + m.shell;
const PASTE = (m) => (m.shell === 'PowerShell'
  ? 'Open PowerShell (press the Windows key, type PowerShell, press Enter), paste the command and press Enter.'
  : 'Open a terminal, paste the command and press Enter.');

const fact = (text) => el('p', {className: 'set-fact', text});
const help = (text) => el('p', {className: 'set-help', text});

function steps(...items) {   // Numbered steps: what to do, then where and with what.
  return el('ol', {className: 'set-steps'}, ...items.filter(Boolean).map(([title, ...kids]) =>
    el('li', {}, el('p', {className: 'set-step', text: title}), ...kids)));
}

function refreshButton() {
  const button = el('button', {type: 'button', className: 'btn', text: 'Refresh'});
  button.addEventListener('click', () => $('set-refresh').click());
  return button;
}

function netChoice(id, title, line, ...kids) {   // One of two ways into a network; opening one closes the other.
  const node = fold(id, title, ...kids);
  node.classList.add('set-pick');
  node.setAttribute('name', 'set-net-choice');
  node.firstChild.replaceChildren(el('span', {}, el('span', {className: 'set-pick-title', text: title}),
    el('span', {className: 'set-help', text: line})));
  return node;
}

const inOneLine = (result) => result && {...result, text: [result.text, ...(result.lines || [])].join(' '), lines: []};

function nameCard() {
  return card('set-start', 'Name this machine', 'This comes first. Other people may see the name, so do not use your own or '
    + 'your company\'s.',
  field('set-name', 'Name', input({maxlength: '40', autocapitalize: 'none', placeholder: 'home-pc'}),
    'Small letters, digits and "-", up to 40. This also makes a secret key, which never leaves this machine.'),
  action('init', 'Save name', async () => {
    const name = value('set-name').trim();
    return {connector: (await post('init', {name})).connector, text: 'This machine is now called ' + name + '.',
      next: 'set-who-title', lines: []};
  }, true));
}

function whoCard(m) {
  const options = [['claude', 'Claude Code', m.choices.claude],
    ...(m.assistantLabel ? [['api', m.assistantLabel, m.choices.api]] : []), ['none', 'Nobody', m.choices.none]];
  return card('set-who', 'Who answers your chats', null, m.damaged ? fact(m.damaged) : null,
    choice('set-assistant', 'Who answers your chats', options, m.assistant, true),
    m.joined && m.reads ? el('p', {className: 'set-help set-more', text: m.reads}) : null,
    action('assistant', 'Save', async () => inOneLine(await saveAsked('assistant', {kind: picked('set-assistant')}, 'Saved.',
      'Delete the stored key?', 'Delete key and save', true)), false, 'Save who answers your chats'),
    m.hasKey && m.apiCommand ? fold('set-model', 'Use another model', steps(
      ['Copy this command and put the model\'s web address and name in place of ADDRESS and MODEL.',
        copyBlock(COMMAND(m), m.apiCommand, 'set-api')],
      [PASTE(m), help('If the model needs a key, you type it there, never on this page.')],
      ['When it says which model answers, come back and press Refresh.', refreshButton()])) : null);
}

function browserCard(m) {
  const able = m.assistant === 'claude';
  return card('set-web', 'Browser', null,
    el('label', {className: 'set-choice'}, el('input', {type: 'checkbox', id: 'set-browser', checked: m.browser,
      'aria-describedby': 'set-browser-help'}), 'Let my chat use my Chrome browser'),
    el('p', {id: 'set-browser-help', className: 'set-help', text: 'You approve every step. '
      + (able ? 'It does not work if Claude Code is set to never ask.' : 'Browser steps need Claude Code on this machine.')}),
    action('browser', 'Save', async () => {
      const on = $('set-browser').checked;
      await post('browser', {state: on ? 'on' : 'off'});
      return {text: on ? 'Saved. Your chat may use the browser.' : 'Saved. Your chat does not use the browser.', lines: []};
    }, false, 'Save browser setting'));
}

function connectCard(m, connect) {   // Also for a machine set up long ago: `init` and `join` print the line only once.
  const node = fold('set-connect', 'Connect your assistant', help('Other people in your network will see the names of your '
    + 'project folders, agents and workflows.'), steps(
    connect.command ? ['Connect Claude Code: copy this command.', copyBlock(COMMAND(m), connect.command, 'set-connect-cmd'),
      help(PASTE(m)), help('If it says that peer-node already exists, run this one first, then the one above again.'),
      copyBlock('Command that removes the earlier entry', connect.remove, 'set-connect-old')]
      : ['Connect Claude Code.', help('The command cannot be copied safely from this install. The guide (docs/README.md) shows it.')],
    ['To show the names of agents and workflows, paste this sentence into Claude Code.',
      copyBlock('Sentence', connect.sentence, 'set-connect-say')],
    ['Right after it, paste this block and send both.', copyBlock('Hook block', connect.hooks, 'set-connect-hooks')],
    ['Close and reopen your Claude Code sessions.', help('Start any agent, then open Network and monitoring: it shows '
      + 'under this machine.')]),
  fold('set-connect-more', 'Use Codex or another app', copyBlock('Lines for the app', connect.lines.join('\n'),
    'set-connect-lines')));
  node.firstChild.replaceChildren(el('div', {}, el('h2', {id: 'set-link-title', text: 'Connect your assistant'}),
    help('So that it can use the network, and shows on the monitoring page.')));
  return el('section', {id: 'set-link', className: 'set-card', 'aria-labelledby': 'set-link-title'}, node);
}

// Network, before joining ------------------------------------------------------------------------------------------
function startSteps(s) {
  const m = s.machine;
  if (!s.create) return fact('The command cannot be copied safely from this install. Type network init in a terminal yourself.');
  return steps(['Do this on one machine only: the one that will run the network.',
    help('It keeps the network\'s key, so keep it off the internet if you can. You add your other machines from it.')],
  ['Copy this command.', copyBlock(COMMAND(m), s.create, 'set-create')],
  [PASTE(m)],
  ['Type a new passphrase, twice.', help('At least 12 characters. Nothing shows while you type. Write it down and keep it: you '
    + 'need it for every machine you add, and nobody can recover it.')],
  ['When it says "Your network is started", come back and press Refresh.', refreshButton(),
    help('It worked when this card says that ' + m.name + ' is in your network.')]);
}

function joinSteps(m) {
  return steps(['Send this request code to the person who runs the network.', copyBlock('Request code', m.request, 'set-request'),
    help('Any message will do. It is not secret.' + (m.rejoinPending
      ? ' If you sent one before, send this one: this machine has a new key since.' : ''))],
  ['Read this check code to them by phone or in person, not in the same message.',
    copyBlock('Check code', m.requestFingerprint, 'set-reqfp'),
    help('It proves that nobody swapped the request code on the way.')],
  ['They send you two codes back. Paste both here.',
    field('set-cert', 'Machine code', box({}), 'It starts with BEGIN CERTIFICATE. Never paste anything that says PRIVATE KEY.'),
    field('set-netcert', 'Network code', box({}), 'It starts with BEGIN CERTIFICATE too.')],
  ['Ask them to read you the network check code, by phone or in person, and type it here.',
    field('set-fp', 'Network check code', input({}), '64 characters; spaces are fine. It proves that this is their network.')],
  ['Join.', action('join', 'Join the network', async () => ({connector: (await post('join', {certificate: value('set-cert'),
    networkCertificate: value('set-netcert'), fingerprint: value('set-fp')})).connector,
  text: 'Joined. Next: connect to another machine, below.', next: 'set-net-title', lines: []}), true),
    help('From then on this machine trusts only that network.')]);
}

function finishSteps(s) {   // This machine holds a network key and is not in its network yet.
  const m = s.machine;
  const mine = s.owner.issued.find((row) => row.name === m.name && row.state === 'active' && row.certificate);
  if (mine) {
    return [fact('Your network is started and ' + m.name + ' is signed. One step is left.'),
      action('join', 'Put this machine in your network', async () => ({connector: (await post('join', {certificate: mine.certificate,
        networkCertificate: s.owner.networkCertificate, fingerprint: s.owner.networkFingerprint})).connector,
      text: 'Joined.', next: 'set-net-title', lines: []}), true),
      m.rejoinPending ? help('If it says that the code was made for another key, the new key of ' + m.name + ' is not signed yet. '
        + 'The guide (docs/README.md) says how to replace the signed code.') : null];
  }
  return [fact('Your network is started, but ' + m.name + ' is not in it yet.'), s.owner.finish ? steps(
    ['Copy this command.', copyBlock(COMMAND(m), s.owner.finish, 'set-finish')],
    [PASTE(m), help('It asks your passphrase and shows a check code (it calls it a request fingerprint).')],
    ['Type yes if that code is the same as this one.', copyBlock('Check code of ' + m.name, m.requestFingerprint, 'set-reqfp')],
    ['Come back and press Refresh.', refreshButton()])
    : fact('Its signed code or its request is missing from the data folder. The guide (docs/README.md) says how to make a new '
      + 'key and replace it.')];
}

function newKeyFold(m, ...more) {
  return fold('set-net-more', 'Advanced', ...more, m.rotate ? el('div', {}, el('h3', {text: 'Make a new key for this machine'}),
    help('For example if the old key may have leaked. The new key waits until the network\'s owner has signed it.'),
    copyBlock(COMMAND(m), m.rotate, 'set-rotate')) : null,
  m.rejoin && !m.rejoinPending ? rejoin(m) : null);
}

function rejoin(m) {
  return el('div', {}, el('h3', {text: 'Join again with a new machine code'}), help('Save the code the network\'s owner sends as '
    + m.name + '.crt in the folder you run this from, then run it.'), copyBlock(COMMAND(m), m.rejoin, 'set-rejoin'));
}

function soloCard(s) {
  const m = s.machine;
  const reads = m.reads ? el('p', {className: 'set-help set-more', text: m.reads}) : null;   // What joining means for chats.
  if (!m.hasKey) {
    return card('set-net', 'Network', null, fact((s.owner ? 'Your network is started. ' : 'This machine is not in a network. ')
      + 'Name this machine first, above.'));
  }
  if (s.owner) return card('set-net', 'Network', null, ...finishSteps(s), reads);
  return card('set-net', 'Network', null, fact(m.name + ' is not in a network. A network lets your machines share short '
    + 'lessons and answer chats for each other.'), reads,
  netChoice('set-create-way', 'Start my own network', 'For the first of your machines.', startSteps(s)),
  netChoice('set-join-way', 'Join someone else\'s network', 'Or your own, started on another machine.', joinSteps(m)));
}

// Network, once joined ----------------------------------------------------------------------------------------------
function machineList(members) {
  const when = (seconds) => (seconds ? new Date(seconds * 1000).toLocaleString() : 'never');
  return el('ul', {className: 'set-list'}, ...members.map((row) => el('li', {className: 'set-item'}, el('div', {className: 'set-grow'},
    el('strong', {text: row.name}), ' ', el('span', {className: 'chip chip-' + row.state, text: STATES[row.state] || row.state}),
    help(liveText(row.live) + ' Last contact: ' + when(row.lastExchange) + '.')))));
}

function liveText(live) {
  if (!live) return 'No news in the last 15 minutes.';
  const rows = (live.sessions || []).map((row) => row.folder + ' (' + row.client + ')').join(', ');
  return (live.busy ? 'Busy' : 'Idle') + ', ' + live.sessionCount + ' session' + (live.sessionCount === 1 ? '' : 's')
    + (rows ? ': ' + rows : '') + ', ' + live.age + ' s ago.';
}

function machineDetails(members) {
  return el('div', {}, el('h3', {text: 'Details of the other machines'}), el('ul', {className: 'set-list'}, ...members.map((row) =>
    el('li', {className: 'set-item'}, el('div', {className: 'set-grow'}, el('strong', {text: row.name}),
      help((row.address ? 'Accepts connections at ' + row.address + ' (' + row.mode + ')' : 'Does not accept connections')
        + ' · newest entry ' + row.head), el('p', {className: 'set-help set-mono', text: row.fingerprint}))))));
}

const OWN = {   // What the owner's list says about this machine's own certificate.
  active: ' is in your network. You run the network from this machine.',
  revoked: ' was removed from your network, so the other machines do not talk to it. To bring it back, make a new key under '
    + 'Advanced; the guide (docs/README.md) says how to sign it and join again.',
  none: ' keeps the key of your network, but it is not in it: the code it uses is not one that you signed here. The guide '
    + '(docs/README.md) says how to sign it and join.',
};

function networkCard(s) {
  const m = s.machine;
  return card('set-net', 'Network', null, fact(m.name + (s.owner ? OWN[s.owner.own] || OWN.none
    : ' is in a network that another machine runs.')),
  ...(m.rejoinPending ? [fact('A new key of this machine waits to be signed by the network\'s owner.'), rejoin(m)] : []),
  el('h3', {text: 'Other machines in your network'}),
  s.members.length ? machineList(s.members) : fact(s.owner ? 'None yet. Add one below.'
    : 'None met yet. They appear after this machine connects to one, below.'),
  s.owner ? fold('set-add', 'Add another machine', addSteps(s)) : null,
  newKeyFold(m, el('div', {}, copyBlock('Network check code (fingerprint)', m.networkFingerprint || 'unknown', 'set-netfp')),
    s.members.length ? machineDetails(s.members) : null, ...(s.owner ? signedMachines(s) : [])));
}

function addSteps(s) {
  const m = s.machine;
  const register = set.out.register && set.out.register.preview;
  const sent = s.owner.issued.filter((row) => row.state === 'active' && row.name !== m.name && row.certificate);
  return steps(
    ['On the other machine: install peer node, open its chat page and Settings, and name it.',
      help('There, under Network, open "Join someone else\'s network". It shows a request code and a check code.')],
    ['Paste its request code and its name here.',
      field('set-reg-req', 'Request code of the other machine', box({}), 'It starts with BEGIN CERTIFICATE REQUEST.'),
      field('set-reg-name', 'Name of the other machine', input({maxlength: '40', autocapitalize: 'none'}), 'Exactly as it is named there.'),
      action('register', 'Check request code', async () => {
        forget('register');
        const preview = await post('register', {request: value('set-reg-req'), name: value('set-reg-name').trim()});
        set.out.register = {preview};
        return {text: 'Checked. Go on with the next step.', lines: []};
      })],
    ['Sign it in ' + m.shell + '.', register ? el('div', {id: 'register-result', className: 'set-result'},
      copyBlock('Command that signs ' + register.name, register.command, 'set-reg-cmd'),
      help('It asks your passphrase and shows a check code (it calls it a request fingerprint). Compare that code with the one '
        + 'the other machine shows, read to you by phone or in person. Type yes only if they are the same; it should also be:'),
      el('p', {className: 'set-mono', text: register.fingerprint})) : help('The command appears here after step 2.')],
    ['Press Refresh, then send both codes to the other machine.', refreshButton(),
      ...sent.map((row) => copyLine('Machine code of ' + row.name, row.certificate)),
      copyLine('Network code', s.owner.networkCertificate),
      sent.length ? null : help('The machine code appears here once it is signed.')],
    ['Read this network check code to its owner by phone or in person. They type it there and join.',
      el('p', {id: 'set-ownfp', className: 'set-mono', text: s.owner.networkFingerprint})],
    ['Connect the two.', help((m.share ? '' : 'This machine keeps the network\'s key, so others cannot connect to it. ')
      + 'On the other machine, in Settings under Connections, turn on "Let other machines connect to this one". Then type its '
      + 'address here, below, under Connections. It worked when it shows as Working in the list above.')]);
}

function copyLine(label, text) {
  return el('div', {className: 'set-item'}, el('span', {className: 'set-grow set-label', text: label}), copyButton(label, text));
}

function signedMachines(s) {
  const issued = s.owner.issued;
  const own = (row) => row.name === s.machine.name;
  const active = issued.filter((row) => row.state === 'active').sort((a, b) => own(a) - own(b));   // This machine last.
  const revoke = set.out.revoke && set.out.revoke.preview;
  const select = el('select', {}, ...active.map((row) => el('option', {value: row.name,
    text: row.name + (own(row) ? ' (this machine)' : '')})));
  select.addEventListener('change', () => {   // The chosen machine's newest known entry number to start from.
    $('set-rev-seq').value = String((active.find((row) => row.name === select.value) || {head: 0}).head);
  });
  return [el('h3', {text: 'Machines you have signed'}),
    issued.length ? el('ul', {className: 'set-list'}, ...issued.map((row) => el('li', {className: 'set-item'},
      el('div', {className: 'set-grow'}, el('strong', {text: row.name}), ' ', el('span', {className: 'chip chip-' + row.state,
        text: STATES[row.state] || row.state}), el('p', {className: 'set-help set-mono', text: row.fingerprint}),
      help('Signed ' + row.date + (row.state === 'active' ? ', newest entry number known: ' + row.head : ''))),
      row.certificate ? copyButton('Machine code of ' + row.name, row.certificate) : null))) : fact('None yet.'),
    active.length ? el('div', {}, el('h3', {text: 'Remove a machine from the network'}),
      field('set-rev-name', 'Machine', select),
      field('set-rev-seq', 'Keep its entries up to number', input({type: 'number', min: '0', inputmode: 'numeric',
        value: String(active[0].head)}), 'Its newest entry number known here is shown above; its entries after this '
        + 'number are dropped.'),
      action('revoke', 'Show the command', async () => {
        forget('revoke');
        const preview = await post('revoke', {name: value('set-rev-name'), afterSeq: Number(value('set-rev-seq'))});
        set.out.revoke = {preview};
        return {text: 'Run the command below, then press Refresh.', lines: []};
      }, false, 'Show the command that removes a machine'), revoke ? el('div', {id: 'revoke-result', className: 'set-result'},
        fact('Newest entry number known for ' + revoke.name + ': ' + revoke.head),
        copyBlock('Command that removes ' + revoke.name, revoke.command, 'set-rev-cmd')) : null) : null];
}

// Connections and prompts from other machines, once joined -----------------------------------------------------------
function connectionsCard(m, owner) {
  const list = el('ul', {className: 'set-list'}, ...m.seeds.map((seed) => el('li', {className: 'set-item'},
    el('span', {className: 'set-mono set-grow', text: seed}),
    el('button', {type: 'button', className: 'btn btn-small', text: 'Remove', 'aria-label': 'Remove ' + seed,
      on: () => perform('seeds', async () => {
        await post('seeds', {action: 'remove', seed});
        return {text: 'Removed ' + seed + '.', lines: []};
      })}))));
  return card('set-conn', 'Connections', 'Two machines can talk when one lets others connect to it and the other has its address.',
    el('h3', {text: 'Connect to another machine'}),
    m.seeds.length ? list : null,
    field('set-seed', 'Address of the other machine', input({placeholder: '203.0.113.7:7700'}), (owner && !m.share
      ? 'Others cannot connect to this machine, because it keeps the network\'s key: the other machine must let you connect. ' : '')
      + 'Its Settings page shows the address under Connections, once it lets others connect.'),
    action('seeds', 'Add address', async () => {
      await post('seeds', {action: 'add', seed: value('set-seed').trim()});
      return {text: 'Added. This machine tries it at its next contact.', lines: []};
    }),
    owner && !m.share ? fold('set-share', 'Advanced', help('This machine keeps the network\'s key. Letting others connect to it is '
      + 'refused, unless the network was started with that allowed.'), ...shareForm(m)) : el('div', {}, ...shareForm(m)));
}

function shareForm(m) {
  const share = m.share;
  const allow = fold('set-allow-more', 'Limit by address', field('set-allow', 'Only from these addresses (optional)',
    input({placeholder: '198.51.100.0/24, 2001:db8::/48'}), 'Used in the firewall step shown after saving. That step is yours to '
      + 'run; this page never changes your firewall.'));
  const where = el('div', {hidden: !share},
    field('set-host', 'Address of this machine', input({value: share ? share.host : '', placeholder: '192.168.1.20'}),
      'One specific address, never 0.0.0.0.'),
    field('set-port', 'Port', input({type: 'number', min: '1', max: '65535', inputmode: 'numeric',
      value: share ? String(share.port) : '', placeholder: '7700'}), 'Any free number, for example 7700.'), allow);
  const modes = choice('set-mode', 'Who may connect', [['off', 'Nobody'],
    ['local', 'Machines of my network on the same Wi-Fi or office network'],
    ['public', 'Machines of my network anywhere on the internet', ['This machine needs a public address, or a port your router '
      + 'forwards to it.']]], share ? share.mode : 'off');
  modes.addEventListener('change', () => { where.hidden = picked('set-mode') === 'off'; });
  return [el('h3', {text: 'Let other machines connect to this one'}),
    share ? fact('On. Others reach this machine at ' + share.host + ':' + share.port + '. '
      + (m.service === 'running' ? 'The program that waits for them is running.'
        : 'The program that waits for them is not running: save again, or start it as the guide says.')) : null,
    modes, where,
    action('share', 'Save', async () => {
      const chosen = picked('set-mode');
      const body = chosen === 'off' ? {state: 'off'} : {state: 'on', mode: chosen, host: value('set-host').trim(),
        port: Number(value('set-port')), allow: value('set-allow').trim()};
      const lines = (await post('share', body)).lines;
      return {text: chosen === 'off' ? 'Off. Nobody can connect.' : 'On. Run the firewall step below yourself, then type '
        + body.host + ':' + body.port + ' on the other machine.', lines};
    }, false, 'Save who may connect')];
}

function promptsCard(m) {
  const daily = input({type: 'number', min: '1', max: '500', value: String(m.accept.daily), inputmode: 'numeric'});
  return card('set-ask', 'Prompts from other machines', null,
    el('label', {className: 'set-choice'}, el('input', {type: 'checkbox', id: 'set-accept', checked: m.accept.on,
      'aria-describedby': 'set-accept-help'}), 'Let other machines in my network ask this one'),
    el('p', {id: 'set-accept-help', className: 'set-help', text: (m.asked ? m.asked + ' ' : '')
      + (!m.joined ? 'None can arrive now, because this machine is not in a network.' : m.share ? ''
        : 'None can arrive now, because this machine does not let others connect (Connections, above).')}),
    field('set-daily', 'At most this many a day', daily, '1 to 500.'),
    action('accept', 'Save', () => saveAsked('accept', {state: $('set-accept').checked ? 'on' : 'off',
      daily: Number(value('set-daily'))}, 'Turned on.', 'Let other machines send prompts to this one?', 'Turn on'), false,
    'Save prompts from other machines'));
}

function render() {
  const s = set.state;
  const m = s.machine;
  if (s.owner) {   // A command shown for a step that has been done since goes away.
    const active = (name) => s.owner.issued.some((row) => row.name === name && row.state === 'active');
    if (set.out.register && set.out.register.preview && active(set.out.register.preview.name)) set.out.register = {};
    if (set.out.revoke && set.out.revoke.preview && !active(set.out.revoke.preview.name)) set.out.revoke = {};
  }
  const cards = [...(m.hasKey ? [] : [nameCard()]), whoCard(m), browserCard(m), connectCard(m, s.connect)];
  if (m.joined) cards.push(networkCard(s), connectionsCard(m, Boolean(s.owner)), promptsCard(m));
  else cards.push(soloCard(s), ...(m.accept.on ? [promptsCard(m)] : []));   // Never on without being shown.
  $('set-body').replaceChildren(...cards);
}
