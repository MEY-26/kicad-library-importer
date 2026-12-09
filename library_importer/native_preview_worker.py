"""Build native preview geometry in KiCad's isolated, bundled Python runtime.

The embedded editor's pcbnew factories do not create independent boards on
every KiCad build. This worker only accesses an owned temporary preview folder;
it never loads or saves the user's open PCB.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import traceback


def _owned_request(path):
    request_path = Path(path).resolve(strict=True)
    if request_path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError('Native preview request exceeds 4 MB.')
    request = json.loads(request_path.read_text(encoding='utf-8'))
    root = Path(request['root']).resolve(strict=True)
    temp = Path(tempfile.gettempdir()).resolve()
    if (not root.is_dir() or root.parent != temp or
            not root.name.startswith('kicad-library-preview-') or
            request_path.parent != root):
        raise ValueError('Native preview request must use its own temporary folder.')
    return request, root


def _own_modules():
    os.environ['LIBRARY_IMPORTER_HEADLESS'] = '1'
    directory = Path(__file__).resolve().parent
    name = '_library_importer_preview_native'
    spec = importlib.util.spec_from_file_location(
        name, directory / '__init__.py', submodule_search_locations=[str(directory)])
    if spec is None or spec.loader is None:
        raise RuntimeError('The installed preview package could not be loaded.')
    package = importlib.util.module_from_spec(spec)
    sys.modules[name] = package
    spec.loader.exec_module(package)
    return (importlib.import_module(name + '.core'),
            importlib.import_module(name + '.model_preview'))


def run(request, root):
    core, preview = _own_modules()
    action = request.get('action')
    if action == 'prepare':
        inspection = core.inspect_source(request['source'])
        if inspection['_fingerprint'] != request['fingerprint']:
            raise ValueError('The downloaded source changed; inspect it again before previewing.')
        scene = preview._prepare_native_scene(
            inspection, request.get('options', {}), request['footprint_name'], root=root)
        board_path = Path(scene.board_path).resolve()
        if board_path.parent != root:
            raise ValueError('The preview board was created outside its temporary folder.')
        return dict(board_path=str(board_path), config=scene.config,
                    model_count=scene.model_count, warnings=scene.warnings)
    if action == 'snapshot':
        board_path = root / 'Preview.kicad_pcb'
        if not board_path.is_file() or board_path.resolve().parent != root:
            raise ValueError('The temporary preview board does not exist.')
        settings = [core._transform(setting, {}) for setting in request['settings']]
        scene = preview.PreviewScene(root, board_path, b'', {}, 0, [])
        preview._write_native_snapshot(scene, settings)
        return {'ok': True}
    raise ValueError('Unsupported native preview action.')


def main():
    root = None
    try:
        if len(sys.argv) != 2:
            raise ValueError('Pass one native preview request file.')
        request, root = _owned_request(sys.argv[1])
        result = run(request, root)
        (root / 'native-result.json').write_text(
            json.dumps(result, ensure_ascii=True, allow_nan=False), encoding='utf-8')
        return 0
    except Exception as error:
        if root is not None:
            # Native preparation may have cleaned its temporary files on error.
            # The root was validated before processing, so reporting stays local.
            root.mkdir(exist_ok=True)
            (root / 'native-result.json').write_text(
                json.dumps({'error': str(error)}, ensure_ascii=True), encoding='utf-8')
            (root / 'native-error.log').write_text(traceback.format_exc(), encoding='utf-8')
        else:
            sys.stderr.write(str(error) + '\n')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
