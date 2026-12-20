"""Shared helpers for tests of the Claude run connector: recorded events, plans for fake_claude.py, a fake run."""
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
FAKE = HERE / 'fake_claude.py'
FAKE_COMMAND = [sys.executable, '-I', '-B', str(FAKE)]


def recorded(name):
    return [json.loads(line) for line in (HERE / 'fixtures' / name).read_text(encoding='utf-8').splitlines() if line]


def init_event(**changes):
    """The system/init event recorded from Claude Code 2.1.281 (build step 0), with fields replaced."""
    event = next(item for item in recorded('claude-2.1.281-text.jsonl') if item.get('subtype') == 'init')
    event.update(changes)
    return event


def text(chunk):
    return {'type': 'stream_event', 'event': {'type': 'content_block_delta', 'index': 0,
                                              'delta': {'type': 'text_delta', 'text': chunk}}}


def result(answer, error=False, subtype=None):
    event = {'type': 'result', 'subtype': subtype or ('error_during_execution' if error else 'success'),
             'is_error': error}
    if answer is not None:
        event['result'] = answer
    return event


def assistant_text(words):
    """An assistant message event (the model's whole turn), as the CLI prints it after the deltas."""
    return {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': words}]}}


def plan(test_case, lines, **options):
    """A plan file for fake_claude.py and the environment that names it."""
    folder = tempfile.mkdtemp()
    test_case.addCleanup(lambda: __import__('shutil').rmtree(folder, ignore_errors=True))
    record = Path(folder) / 'record.json'
    path = Path(folder) / 'plan.json'
    path.write_text(json.dumps(dict({'lines': lines, 'record': str(record)}, **options)), encoding='utf-8')
    return dict(os.environ, FAKE_CLAUDE_PLAN=str(path)), record, Path(folder)


def at(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute).timestamp()
