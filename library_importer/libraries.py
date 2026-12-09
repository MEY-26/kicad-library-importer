"""Read KiCad library tables and propose registration without mutating them.

KiCad 10 can link one library table from another using ``type Table``.  The
discovery functions resolve these links and path variables but never execute
anything in a library.  Installed KiCad libraries are read-only destinations
from the importer's point of view; imports use managed user companions instead.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sys


VERSION = '10.0'
_TABLE_LIMIT = 8 * 1024 * 1024
_MAX_DEPTH = 24
_VARIABLE = re.compile(r'\$\{([^}]+)\}|\$\(([^)]+)\)')


class LibraryError(ValueError):
    """A library path or table needs correction before it can be registered."""


@dataclass
class _Atom:
    value: str


@dataclass
class _List:
    items: list
    start: int
    end: int


def _parse(text: str) -> _List:
    """Small bounded, span-preserving parser for library tables only."""
    if len(text.encode('utf-8')) > _TABLE_LIMIT:
        raise LibraryError('Library table exceeds the 8 MiB limit.')
    stack = []
    roots = []
    i, size, count = 0, len(text), 0
    while i < size:
        c = text[i]
        if c.isspace() or c == '\ufeff':
            i += 1
            continue
        if c in '#;':
            newline = text.find('\n', i)
            i = size if newline < 0 else newline + 1
            continue
        if c == '(':
            if len(stack) >= _MAX_DEPTH:
                raise LibraryError('Library table nesting is too deep.')
            node = _List([], i, -1)
            (stack[-1].items if stack else roots).append(node)
            stack.append(node)
            i += 1
            continue
        if c == ')':
            if not stack:
                raise LibraryError('Unexpected closing parenthesis in library table.')
            stack.pop().end = i + 1
            i += 1
            continue
        if not stack:
            raise LibraryError('Unexpected text outside library table.')
        if c == '"':
            i += 1
            chars = []
            while i < size and text[i] != '"':
                if text[i] == '\\':
                    i += 1
                    if i >= size:
                        raise LibraryError('Incomplete string escape in library table.')
                    escaped = text[i]
                    chars.append({'n': '\n', 'r': '\r', 't': '\t'}.get(escaped, escaped))
                else:
                    chars.append(text[i])
                i += 1
            if i >= size:
                raise LibraryError('Unterminated string in library table.')
            value = ''.join(chars)
            i += 1
        else:
            start = i
            while i < size and not text[i].isspace() and text[i] not in '()':
                i += 1
            value = text[start:i]
        stack[-1].items.append(_Atom(value))
        count += 1
        if count > 200000:
            raise LibraryError('Library table contains too many tokens.')
    if stack or len(roots) != 1:
        raise LibraryError('Library table must contain one balanced root expression.')
    return roots[0]


def _head(node) -> str:
    return node.items[0].value if isinstance(node, _List) and node.items and isinstance(node.items[0], _Atom) else ''


def _fields(node: _List) -> dict:
    result = {}
    for child in node.items[1:]:
        key = _head(child)
        if key and len(child.items) >= 2 and isinstance(child.items[1], _Atom):
            if key in result:
                raise LibraryError(f'Duplicate {key!r} property in library entry.')
            result[key] = child.items[1].value
    result['disabled'] = any(_head(c) == 'disabled' for c in node.items[1:])
    return result


def _table(path: Path, kind: str, missing_ok=False):
    if not path.exists():
        if not missing_ok:
            raise LibraryError(f'Library table not found: {path}')
        text = f'({kind}\n  (version 7)\n)\n'
    else:
        if path.stat().st_size > _TABLE_LIMIT:
            raise LibraryError(f'Library table exceeds the 8 MiB limit: {path}')
        # Keep BOM/newline style intact: registrations append to the existing
        # table text and must not reformat unrelated entries.
        text = path.read_bytes().decode('utf-8')
    root = _parse(text)
    if _head(root) != kind:
        raise LibraryError(f'Expected {kind}, found {_head(root)!r}: {path}')
    entries = []
    for node in root.items[1:]:
        if _head(node) == 'lib':
            fields = _fields(node)
            if not all(fields.get(key) for key in ('name', 'type', 'uri')):
                raise LibraryError(f'Incomplete library entry in {path}')
            entries.append(fields)
    return text, root, entries


def _default_config_dir() -> Path:
    override = os.environ.get('KICAD_CONFIG_HOME')
    if override:
        return Path(override).expanduser() / VERSION
    if os.name == 'nt':
        return Path(os.environ.get('APPDATA', str(Path.home() / 'AppData/Roaming'))) / 'kicad' / VERSION
    if sys.platform == 'darwin':
        return Path.home() / 'Library/Preferences/kicad' / VERSION
    return Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config'))) / 'kicad' / VERSION


def _absolute(path, parent=None) -> Path:
    result = Path(path).expanduser()
    if not result.is_absolute() and parent is not None:
        result = Path(parent) / result
    return result.resolve(strict=False)


def _environment(config: Path, project_dir=None) -> dict:
    result = {}
    common = config / 'kicad_common.json'
    if common.exists() and common.stat().st_size <= _TABLE_LIMIT:
        try:
            settings = json.loads(common.read_text(encoding='utf-8-sig'))
            vars_ = settings.get('environment', {}).get('vars', {})
            if isinstance(vars_, dict):
                result.update({str(k): str(v) for k, v in vars_.items() if isinstance(v, (str, int, float))})
        except (ValueError, OSError):
            pass
    # Process variables take precedence, matching KiCad's Configure Paths rules.
    result.update(os.environ)
    if project_dir is not None:
        result['KIPRJMOD'] = str(_absolute(project_dir))
    # KiCad internally supplies these built-ins; a standalone launched importer
    # does not necessarily inherit them as operating-system variables.
    if os.name == 'nt':
        prefix = Path(os.environ.get('PROGRAMFILES', 'C:/Program Files')) / 'KiCad' / VERSION / 'share/kicad'
    elif sys.platform == 'darwin':
        prefix = Path('/Applications/KiCad/KiCad.app/Contents/SharedSupport')
    else:
        prefix = Path('/usr/share/kicad')
    for variable, suffix in ((f'KICAD{VERSION.split(".")[0]}_SYMBOL_DIR', 'symbols'),
                             (f'KICAD{VERSION.split(".")[0]}_FOOTPRINT_DIR', 'footprints'),
                             (f'KICAD{VERSION.split(".")[0]}_3DMODEL_DIR', '3dmodels'),
                             (f'KICAD{VERSION.split(".")[0]}_TEMPLATE_DIR', 'template')):
        if variable not in result and (prefix / suffix).exists():
            result[variable] = str(prefix / suffix)
    return result


def _resolve_uri(uri: str, environment: dict, parent: Path) -> Path:
    value = uri
    for _ in range(16):
        unknown = set()
        def expand(match):
            key = match.group(1) or match.group(2)
            if key not in environment:
                unknown.add(key)
                return match.group(0)
            return str(environment[key])
        updated = _VARIABLE.sub(expand, value)
        if unknown:
            raise LibraryError('Unresolved KiCad path variable(s): ' + ', '.join(sorted(unknown)))
        if updated == value:
            break
        value = updated
    if _VARIABLE.search(value):
        raise LibraryError('Recursive KiCad path variables in ' + uri)
    if re.match(r'^[a-z][a-z0-9+.-]*://', value, flags=re.I):
        raise LibraryError('Remote library URI is not a local import destination: ' + uri)
    return _absolute(value, parent)


def _under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _bundled(path: Path, environment: dict) -> bool:
    normal = str(path).replace('\\', '/').casefold()
    if '/program files/' in normal and '/kicad/' in normal:
        return True
    if normal.startswith(('/usr/share/kicad/', '/usr/local/share/kicad/', '/applications/kicad/')):
        return True
    for key, value in environment.items():
        if re.fullmatch(r'KICAD\d+_(SYMBOL|FOOTPRINT)_DIR', key):
            try:
                root = _resolve_uri(str(value), environment, Path.cwd())
            except LibraryError:
                continue
            if _under(path, root):
                return True
    return False


def _can_write(path: Path) -> bool:
    parent = path
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    return os.access(parent, os.W_OK)


def _collect(table_path: Path, kind: str, scope: str, environment: dict,
             warnings: list, active=None, depth=0) -> list:
    active = set() if active is None else active
    identity = str(table_path).casefold() if os.name == 'nt' else str(table_path)
    if identity in active:
        warnings.append(f'Linked library-table cycle ignored: {table_path}')
        return []
    if depth >= _MAX_DEPTH:
        warnings.append(f'Linked library-table depth limit reached: {table_path}')
        return []
    try:
        _, _, entries = _table(table_path, kind)
    except (LibraryError, OSError, UnicodeError) as error:
        warnings.append(str(error))
        return []
    collected = []
    active = active | {identity}
    for entry in entries:
        try:
            path = _resolve_uri(entry['uri'], environment, table_path.parent)
        except LibraryError as error:
            warnings.append(f'{entry["name"]}: {error}')
            continue
        if entry['type'].casefold() == 'table':
            if not entry['disabled']:
                collected.extend(_collect(path, kind, scope, environment, warnings, active, depth + 1))
            continue
        supplied = _bundled(path, environment)
        native = entry['type'].casefold() == 'kicad'
        collected.append({'name': entry['name'], 'path': str(path), 'raw_uri': entry['uri'],
                          'scope': scope, 'writable': native and not supplied and not entry['disabled'] and _can_write(path),
                          'bundled': supplied, 'format': entry['type'], 'enabled': not entry['disabled'],
                          'table_path': str(table_path), 'description': entry.get('descr', '')})
    return collected


def discover_libraries(config_dir=None, project_dir=None) -> dict:
    """Enumerate effective global/project libraries, including linked tables.

    Project entries shadow global entries of the same nickname, as in KiCad.
    Duplicate nicknames inside one scope are retained only once and reported.
    Unresolved/nonlocal URIs are reported, never expanded using shell execution.
    """
    config = _absolute(config_dir) if config_dir is not None else _default_config_dir()
    environment = _environment(config, project_dir)
    result = {'symbols': [], 'footprints': [], 'warnings': []}
    for key, filename, kind in (('symbols', 'sym-lib-table', 'sym_lib_table'),
                                ('footprints', 'fp-lib-table', 'fp_lib_table')):
        by_name = {}
        scopes = [('global', config)]
        if project_dir is not None:
            scopes.append(('project', _absolute(project_dir)))
        for scope, directory in scopes:
            path = directory / filename
            if not path.exists():
                continue
            entries = _collect(path, kind, scope, environment, result['warnings'])
            seen = set()
            for entry in entries:
                name = entry['name']
                if name in seen:
                    result['warnings'].append(f'Duplicate {scope} library nickname {name!r} in {filename}.')
                    continue
                seen.add(name)
                by_name[name] = entry
        result[key] = sorted(by_name.values(), key=lambda row: row['name'].casefold())
    return result


def infer_category(inspection: dict) -> str:
    """Suggest a category from explicit descriptions, references and asset names."""
    symbols = inspection.get('symbols', [])
    footprints = inspection.get('footprints', [])
    text = ' '.join(str(part.get(key, '')) for part in symbols + footprints
                    for key in ('name', 'description', 'reference', 'tags')).casefold()
    references = {str(item.get('reference', '')).strip().rstrip('?*').upper() for item in symbols}
    # Specific component types precede broad words such as "integrated".
    rules = [('Diode', r'\b(diode|zener|schottky|rectifier|led)\b', {'D', 'LED'}),
             ('Switch', r'\b(switch|pushbutton|tactile|keypad)\b', {'S', 'SW'}),
             ('Connector', r'\b(connector|header|receptacle|socket|terminal block)\b', {'J', 'P'}),
             ('Transistor', r'\b(transistor|mosfet|igbt|jfet)\b', {'Q'}),
             ('Resistor', r'\b(resistor|potentiometer|thermistor)\b', {'R', 'RV'}),
             ('Capacitor', r'\b(capacitor)\b', {'C'}),
             ('Inductor', r'\b(inductor|ferrite|choke)\b', {'L', 'FB'}),
             ('IC', r'\b(microcontroller|integrated circuit|amplifier|regulator|driver|logic)\b', {'U', 'IC'})]
    for category, pattern, refs in rules:
        if re.search(pattern, text) or references & refs:
            return category
    return 'Imported'


def _nickname(value: str) -> str:
    value = str(value).strip()
    if not value or any(c in value for c in '<>:\\/|?*"') or any(ord(c) < 32 for c in value):
        raise LibraryError('Choose a library nickname without path separators, reserved filename characters or control characters.')
    reserved = {'CON', 'PRN', 'AUX', 'NUL'} | {f'{stem}{n}' for stem in ('COM', 'LPT') for n in range(1, 10)}
    if value in {'.', '..'} or value.endswith('.') or value.split('.')[0].upper() in reserved:
        raise LibraryError('Invalid library nickname.')
    return value


def destination_for(category, name=None, base_dir=None) -> dict:
    """Return a managed user destination; ``name`` is an exact nickname.

    Supplying ``base_dir`` uses that directory as the managed library root.
    The function returns paths only and creates no directories.
    """
    category = re.sub(r'[^\w.-]+', '_', str(category or 'Imported'), flags=re.UNICODE).strip('_.') or 'Imported'
    nickname = _nickname(name if name is not None else 'User_' + category)
    if base_dir is None:
        root = Path.home() / 'Documents/KiCad' / VERSION / 'libraries/Imported'
    else:
        root = _absolute(base_dir)
    directory = root / nickname
    return {'symbol_library_path': str(directory / (nickname + '.kicad_sym')),
            'footprint_library_path': str(directory / (nickname + '.pretty')),
            'symbol_nickname': nickname, 'footprint_nickname': nickname,
            'model_directory': str(directory / (nickname + '.3dshapes')),
            'source_archive_directory': str(directory / 'ImportedSources')}


def _quote(value: str) -> str:
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t') + '"'


def _registration(name, target, path: Path, kind: str, environment: dict):
    name = _nickname(name)
    target_path = _absolute(target)
    text, root, entries = _table(path, kind, missing_ok=True)
    warnings = []
    effective = _collect(path, kind, 'registration', environment, warnings) if path.exists() else []
    # A broken linked table could hide the requested nickname. Refuse an
    # ambiguous registration instead of creating a shadow entry silently.
    if warnings:
        raise LibraryError('Cannot safely register into this table: ' + '; '.join(warnings))
    matches = [entry for entry in effective if entry['name'] == name]
    direct = [entry for entry in entries if entry['name'] == name]
    if len(matches) > 1 or len(direct) > 1:
        raise LibraryError(f'Ambiguous existing library nickname: {name}')
    if matches:
        existing = matches[0]
        if _absolute(existing['path']) != target_path or existing['format'].casefold() != 'kicad':
            raise LibraryError(f'Library nickname {name!r} already points to another path or format.')
        if not existing['enabled']:
            raise LibraryError(f'Existing library {name!r} is disabled; enable it in KiCad first.')
        return None
    if direct:
        raise LibraryError(f'Library nickname {name!r} is already used by a linked table.')
    uri = target_path.as_posix()
    project = environment.get('KIPRJMOD')
    if project:
        project_path = _absolute(project)
        if _under(target_path, project_path):
            uri = '${KIPRJMOD}/' + target_path.relative_to(project_path).as_posix()
    newline = '\r\n' if '\r\n' in text else '\n'
    entry = f'  (lib (name {_quote(name)}) (type "KiCad") (uri {_quote(uri)}) (options "") (descr "Imported components"))'
    # Append immediately before the root's closing parenthesis. All unrelated
    # entries, links, comments, ordering and version fields remain byte-for-byte.
    close = root.end - 1
    before = text[:close]
    join = '' if before.endswith(('\n', '\r')) else newline
    updated = before + join + entry + newline + text[close:]
    _parse(updated)
    return {'path': str(path), 'data': updated.encode('utf-8'), 'kind': 'library_table',
            'before_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest() if path.exists() else None}


def register_writes(symbol_name, symbol_path, footprint_name, footprint_path,
                    config_dir=None, project_dir=None) -> list:
    """Propose global or project table updates for the import transaction.

    Use ``None`` for both nickname/path of a side without assets. Existing
    equal registrations produce no write. Conflicting names are never replaced.
    All validation finishes before any proposed bytes are returned.
    """
    config = _absolute(config_dir) if config_dir is not None else _default_config_dir()
    directory = _absolute(project_dir) if project_dir is not None else config
    environment = _environment(config, project_dir)
    pending = []
    for name, target, filename, kind, suffix in (
            (symbol_name, symbol_path, 'sym-lib-table', 'sym_lib_table', '.kicad_sym'),
            (footprint_name, footprint_path, 'fp-lib-table', 'fp_lib_table', '.pretty')):
        if not name and not target:
            continue
        if not name or not target:
            raise LibraryError('A library nickname and path must be supplied together.')
        target_path = _absolute(target)
        if target_path.suffix.casefold() != suffix:
            raise LibraryError(f'Expected a {suffix} destination: {target_path}')
        if _bundled(target_path, environment):
            raise LibraryError('Installed KiCad libraries are protected; choose a managed user library.')
        proposal = _registration(name, target_path, directory / filename, kind, environment)
        if proposal:
            pending.append(proposal)
    return pending
