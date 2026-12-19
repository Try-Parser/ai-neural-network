"""DEMO ONLY: set the member's seeds, learning file and forbidden-terms file in its config.json (an owner edit)."""
import json
from pathlib import Path
import sys

folder = Path('/data/.peer-node')
config = json.loads((folder / 'config.json').read_text(encoding='utf-8'))
config['seeds'] = list(sys.argv[1:])
config['learning_file'] = '/data/notes/peer-lessons.md'
config['forbidden_terms'] = '/release/demo/demo-terms.txt'
Path(config['learning_file']).parent.mkdir(parents=True, exist_ok=True)
(folder / 'config.json').write_text(json.dumps(config, indent=1, sort_keys=True) + '\n', encoding='utf-8')
print('configured seeds=%s' % config['seeds'])
