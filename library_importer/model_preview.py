"""Offline native geometry with live, per-model transforms in an embedded view."""
from __future__ import annotations

import base64
from collections import OrderedDict
import copy
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import uuid

import wx
import wx.html2

from .ui_controls import LightButton, MUTED, SOFT, TEXT


PREVIEW_BOARD_THICKNESS_MM = 1.6
PREVIEW_BOARD_MARGIN_MM = 2.0


def kicad_cli():
    candidates = [Path(sys.executable).parent / 'kicad-cli.exe']
    installed = shutil.which('kicad-cli')
    if installed:
        candidates.append(Path(installed))
    candidates.append(Path(os.environ.get('ProgramFiles', 'C:/Program Files')) /
                      'KiCad' / '10.0' / 'bin' / 'kicad-cli.exe')
    for path in candidates:
        if path.is_file():
            return path
    raise RuntimeError('KiCad 10 kicad-cli is required for the 3D preview.')


def model_settings(inspection, options, footprint_name):
    """Effective model slots, using the importer's own transform validation."""
    from .core import _transform
    row = next(fp for fp in inspection['footprints'] if fp['name'] == footprint_name)
    models = copy.deepcopy(row['models'])
    override = options.get('model_overrides', {}).get(footprint_name, {})
    edits = override.get('edits', []) if 'edits' in override else [override] if override else []
    if not models:
        if len(edits) == 1 and edits[0].get('path'):
            models = [dict(path=edits[0]['path'])]
        elif len(inspection['models']) == 1:
            models = [dict(path=inspection['models'][0]['path'])]
    applied = set()
    for edit in edits:
        index = int(edit.get('model_index', 0))
        if index in applied or not 0 <= index < len(models):
            raise ValueError('Invalid or repeated 3D model slot.')
        applied.add(index)
        models[index] = dict(models[index], **edit)
    return [_transform(model, {}) for model in models]


def identity():
    return [1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.]


def multiply(a, b):
    return [sum(a[k * 4 + row] * b[col * 4 + k] for k in range(4))
            for col in range(4) for row in range(4)]


def translation(x, y, z):
    result = identity()
    result[12:15] = [x, y, z]
    return result


def rotation(axis, degrees):
    angle = math.radians(degrees)
    c, s = math.cos(angle), math.sin(angle)
    if axis == 'x':
        return [1, 0, 0, 0, 0, c, s, 0, 0, -s, c, 0, 0, 0, 0, 1]
    if axis == 'y':
        return [c, 0, -s, 0, 0, 1, 0, 0, s, 0, c, 0, 0, 0, 0, 1]
    return [c, s, 0, 0, -s, c, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]


def model_matrix(model, origin, placement=None):
    """World delta calibrated against native KiCad 10 GLB exports.

    Model XYZ maps to glTF X,-Z,Y, with millimetres converted to metres.
    Native model rotation order is Rz(-Z) Ry(-Y) Rx(-X), after scaling.
    Neutral geometry already includes the native coordinate conversion.
    """
    from .core import _transform
    model = _transform(model, {})
    x, y, z = model['offset']
    rx, ry, rz = model['rotation']
    sx, sy, sz = model['scale']
    scale = identity()
    scale[0], scale[5], scale[10] = sx, sz, sy
    result = translation(x / 1000, z / 1000, -y / 1000)
    for transform in (rotation('y', -rz), rotation('z', ry), rotation('x', -rx),
                      scale):
        result = multiply(result, transform)
    placement = placement if placement is not None else translation(*origin)
    # Native neutral placement contains only rigid rotation and translation,
    # including the orientation and side of the source footprint.
    inverse = identity()
    for col in range(3):
        for row in range(3):
            inverse[col*4+row] = placement[row*4+col]
    for row in range(3):
        inverse[12+row] = -sum(inverse[col*4+row]*placement[12+col] for col in range(3))
    return multiply(multiply(placement, result), inverse)


def glb_document(data):
    if len(data) < 20 or struct.unpack_from('<II', data) != (0x46546c67, 2):
        raise ValueError('Unsupported native GLB output.')
    size, kind = struct.unpack_from('<II', data, 12)
    if kind != 0x4e4f534a or size > len(data) - 20:
        raise ValueError('Invalid native GLB scene.')
    return json.loads(data[20:20 + size])


def _node_matrix(node):
    if 'matrix' in node:
        return list(node['matrix'])
    x, y, z, w = node.get('rotation', [0, 0, 0, 1])
    sx, sy, sz = node.get('scale', [1, 1, 1])
    t = node.get('translation', [0, 0, 0])
    return [(1-2*y*y-2*z*z)*sx, (2*x*y+2*z*w)*sx, (2*x*z-2*y*w)*sx, 0,
            (2*x*y-2*z*w)*sy, (1-2*x*x-2*z*z)*sy, (2*y*z+2*x*w)*sy, 0,
            (2*x*z+2*y*w)*sz, (2*y*z-2*x*w)*sz, (1-2*x*x-2*y*y)*sz, 0,
            *t, 1]


def scene_models(document, expected_indices):
    """Identify neutral model instances by our unique footprint references."""
    found = {}
    def visit(index, parent):
        node = document['nodes'][index]
        world = multiply(parent, _node_matrix(node))
        name = node.get('name', '')
        for model_index in expected_indices:
            if name == f'LI_MODEL_{model_index}':
                if model_index in found:
                    raise RuntimeError('Ambiguous model instance in native 3D output.')
                found[model_index] = dict(index=model_index, node_name=name,
                                         origin=world[12:15], placement_matrix=world)
        for child_index in node.get('children', []):
            visit(child_index, world)
    scene = document['scenes'][document.get('scene', 0)]
    for index in scene['nodes']:
        visit(index, identity())
    return [found[index] for index in expected_indices if index in found]


@dataclass
class PreviewScene:
    root: Path
    board_path: Path
    data: bytes
    config: dict
    model_count: int
    warnings: list
    native_opened: bool = False

    def cleanup(self):
        if self.native_opened:
            return  # Keep models available to the explicitly opened native PCB.
        # Cleanup is limited to our own mkdtemp directories, never user paths.
        path = self.root.resolve()
        temp = Path(tempfile.gettempdir()).resolve()
        if path.parent == temp and path.name.startswith('kicad-library-preview-'):
            shutil.rmtree(path, ignore_errors=True)


def _run_native_job(root, request):
    """Run native KiCad APIs outside the PCB Editor's embedded SWIG runtime."""
    executable = kicad_cli().with_name('python.exe' if os.name == 'nt' else 'python3')
    if not executable.is_file():
        raise RuntimeError('KiCad Python is required for the 3D preview: '+str(executable))
    request_path = root/'native-request.json'
    result_path = root/'native-result.json'
    result_path.unlink(missing_ok=True)
    request_path.write_text(json.dumps(dict(request, root=str(root)), allow_nan=False), 'utf-8')
    environment = os.environ.copy()
    environment['LIBRARY_IMPORTER_HEADLESS'] = '1'
    environment['PYTHONIOENCODING'] = 'utf-8'
    result = subprocess.run(
        [str(executable), '-I', str(Path(__file__).with_name('native_preview_worker.py')), str(request_path)],
        cwd=str(root), env=environment, capture_output=True, text=True, errors='replace',
        timeout=120, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    response = json.loads(result_path.read_text('utf-8')) if result_path.is_file() else {}
    if result.returncode or response.get('error'):
        raise RuntimeError(response.get('error') or
                           'KiCad preview process failed: '+(result.stderr or result.stdout)[-1200:])
    if not response:
        raise RuntimeError('KiCad preview process did not return a result.')
    return response


def prepare_scene(inspection, options, footprint_name):
    """Isolate board creation; embedded KiCad does not support CreateEmptyBoard."""
    root = Path(tempfile.mkdtemp(prefix='kicad-library-preview-'))
    try:
        response = _run_native_job(root, dict(action='prepare', source=inspection['source'],
                                  fingerprint=inspection['_fingerprint'], footprint_name=footprint_name,
                                  options={'model_overrides': copy.deepcopy(options.get('model_overrides', {}))}))
        path = root/'Preview.glb'
        if not path.is_file() or path.stat().st_size > 64*1024*1024:
            raise RuntimeError('KiCad did not return a valid preview file smaller than 64 MB.')
        return PreviewScene(root, root/'Preview.kicad_pcb', path.read_bytes(), response['config'],
                            response['model_count'], response['warnings'])
    except Exception:
        PreviewScene(root, root/'Preview.kicad_pcb', b'', {}, 0, []).cleanup()
        raise


def _prepare_native_scene(inspection, options, footprint_name, root=None):
    """Worker-only export; footprint pads/graphics stay stationary."""
    import pcbnew
    from .core import build_plan, apply_plan
    root = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix='kicad-library-preview-'))
    try:
        opts = copy.deepcopy(options)
        opts.update(symbol_library_path=str(root/'Preview.kicad_sym'),
                    footprint_library_path=str(root/'Preview.pretty'),
                    symbol_nickname='Preview', footprint_nickname='Preview',
                    model_directory=str(root/'Preview.3dshapes'),
                    source_archive_directory=str(root/'Sources'),
                    source_action='copy', conflict='skip', extra_writes=[],
                    symbol_names=[], footprint_names=[footprint_name])
        plan = build_plan(inspection, opts)
        apply_plan(plan)
        fp = pcbnew.FootprintLoad(str(root/'Preview.pretty'), footprint_name)
        if fp is None:
            raise RuntimeError('KiCad could not load the preview footprint.')
        models = list(fp.Models())
        # BOARD() in KiCad 10 wraps CreateEmptyBoard() in another BOARD proxy.
        # Embedded KiCad's SWIG overloads reject that nested proxy as BOARD*.
        board = pcbnew.CreateEmptyBoard()
        board.GetDesignSettings().SetBoardThickness(pcbnew.FromMM(PREVIEW_BOARD_THICKNESS_MM))
        position = pcbnew.VECTOR2I(pcbnew.FromMM(20), pcbnew.FromMM(20))
        fp.SetReference('LI_FOOTPRINT')
        fp.Reference().SetVisible(False)
        fp.Value().SetVisible(False)
        for field in fp.GetFields():
            field.SetVisible(False)
        for graphic in list(fp.GraphicalItems()):
            if isinstance(graphic, (pcbnew.PCB_TEXT, pcbnew.PCB_TEXTBOX)):
                fp.Remove(graphic)
        fp.SetPosition(position)
        board.Add(fp)
        linked = []
        warnings = [warning for warning in plan['warnings'] if '3D' in warning]
        for index, model in enumerate(models):
            # Only render files copied from the inspected download. An unresolved
            # machine-specific reference must not be handed to the native loader.
            model_path = Path(model.m_Filename)
            if not model_path.is_file() or not model_path.resolve().is_relative_to(root.resolve()):
                warnings.append('3D model not included in download: '+str(model_path))
                continue
            neutral = pcbnew.FP_3DMODEL()
            neutral.m_Filename = model.m_Filename
            neutral.m_Show = True
            neutral.m_Offset = pcbnew.VECTOR3D(0, 0, 0)
            neutral.m_Rotation = pcbnew.VECTOR3D(0, 0, 0)
            neutral.m_Scale = pcbnew.VECTOR3D(1, 1, 1)
            instance = pcbnew.FOOTPRINT(board)
            instance.SetReference(f'LI_MODEL_{index}')
            instance.Reference().SetVisible(False)
            instance.Value().SetVisible(False)
            instance.SetLayer(fp.GetLayer())
            instance.SetOrientation(fp.GetOrientation())
            instance.SetPosition(position)
            instance.Add3DModel(neutral)
            board.Add(instance)
            linked.append(index)
        fp.Models().clear()
        bounds = fp.GetBoundingBox(False, False)
        left = pcbnew.ToMM(bounds.GetX())-PREVIEW_BOARD_MARGIN_MM
        top = pcbnew.ToMM(bounds.GetY())-PREVIEW_BOARD_MARGIN_MM
        right = pcbnew.ToMM(bounds.GetRight())+PREVIEW_BOARD_MARGIN_MM
        bottom = pcbnew.ToMM(bounds.GetBottom())+PREVIEW_BOARD_MARGIN_MM
        for a, b in [((left, top), (right, top)), ((right, top), (right, bottom)),
                     ((right, bottom), (left, bottom)), ((left, bottom), (left, top))]:
            line = pcbnew.PCB_SHAPE()
            line.SetShape(pcbnew.SHAPE_T_SEGMENT)
            line.SetLayer(pcbnew.Edge_Cuts)
            line.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(a[0]), pcbnew.FromMM(a[1])))
            line.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(b[0]), pcbnew.FromMM(b[1])))
            line.SetWidth(pcbnew.FromMM(.05))
            board.Add(line)
        path = root/'Preview.kicad_pcb'
        pcbnew.SaveBoard(str(path), board)
        glb = root/'Preview.glb'
        args = [str(kicad_cli()), 'pcb', 'export', 'glb', '--force',
                '--include-pads', '--include-silkscreen', '--include-soldermask',
                '-o', str(glb), str(path)]
        result = subprocess.run(args, capture_output=True, text=True, errors='replace',
                                timeout=90, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode or not glb.is_file():
            raise RuntimeError('KiCad 3D export failed: '+(result.stderr or result.stdout)[-1500:])
        if glb.stat().st_size > 64*1024*1024:
            raise RuntimeError('3D preview is larger than 64 MB.')
        # Some native CAD exports omit one of two equal drill cutouts. Build
        # only the coupon substrate from the actual pad-hole polygons instead;
        # component, copper and soldermask meshes retain their native geometry.
        from .preview_geometry import repair_board_body
        data = repair_board_body(glb.read_bytes(), board, [left, top, right, bottom])
        if len(data) > 64*1024*1024:
            raise RuntimeError('3D preview is larger than 64 MB.')
        glb.write_bytes(data)
        groups = scene_models(glb_document(data), linked)
        if len(groups) != len(linked):
            missing = sorted(set(linked)-{item['index'] for item in groups})
            raise RuntimeError('KiCad could not export 3D model slots: '+str(missing))
        config = {'models': groups, 'board': {
            'thickness_mm': PREVIEW_BOARD_THICKNESS_MM, 'margin_mm': PREVIEW_BOARD_MARGIN_MM,
            'bounds_mm': [left, top, right, bottom]}}
        return PreviewScene(root, path, data, config, len(models), warnings)
    except Exception:
        PreviewScene(root, root/'Preview.kicad_pcb', b'', {}, 0, []).cleanup()
        raise


def prepare_preview(inspection, options, footprint_name):
    """Legacy export entry point; the normal workflow uses prepare_scene."""
    scene = prepare_scene(inspection, options, footprint_name)
    return scene.root, scene.board_path, scene.data


def viewer_html(data, config=None, language='tr'):
    html = Path(__file__).with_name('viewer.html').read_text(encoding='utf-8')
    html = html.replace('__GLB_BASE64__', base64.b64encode(data).decode('ascii'))
    config = json.dumps(config or {}, ensure_ascii=True, allow_nan=False).replace('<', '\\u003c')
    html = html.replace('__SCENE_CONFIG__', config)
    token = json.loads(config).get('page_token')
    html = html.replace('</body>', '<script>window.libraryPreviewScene='+
                        json.dumps(token)+'</script></body>')
    if language == 'tr':
        html = html.replace('Drag: orbit · Wheel: zoom · Double click: fit · 1: top · 2: front · 3: isometric',
                            'Sürükle: döndür · Tekerlek: yakınlaştır · Çift tıkla: sığdır · 1: üst · 2: ön · 3: izometrik')
    return html


class LivePreviewPanel(wx.Panel):
    """Non-modal preparation, small geometry cache, inexpensive live updates."""
    def __init__(self, parent, language='tr'):
        super().__init__(parent)
        self.language = language
        self._disposed = False
        self._request = None
        self._running = False
        self._timer = None
        self._update_timer = None
        self._cache = OrderedDict()
        self._scene = None
        self._key = None
        self._loaded_key = None
        self._ready = False
        self._fit_pending = True
        self._web_error = None
        self._page_token = None
        self._load_probe_queued = False
        self._load_probe_running = False
        self._load_probe_again = False
        self._status_pair = ('Bir footprint seç.', 'Select a footprint.')
        self._empty_page = False
        self.SetBackgroundColour(SOFT)
        box = wx.BoxSizer(wx.VERTICAL)
        bar = wx.BoxSizer(wx.HORIZONTAL)
        self.note = wx.StaticText(self, style=wx.ST_ELLIPSIZE_END, size=(1, -1))
        self.note.SetMinSize((1, -1))
        self.note.SetForegroundColour(MUTED)
        bar.Add(self.note, 1, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 6)
        self.fit_button = LightButton(self)
        self.fit_button.Bind(wx.EVT_BUTTON, self._fit)
        bar.Add(self.fit_button, 0, wx.ALL, 4)
        self.native_button = LightButton(self, label='KiCad')
        self.native_button.Bind(wx.EVT_BUTTON, self._open_native)
        self.native_button.Enable(False)
        bar.Add(self.native_button, 0, wx.ALL, 4)
        box.Add(bar, 0, wx.EXPAND)
        try:
            if not wx.html2.WebView.IsBackendAvailable(wx.html2.WebViewBackendEdge):
                raise RuntimeError('Edge WebView2 is unavailable.')
            self.web = wx.html2.WebView.New(self, backend=wx.html2.WebViewBackendEdge)
            self.web.Bind(wx.html2.EVT_WEBVIEW_LOADED, self._loaded)
            self.web.Bind(wx.html2.EVT_WEBVIEW_ERROR, self._browser_error)
            box.Add(self.web, 1, wx.EXPAND)
        except Exception as error:
            self.web = None
            self._web_error = str(error)
            self.fallback = wx.StaticText(self, label=str(error))
            self.fallback.SetForegroundColour(TEXT)
            box.Add(self.fallback, 1, wx.EXPAND | wx.ALL, 10)
        self.SetSizer(box)
        self.Bind(wx.EVT_WINDOW_DESTROY, self._destroyed)
        self.set_language(language)
        self.clear()

    def tr(self, turkish, english):
        return english if self.language == 'en' else turkish

    def set_language(self, language):
        self.language = language
        self.fit_button.SetLabel(self.tr('Sığdır', 'Fit'))
        self._status(*self._status_pair)
        if getattr(self, '_ready', False) and self.web:
            self._translate_page()
        elif self.web and self._empty_page:
            self._show_placeholder()

    def _translate_page(self):
        hint = self.tr('Sürükle: döndür · Tekerlek: yakınlaştır · Çift tıkla: sığdır · 1: üst · 2: ön · 3: izometrik',
                       'Drag: orbit · Wheel: zoom · Double click: fit · 1: top · 2: front · 3: isometric')
        self.web.RunScript('document.getElementById("hint").textContent='+json.dumps(hint))

    def _show_placeholder(self):
        self.web.SetPage('<html><body style="background:#142535;color:#b8c9d8;'
                         'font:14px Segoe UI;padding:24px">'+
                         self.tr('3B model seçildiğinde burada görünür.',
                                 'The selected 3D model will appear here.')+'</body></html>', 'about:blank')

    def _status(self, turkish, english):
        self._status_pair = (turkish, english)
        if not self._disposed:
            self.note.SetLabel(self.tr(turkish, english).splitlines()[0])
            self.note.SetToolTip(self.tr(turkish, english))
            self.Layout()

    def clear(self):
        if self._disposed:
            return
        self._stop_timers()
        self._request = None
        self._key = self._loaded_key = None
        self._scene = None
        self._ready = False
        self._page_token = None
        self._fit_pending = True
        self._empty_page = True
        self.native_button.Enable(False)
        if self.web:
            self._show_placeholder()
        self._status('Bir footprint seç.', 'Select a footprint.')

    def set_selection(self, inspection, options, footprint_name, selected_model=0):
        if self._disposed:
            return
        settings = model_settings(inspection, options, footprint_name)
        key = (inspection['source'], inspection['_fingerprint'], footprint_name,
               tuple(item['path'] for item in settings))
        self._request = (key, inspection, copy.deepcopy(options), footprint_name,
                         settings, selected_model)
        if key == self._key and self._scene:
            self._queue_transforms()
            return
        # Numeric changes during the first export also keep the same geometry job.
        if key == self._key:
            if not self._running and (not self._timer or not self._timer.IsRunning()):
                self._timer = wx.CallLater(140, self._start_latest)
            return
        self._key = key
        self._scene = None
        self._ready = False
        self._loaded_key = None
        self._page_token = None
        self._fit_pending = True
        self._empty_page = False
        self.native_button.Enable(False)
        if self.web:
            self.web.SetPage('<html><body style="background:#142535"></body></html>', 'about:blank')
        self._status('3B geometri hazırlanıyor…', 'Preparing 3D geometry…')
        if self._timer:
            self._timer.Stop()
        self._timer = wx.CallLater(140, self._start_latest)

    def _start_latest(self):
        if self._disposed or not self._request or self._running:
            return
        key, inspection, options, name, _, _ = self._request
        if key in self._cache:
            self._cache.move_to_end(key)
            self._show_scene(key, self._cache[key])
            return
        self._running = True
        def worker():
            result, error = None, None
            try:
                result = prepare_scene(inspection, options, name)
            except Exception as exc:
                error = str(exc)
            if self._disposed:
                if result:
                    result.cleanup()
                return
            wx.CallAfter(self._finished, key, result, error)
        threading.Thread(target=worker, daemon=True).start()

    def _finished(self, key, scene, error):
        self._running = False
        if self._disposed:
            if scene:
                scene.cleanup()
            return
        if not self._request or key != self._request[0]:
            if scene:
                scene.cleanup()
            self._start_latest()
            return
        if error:
            self._status('3B önizleme: '+error, '3D preview: '+error)
            return
        self._cache[key] = scene
        while len(self._cache) > 2:
            _, old = self._cache.popitem(last=False)
            old.cleanup()
        self._show_scene(key, scene)

    def _show_scene(self, key, scene):
        self._scene = scene
        self._loaded_key = key
        self._ready = False
        self._fit_pending = True
        self.native_button.Enable(True)
        if self.web:
            self._page_token = uuid.uuid4().hex
            config = dict(scene.config, page_token=self._page_token)
            self.web.SetPage(viewer_html(scene.data, config, self.language), 'about:blank')
        else:
            self._status('3B görünüm kullanılamıyor; KiCad düğmesini kullan.',
                         'Embedded 3D unavailable; use the KiCad button.')

    def _loaded(self, event):
        # Edge's synchronous script evaluation pumps native events. A second
        # LOADED event can arrive inside RunScript during fast scene changes;
        # calling RunScript recursively deadlocks WebView2. Probe after this
        # event returns, and serialize any further load notifications.
        if self._disposed:
            return
        if self._load_probe_running:
            self._load_probe_again = True
        elif not self._load_probe_queued:
            self._load_probe_queued = True
            wx.CallAfter(self._probe_loaded)

    def _probe_loaded(self):
        self._load_probe_queued = False
        if self._disposed:
            return
        if self._load_probe_running:
            self._load_probe_again = True
            return
        self._load_probe_running = True
        try:
            self._check_loaded_page()
        finally:
            self._load_probe_running = False
            if self._load_probe_again:
                self._load_probe_again = False
                self._loaded(None)

    def _check_loaded_page(self):
        if self._disposed or not self.web or not self._scene or self._loaded_key != self._key:
            return
        token = self._page_token
        ok, value = self.web.RunScript(
            'JSON.stringify({ready:!!window.libraryPreviewReady,error:window.libraryPreviewError,'
            'token:window.libraryPreviewScene})')
        if not ok or self._disposed or token != self._page_token:
            return
        try:
            state = json.loads(value)
        except (ValueError, TypeError):
            return
        if state.get('token') != self._page_token:
            return
        if state.get('error'):
            self._status('3B önizleme: '+state['error'], '3D preview: '+state['error'])
        elif state.get('ready'):
            self._ready = True
            self._translate_page()
            self._apply_transforms()

    def _browser_error(self, event):
        self._ready = False
        self._status('3B görünüm açılamadı; KiCad düğmesini kullan.',
                     '3D view could not open; use the KiCad button.')

    def _queue_transforms(self):
        if self._update_timer:
            self._update_timer.Stop()
        self._update_timer = wx.CallLater(25, self._apply_transforms)

    def _payload(self, fit=False):
        settings, selected = self._request[4:6]
        available = {item['index'] for item in self._scene.config['models']}
        if selected not in available:
            selected = None
        return dict(matrices={str(item['index']): model_matrix(settings[item['index']], item['origin'],
                                                               item.get('placement_matrix'))
                              for item in self._scene.config['models']}, selected=selected, fit=fit)

    def _apply_transforms(self):
        if self._disposed or not self._ready or not self._request or not self._scene:
            return
        ok, _ = self.web.RunScript('JSON.stringify(window.libraryPreview.setTransforms('+
                                  json.dumps(self._payload(self._fit_pending), allow_nan=False)+'))')
        if ok:
            self._fit_pending = False
            if self._scene.warnings:
                self._status('Canlı 3B · '+self._scene.warnings[0], 'Live 3D · '+self._scene.warnings[0])
            elif not self._scene.config['models']:
                self._status('3B model yok · PCB ve footprint gösteriliyor.',
                             'No 3D model · showing the PCB and footprint.')
            else:
                self._status('Canlı 3B · değişiklikler anında uygulanır.',
                             'Live 3D · changes update automatically.')

    def _fit(self, event=None):
        if not self._scene:
            self._start_latest()
            return
        self._fit_pending = True
        self._apply_transforms()

    def _open_native(self, event=None):
        if not self._scene or not self._request:
            return
        try:
            write_native_snapshot(self._scene, self._request[4])
            exe = kicad_cli().with_name('pcbnew.exe' if os.name == 'nt' else 'pcbnew')
            subprocess.Popen([str(exe), str(self._scene.board_path)])
            self._scene.native_opened = True
        except Exception as error:
            self._status(str(error), str(error))

    def _stop_timers(self):
        for timer in (self._timer, self._update_timer):
            if timer:
                timer.Stop()
        self._timer = self._update_timer = None

    def dispose(self):
        if self._disposed:
            return
        self._disposed = True
        self._stop_timers()
        self._request = None
        for scene in self._cache.values():
            scene.cleanup()
        self._cache.clear()

    def _destroyed(self, event):
        if event.GetEventObject() is self:
            self.dispose()
        event.Skip()


def write_native_snapshot(scene, settings):
    _run_native_job(scene.root, dict(action='snapshot', settings=settings))


def _write_native_snapshot(scene, settings):
    """Update only the temporary fallback PCB; no GLB export on live edits."""
    import pcbnew
    board = pcbnew.LoadBoard(str(scene.board_path))
    for fp in board.GetFootprints():
        if not fp.GetReference().startswith('LI_MODEL_'):
            continue
        index = int(fp.GetReference().removeprefix('LI_MODEL_'))
        for model in fp.Models():
            model.m_Offset = pcbnew.VECTOR3D(*settings[index]['offset'])
            model.m_Rotation = pcbnew.VECTOR3D(*settings[index]['rotation'])
            model.m_Scale = pcbnew.VECTOR3D(*settings[index]['scale'])
    pcbnew.SaveBoard(str(scene.board_path), board)


class PreviewFrame(wx.Frame):
    """Compatibility standalone viewer; normal usage embeds LivePreviewPanel."""
    def __init__(self, parent, title, board_path, glb_data, config=None):
        super().__init__(parent, title='Library Importer · '+title, size=(960, 720))
        self.SetIcon(wx.Icon(str(Path(__file__).with_name('toolbar-48.png')), wx.BITMAP_TYPE_PNG))
        self.board_path = board_path
        panel = wx.Panel(self)
        box = wx.BoxSizer(wx.VERTICAL)
        self.web = wx.html2.WebView.New(panel, backend=wx.html2.WebViewBackendEdge)
        box.Add(self.web, 1, wx.EXPAND)
        panel.SetSizer(box)
        self._html = viewer_html(glb_data, config, getattr(parent, 'language', 'tr'))
        self.web.SetPage(self._html, 'about:blank')
        self.CentreOnParent()


def show_preview(frame, inspection, options, footprint_name):
    """Old callback now navigates to the integrated live view."""
    if hasattr(frame, 'live_preview'):
        frame.preview_tabs.SetSelection(2)
        frame.live_preview.set_selection(inspection, options, footprint_name,
                                         getattr(frame, '_current_model_index', 0))
