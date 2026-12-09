"""Small local preferences file, independent from KiCad's own settings."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile


def settings_path():
    override = os.environ.get('LIBRARY_IMPORTER_SETTINGS')
    if override:
        return Path(override)
    return Path(os.environ.get('APPDATA', Path.home()/'.config'))/'kicad'/'10.0'/'library_importer'/'settings.json'


def load_settings():
    try:
        value = json.loads(settings_path().read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(values):
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Source removal/move is always a fresh, explicit choice in the import UI.
    values = {k: v for k, v in values.items() if k not in {'source_action', 'delete_source'}}
    data = json.dumps(values, ensure_ascii=False, indent=2)+'\n'
    handle, tmp = tempfile.mkstemp(prefix='.settings-', dir=path.parent)
    try:
        with os.fdopen(handle, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
