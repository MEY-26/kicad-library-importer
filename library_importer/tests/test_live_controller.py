"""Exercise asynchronous live-preview selection through the real embedded view."""
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import wx
import wx.html2

from library_importer.model_preview import LivePreviewPanel
from library_importer.tests.test_live_viewer import grouped_glb


def inspection(source='synthetic.zip', fingerprint='revision-one'):
    models = [dict(path='case.step', offset=[0,0,0], rotation=[0,0,0], scale=[1,1,1]),
              dict(path='extra.step', offset=[0,0,0], rotation=[0,0,0], scale=[1,1,1])]
    return dict(source=source, _fingerprint=fingerprint,
                footprints=[dict(name='TestPart', models=models)],
                models=[dict(path=model['path']) for model in models])


def scene(label):
    return SimpleNamespace(
        data=grouped_glb(), board_path=Path(label)/'Preview.kicad_pcb', model_count=2,
        config={'models': [dict(index=0, node_name='MODEL_0', origin=[10,0,0]),
                           dict(index=1, node_name='MODEL_1', origin=[20,0,0])]},
        warnings=[], cleanup=Mock(name='cleanup_'+label), native_opened=False)


class LiveControllerTests(unittest.TestCase):
    def setUp(self):
        if not wx.html2.WebView.IsBackendAvailable(wx.html2.WebViewBackendEdge):
            self.skipTest('Edge WebView2 is unavailable.')
        self.app = wx.GetApp() or wx.App(False)
        self.frame = wx.Frame(None, size=(700,500))
        self.panel = LivePreviewPanel(self.frame, language='en')
        box = wx.BoxSizer(wx.VERTICAL)
        box.Add(self.panel, 1, wx.EXPAND)
        self.frame.SetSizer(box)
        self.frame.Show()
        self.gates = []
        loaded = []
        def initial_page(event):
            loaded.append(True)
            event.Skip()
        self.panel.web.Bind(wx.html2.EVT_WEBVIEW_LOADED, initial_page)
        self.pump_until(lambda: bool(loaded))
        self.panel.web.Unbind(wx.html2.EVT_WEBVIEW_LOADED, handler=initial_page)

    def tearDown(self):
        self.panel.dispose()
        for gate in self.gates:
            gate.set()
        self.frame.Destroy()
        wx.Yield()

    def pump_until(self, predicate, timeout=6000):
        """Wait with a real native loop, including timer and WebView callbacks."""
        loop = wx.GUIEventLoop()
        deadline = time.monotonic()+timeout/1000
        result = []
        pending = []
        def check():
            if predicate():
                result.append(True)
                wx.CallAfter(loop.Exit)
            elif time.monotonic() >= deadline:
                wx.CallAfter(loop.Exit)
            else:
                pending.append(wx.CallLater(15, check))
        wx.CallAfter(check)
        with wx.EventLoopActivator(loop):
            loop.Run()
        for timer in pending:
            timer.Stop()
        self.assertTrue(result, 'The asynchronous preview condition must finish before timeout.')

    def on_gui_loop(self, callback):
        loop = wx.GUIEventLoop()
        result = []
        errors = []
        def invoke():
            try:
                result.append(callback())
            except Exception as error:
                errors.append(error)
            wx.CallAfter(loop.Exit)
        wx.CallAfter(invoke)
        with wx.EventLoopActivator(loop):
            loop.Run()
        if errors:
            raise errors[0]
        return result[0]

    def state(self):
        def read():
            success, value = self.panel.web.RunScript('JSON.stringify(window.libraryPreview.inspect())')
            self.assertTrue(success, value)
            return json.loads(value)
        return self.on_gui_loop(read)

    def gate(self):
        gate = threading.Event()
        self.gates.append(gate)
        return gate

    def test_loaded_notifications_are_not_evaluated_reentrantly(self):
        prepared = scene('overlapping-load-events')
        native_run_script = self.panel.web.RunScript
        active, maximum_active, readiness_reads = 0, 0, 0
        delivered_during_evaluation = False

        def evaluate(script):
            nonlocal active, maximum_active, readiness_reads, delivered_during_evaluation
            active += 1
            maximum_active = max(maximum_active, active)
            try:
                # Do not enter WebView2 recursively even if the regression is
                # present: record the violation and let the assertion fail.
                if active > 1:
                    return False, 'Nested WebView evaluation was blocked by the test.'
                if 'window.libraryPreviewReady' in script:
                    readiness_reads += 1
                    if not delivered_during_evaluation:
                        delivered_during_evaluation = True
                        # RunScript pumps native messages. Dispatch a second real
                        # wx load notification while the first evaluation is in
                        # flight, reproducing fast WebView navigation ordering.
                        loaded = wx.html2.WebViewEvent(
                            wx.html2.EVT_WEBVIEW_LOADED.typeId,
                            self.panel.web.GetId(), 'about:blank', '')
                        loaded.SetEventObject(self.panel.web)
                        self.panel.web.GetEventHandler().ProcessEvent(loaded)
                return native_run_script(script)
            finally:
                active -= 1

        with patch('library_importer.model_preview.prepare_scene', return_value=prepared), \
                patch.object(self.panel.web, 'RunScript', side_effect=evaluate):
            self.panel.set_selection(inspection(), {}, 'TestPart')
            self.pump_until(lambda: self.panel._ready and not self.panel._fit_pending
                            and readiness_reads >= 2)
        self.assertTrue(delivered_during_evaluation)
        self.assertEqual(maximum_active, 1, 'A load notification must not recursively evaluate JavaScript.')
        self.assertIs(self.panel._scene, prepared)
        self.assertTrue(self.panel._ready, 'The deferred follow-up notification must finish rendering.')

    def test_numeric_edits_update_existing_scene_without_export_or_camera_reset(self):
        initial = inspection()
        prepared = scene('first')
        with patch('library_importer.model_preview.prepare_scene', return_value=prepared) as prepare:
            self.panel.set_selection(initial, {}, 'TestPart')
            self.pump_until(lambda: self.panel._ready and not self.panel._fit_pending)
            before = self.state()
            changed = {'model_overrides': {'TestPart': {'edits': [dict(
                model_index=0, offset=[5,0,0], rotation=[0,0,0], scale=[1,1,1])]}}}
            self.panel.set_selection(initial, changed, 'TestPart')
            self.pump_until(lambda: self.panel._update_timer is not None and
                            not self.panel._update_timer.IsRunning())
            after = self.state()
            self.assertEqual(prepare.call_count, 1)
            self.assertIs(self.panel._scene, prepared)
            self.assertEqual(after['camera'], before['camera'])
            self.assertEqual(after['staticBounds'], before['staticBounds'])
            self.assertEqual(after['models']['1'], before['models']['1'])
            self.assertAlmostEqual(after['models']['0']['matrix'][12], .005)
            self.assertAlmostEqual(after['models']['0']['bounds']['min'][0], 10.005)

    def test_latest_numeric_values_during_first_export_are_applied(self):
        gate, started = self.gate(), threading.Event()
        prepared = scene('blocked')
        def prepare(*args):
            started.set()
            if not gate.wait(8):
                raise RuntimeError('Test worker was not released.')
            return prepared
        initial = inspection()
        with patch('library_importer.model_preview.prepare_scene', side_effect=prepare) as export:
            self.panel.set_selection(initial, {}, 'TestPart')
            self.pump_until(started.is_set)
            options = {'model_overrides': {'TestPart': {'offset': [12,0,0]}}}
            self.panel.set_selection(initial, options, 'TestPart')
            gate.set()
            self.pump_until(lambda: self.panel._ready and not self.panel._fit_pending)
            result = self.state()
            self.assertEqual(export.call_count, 1)
            self.assertAlmostEqual(result['models']['0']['matrix'][12], .012)

    def test_source_path_change_discards_stale_job_and_cleans_up(self):
        gate, started = self.gate(), threading.Event()
        old, newest = scene('old'), scene('new')
        def prepare(request, options, footprint_name):
            if request['source']=='first.zip':
                started.set()
                if not gate.wait(8):
                    raise RuntimeError('Test worker was not released.')
                return old
            return newest
        first = inspection('first.zip')
        second = inspection('second.zip')
        options = {'model_overrides': {'TestPart': {'path': 'replacement.step'}}}
        with patch('library_importer.model_preview.prepare_scene', side_effect=prepare) as export:
            self.panel.set_selection(first, {}, 'TestPart')
            self.pump_until(started.is_set)
            self.panel.set_selection(second, options, 'TestPart', selected_model=1)
            gate.set()
            self.pump_until(lambda: self.panel._ready and self.panel._scene is newest)
            self.assertEqual(export.call_count, 2)
            old.cleanup.assert_called_once_with()
            newest.cleanup.assert_not_called()
            self.assertNotIn(old, list(self.panel._cache.values()))
            self.assertEqual(self.state()['selected'], '1')
            self.assertEqual(export.call_args.args[0]['source'], 'second.zip')
            self.assertEqual(export.call_args.args[1], options)

    def test_dispose_during_export_cleans_worker_result_without_gui_mutation(self):
        gate, started = self.gate(), threading.Event()
        prepared = scene('disposed')
        def prepare(*args):
            started.set()
            if not gate.wait(8):
                raise RuntimeError('Test worker was not released.')
            return prepared
        with patch('library_importer.model_preview.prepare_scene', side_effect=prepare):
            self.panel.set_selection(inspection(), {}, 'TestPart')
            self.pump_until(started.is_set)
            self.panel.dispose()
            with patch.object(self.panel, '_finished') as finished, \
                 patch.object(self.panel, '_show_scene') as show, \
                 patch.object(self.panel, '_status') as status:
                gate.set()
                self.pump_until(lambda: prepared.cleanup.called)
                finished.assert_not_called()
                show.assert_not_called()
                status.assert_not_called()
            prepared.cleanup.assert_called_once_with()
            self.assertFalse(self.panel._cache)

    def test_model_path_change_in_same_source_replaces_stale_export(self):
        gate, started = self.gate(), threading.Event()
        old, newest = scene('old-model'), scene('replacement-model')
        def prepare(request, options, footprint_name):
            if not options.get('model_overrides'):
                started.set()
                if not gate.wait(8):
                    raise RuntimeError('Test worker was not released.')
                return old
            return newest
        package = inspection()
        changed = {'model_overrides': {'TestPart': {'path': 'replacement.step'}}}
        with patch('library_importer.model_preview.prepare_scene', side_effect=prepare) as export:
            self.panel.set_selection(package, {}, 'TestPart')
            self.pump_until(started.is_set)
            self.panel.set_selection(package, changed, 'TestPart')
            gate.set()
            self.pump_until(lambda: self.panel._ready and self.panel._scene is newest)
            old.cleanup.assert_called_once_with()
            self.assertEqual(export.call_count, 2)
            self.assertEqual(export.call_args.args[0]['source'], package['source'])
            self.assertEqual(export.call_args.args[1], changed)

    def test_absent_selected_model_does_not_block_pads_only_or_partial_scene(self):
        for available in ([], [1]):
            with self.subTest(exported_model_slots=available):
                prepared = scene('missing-'+str(len(available)))
                prepared.config['models'] = [model for model in prepared.config['models']
                                            if model['index'] in available]
                prepared.warnings = ['3D model not included in download: case.step']
                package = inspection(fingerprint='missing-'+str(len(available)))
                with patch('library_importer.model_preview.prepare_scene', return_value=prepared):
                    self.panel.set_selection(package, {}, 'TestPart', selected_model=0)
                    self.pump_until(lambda: self.panel._ready and self.panel._scene is prepared
                                    and not self.panel._fit_pending)
                    rendered = self.state()
                    self.assertIsNone(rendered['selected'])
                    self.assertEqual(set(rendered['models']), {str(index) for index in available})


if __name__ == '__main__':
    unittest.main()
