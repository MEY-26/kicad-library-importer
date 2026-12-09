"""Selected-language previews, including live WebView updates without reloads."""
import copy
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import wx
import wx.html2

from library_importer.core import inspect_source
from library_importer.gui import MainFrame
from library_importer.model_preview import LivePreviewPanel
from library_importer.preview import PreviewPanel
from library_importer.sexpr import parse, dumps, q
from library_importer.tests.test_gui import SYMBOL, FOOTPRINT, RecordingLivePreview
from library_importer.tests.test_live_controller import inspection, scene


class PreviewLanguageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = wx.GetApp() or wx.App(False)

    def setUp(self):
        self.frame = wx.Frame(None)

    def tearDown(self):
        self.frame.Destroy()
        wx.Yield()

    def test_2d_messages_use_only_the_selected_language_for_every_empty_state(self):
        panel = PreviewPanel(self.frame, language='en')
        self.assertEqual(panel.message, 'Select a part to preview')
        panel.set_language('tr')
        self.assertEqual(panel.message, 'Önizlemek için bir parça seç')
        panel.set_document('(footprint "Empty" (layer "F.Cu"))')
        self.assertEqual(panel.message, 'Görüntülenecek 2B şekil bulunamadı')
        panel.set_language('en')
        self.assertEqual(panel.message, 'No 2D graphics to display')
        panel.clear()
        self.assertEqual(panel.message, 'No preview')
        panel.set_language('tr')
        self.assertEqual(panel.message, 'Önizleme yok')
        panel.set_document('(')
        self.assertTrue(panel.message.startswith('Önizleme açılamadı: '))
        panel.set_language('en')
        self.assertTrue(panel.message.startswith('Preview unavailable: '))
        self.assertNotIn('Önizleme', panel.message)

    def test_language_change_preserves_import_selection_model_slot_edits_and_plan(self):
        self.frame.Destroy()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root/'source'
            source.mkdir()
            (source/'TestSwitch.kicad_sym').write_text(SYMBOL, 'utf-8')
            fp = parse(FOOTPRINT)
            fp.append(['model', q('Extra.step'), ['offset', ['xyz', '1', '2', '3']],
                       ['rotate', ['xyz', '0', '0', '45']], ['scale', ['xyz', '1', '1', '1']]])
            (source/'TestSwitch.kicad_mod').write_text(dumps(fp), 'utf-8')
            for name in ('TestSwitch.step', 'Extra.step'):
                (source/name).write_text('ISO-10303-21;\nEND-ISO-10303-21;', 'utf-8')
            with patch.dict(os.environ, {'LIBRARY_IMPORTER_HEADLESS': '1',
                    'LIBRARY_IMPORTER_SETTINGS': str(root/'preferences.json')}), \
                    patch('library_importer.gui.LivePreviewPanel', RecordingLivePreview):
                self.frame = MainFrame(config_dir=str(root/'config'))
                self.frame.load_inspection(inspect_source(source))
                self.frame.base_dir.SetValue(str(root/'libraries'))
                self.frame.parts_list.Check(0, False)
                self.frame.preview_tabs.SetSelection(2)
                self.frame.model_slot_choice._choose(1)
                control = self.frame.transform_fields['offset'][0]
                control.SetValue(7)
                self.frame._model_values_changed(wx.CommandEvent(wx.EVT_TEXT.typeId))
                before = copy.deepcopy(self.frame._models)
                plan = self.frame.display_plan()
                self.assertIn('Aktarılacak dosyalar:', self.frame.review.GetValue())
                self.frame.language_choice._choose(1)
                self.assertEqual(self.frame.footprint_preview.language, 'en')
                self.assertEqual(self.frame.symbol_preview.language, 'en')
                self.assertFalse(self.frame.parts_list.IsChecked(0))
                self.assertEqual(self.frame._current_model_index, 1)
                self.assertEqual(control.GetValue(), 7)
                self.assertEqual(self.frame._models, before)
                self.assertIs(self.frame.plan, plan)
                self.assertTrue(self.frame.apply_button.IsEnabled())
                self.assertIn('Destination files:', self.frame.review.GetValue())
                self.assertNotIn('Aktarılacak', self.frame.review.GetValue())
                self.assertIn('symbols', self.frame.summary.GetLabel())
                self.assertIn('Plan ready', self.frame.status.GetLabel())
                self.assertIn('TestSwitch', self.frame.detail.GetLabel())
                self.frame.language_choice._choose(0)
                self.assertEqual(self.frame._current_model_index, 1)
                self.assertEqual(self.frame._models, before)
                self.assertIn('Aktarılacak dosyalar:', self.frame.review.GetValue())

    def test_translated_library_labels_keep_the_selected_destination(self):
        self.frame.Destroy()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            inventory = {}
            for key, suffix in [('symbols', '.kicad_sym'), ('footprints', '.pretty')]:
                inventory[key] = [dict(name=name, path=str(root/(name+suffix)),
                                       bundled=True, writable=False)
                                  for name in ('A_First', 'Z_Selected')]
            with patch.dict(os.environ, {'LIBRARY_IMPORTER_SETTINGS': str(root/'settings.json')}), \
                    patch('library_importer.gui.LivePreviewPanel', RecordingLivePreview), \
                    patch('library_importer.libraries.discover_libraries', return_value=inventory):
                self.frame = MainFrame(config_dir=str(root/'config'))
                self.frame.symbol_choice.SetSelection(1)
                self.frame.footprint_choice.SetSelection(1)
                for language_index in (1, 0, 1):
                    self.frame.language_choice._choose(language_index)
                    for key, choice in [('symbols', self.frame.symbol_choice),
                                        ('footprints', self.frame.footprint_choice)]:
                        self.assertEqual(self.frame._libraries[key][choice.GetSelection()]['name'],
                                         'Z_Selected')


class LivePreviewLanguageTests(unittest.TestCase):
    def setUp(self):
        if not wx.html2.WebView.IsBackendAvailable(wx.html2.WebViewBackendEdge):
            self.skipTest('Edge WebView2 is unavailable.')
        self.app = wx.GetApp() or wx.App(False)
        self.frame = wx.Frame(None, size=(700, 500))
        self.panel = LivePreviewPanel(self.frame, language='tr')
        box = wx.BoxSizer(wx.VERTICAL)
        box.Add(self.panel, 1, wx.EXPAND)
        self.frame.SetSizer(box)
        self.frame.Show()
        self.loaded = 0
        self.panel.web.Bind(wx.html2.EVT_WEBVIEW_LOADED, self.on_loaded)
        self.pump_until(lambda: self.loaded > 0)

    def tearDown(self):
        if hasattr(self, 'frame'):
            self.panel.dispose()
            self.frame.Destroy()
            wx.Yield()

    def on_loaded(self, event):
        self.loaded += 1
        event.Skip()

    def on_loop(self, callback):
        loop = wx.GUIEventLoop()
        result, errors = [], []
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

    def pump_until(self, predicate, timeout=6000):
        loop = wx.GUIEventLoop()
        deadline = time.monotonic() + timeout/1000
        reached, timers = [], []
        def check():
            if predicate():
                reached.append(True)
                wx.CallAfter(loop.Exit)
            elif time.monotonic() >= deadline:
                wx.CallAfter(loop.Exit)
            else:
                timers.append(wx.CallLater(15, check))
        wx.CallAfter(check)
        with wx.EventLoopActivator(loop):
            loop.Run()
        for timer in timers:
            timer.Stop()
        self.assertTrue(reached, 'The preview condition should finish before timeout.')

    def script(self, expression):
        ok, value = self.on_loop(lambda: self.panel.web.RunScript('JSON.stringify('+expression+')'))
        self.assertTrue(ok, value)
        return json.loads(value)

    def test_empty_webview_and_current_status_switch_languages(self):
        self.assertIn('3B model seçildiğinde', self.script('document.body.textContent'))
        previous = self.loaded
        self.panel.set_language('en')
        self.pump_until(lambda: self.loaded > previous)
        self.assertEqual(self.script('document.body.textContent'), 'The selected 3D model will appear here.')
        self.panel._status('3B geometri hazırlanıyor…', 'Preparing 3D geometry…')
        self.assertEqual(self.panel.note.GetLabel(), 'Preparing 3D geometry…')
        self.panel.set_language('tr')
        self.assertEqual(self.panel.note.GetLabel(), '3B geometri hazırlanıyor…')
        self.panel.set_language('en')
        self.assertEqual(self.panel.note.GetLabel(), 'Preparing 3D geometry…')

    def test_loaded_live_view_translates_without_reexport_or_camera_transform_changes(self):
        with patch('library_importer.model_preview.prepare_scene', return_value=scene('language')) as prepare:
            self.panel.set_selection(inspection(), {}, 'TestPart')
            self.pump_until(lambda: self.panel._ready and not self.panel._fit_pending)
            self.assertIn('Sürükle', self.script('document.getElementById("hint").textContent'))
            before = self.script('window.libraryPreview.inspect()')
            loaded_count = self.loaded
            self.on_loop(lambda: self.panel.set_language('en'))
            self.assertIn('Drag: orbit', self.script('document.getElementById("hint").textContent'))
            self.assertEqual(self.panel.note.GetLabel(), 'Live 3D · changes update automatically.')
            self.assertEqual(self.script('window.libraryPreview.inspect()'), before)
            self.assertEqual(self.loaded, loaded_count)
            self.on_loop(lambda: self.panel.set_language('tr'))
            self.assertIn('Sürükle', self.script('document.getElementById("hint").textContent'))
            self.assertEqual(self.script('window.libraryPreview.inspect()'), before)
            self.assertEqual(prepare.call_count, 1)


if __name__ == '__main__':
    unittest.main()
