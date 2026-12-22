"""Which assistant answers prompts on this machine (section 22.5): Claude Code, an OpenAI-compatible server, or none.

Everything that depends on the kind of assistant asks here. The run modules are imported inside the functions that
start a run: store.py needs this module, and assistant.py and tools.py need store.py.
"""
from . import api_wire

DAMAGED = 'The stored provider is not valid; run assistant api again in the terminal.'


def _entry(config):
    found = config.get('assistant')
    return found if isinstance(found, dict) else {}


def kind(config):
    """claude, api or none (anything unknown, or an api entry that fails its check, is none)."""
    entry = _entry(config)
    if entry.get('kind') == 'claude' or api_wire.provider(entry) is not None:
        return entry['kind']
    return 'none'


def can_answer(config):
    """This machine has an assistant for prompts, its owner's and its members' alike."""
    return kind(config) != 'none'


def label(config):
    """The assistant in words; empty when there is none."""
    provider = api_wire.provider(_entry(config))
    if provider is not None:
        return '%s at %s' % (provider['model'], api_wire.shown_host(provider['address']))
    return 'Claude Code' if kind(config) == 'claude' else ''


def damaged(config):
    """The stored entry names an api server and fails its check (address, model or effort): nothing answers here."""
    entry = _entry(config)
    return entry.get('kind') == 'api' and api_wire.provider(entry) is None


def stays_here(config):
    """An own chat must not leave this computer: the assistant is a server on it, or a damaged api entry, because
    nobody can say what the owner had chosen."""
    provider = api_wire.provider(_entry(config))
    return api_wire.loopback(provider['address']) if provider is not None else damaged(config)


def own_run(node, script, prompt, chrome=None, on_asked=None):
    """The run of a prompt the owner typed on this machine's chat page; chrome and on_asked are Claude Code's."""
    from . import api_run, assistant
    if kind(node.config) == 'api':
        return api_run.ApiRun(node, api_wire.provider(node.config['assistant']), prompt, own=True)
    return assistant.OwnRun(assistant.command(node.config['assistant']),
                            assistant.mcp_command(script, node.folder, plain=True), prompt, on_asked=on_asked,
                            chrome=chrome)


def delegated_run(node, script, text, deadline):
    """The run of a member's prompt: the shared-lesson cache search is all it can reach."""
    from . import api_run, assistant
    if kind(node.config) == 'api':
        return api_run.ApiRun(node, api_wire.provider(node.config['assistant']), text, deadline=deadline)
    return assistant.Run(assistant.command(node.config['assistant']),
                         assistant.mcp_command(script, node.folder, exchange=False),
                         node.folder / assistant.RUN_FOLDER, text, deadline=deadline)
