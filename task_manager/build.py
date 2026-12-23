"""Only the CI archive includes the immutable build record."""
import json
from pathlib import Path

_record = Path(__file__).with_suffix('.json')
_info = json.loads(_record.read_bytes()) if _record.exists() else {'version': '3.0.0-dev.3', 'commit': 'local'}
VERSION = _info['version']
COMMIT = _info['commit']
