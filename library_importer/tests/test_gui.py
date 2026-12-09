"""Native wx workflow checks using only temporary, synthetic component files."""
import copy
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import wx

from library_importer.core import inspect_source
from library_importer.gui import MainFrame
from library_importer.preview import geometry
from library_importer.sexpr import parse, dumps, q, children, child


SYMBOL = '''(kicad_symbol_lib (version 20211014) (generator "test")
 (symbol "TestSwitch" (in_bom yes) (on_board yes)
  (property "Reference" "SW" (at 8 8 0) (effects (font (size 1 1))))
  (property "Value" "TestSwitch" (at 8 6 0) (effects (font (size 1 1))))
  (property "Footprint" "TestSwitch" (at 0 0 0) (effects (font (size 1 1)) hide))
  (rectangle (start 2.54 2.54) (end 7.62 -2.54) (stroke (width .2) (type default)) (fill (type background)))
  (pin passive line (at 0 0 0) (length 2.54)
   (name "COM" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))))'''
FOOTPRINT = '''(footprint "TestSwitch" (layer "F.Cu")
 (fp_rect (start -2 -1) (end 2 1) (layer "F.SilkS") (stroke (width .2) (type default)))
 (pad "1" smd rect (at -2 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))
 (model "TestSwitch.step" (offset (xyz 0 .42 1)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 90))))'''


class RecordingLivePreview(wx.Panel):
    """Observe UI dispatch without exporting intentionally synthetic STEP data."""
    def __init__(self, parent, language='tr'):
        super().__init__(parent)
        self.language = language
        self.calls = []
        self.clears = 0
        self.disposed = False

    def set_selection(self, inspection, options, footprint_name, selected_model=0):
        self.calls.append((inspection, copy.deepcopy(options), footprint_name, selected_model))

    def clear(self):
        self.clears += 1

    def set_language(self, language):
        self.language = language

    def dispose(self):
        self.disposed = True


class ImporterGUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = wx.GetApp() or wx.App(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        source = self.root/'source'
        source.mkdir()
        (source/'TestSwitch.kicad_sym').write_text(SYMBOL, 'utf-8')
        (source/'TestSwitch.kicad_mod').write_text(FOOTPRINT, 'utf-8')
        (source/'TestSwitch.step').write_text('ISO-10303-21;\nEND-ISO-10303-21;\n', 'utf-8')
        self.environment = patch.dict(os.environ, {'LIBRARY_IMPORTER_HEADLESS': '1',
                                                   'LIBRARY_IMPORTER_SETTINGS':str(self.root/'preferences.json')})
        self.environment.start()
        self.live_panel_patch = patch('library_importer.gui.LivePreviewPanel', RecordingLivePreview)
        self.live_panel_patch.start()
        self.frame = MainFrame(config_dir=str(self.root/'config'))
        self.frame.Show()
        wx.Yield()
        self.scan = inspect_source(source)
        self.frame.load_inspection(self.scan)
        self.frame.base_dir.SetValue(str(self.root/'libraries'))
        wx.Yield()

    def tearDown(self):
        if self.frame:
            self.frame.Destroy()
        wx.Yield()
        self.live_panel_patch.stop()
        self.environment.stop()
        self.temp.cleanup()

    def test_body_click_previews_without_removing_import_selection(self):
        items = self.frame.parts_list
        self.assertEqual(items.GetCount(), 2)
        self.assertTrue(items.IsChecked(0))
        event = wx.MouseEvent(wx.wxEVT_LEFT_UP)
        event.SetPosition((100, 10))
        items.GetEventHandler().ProcessEvent(event)
        self.assertTrue(items.IsChecked(0))
        self.assertEqual(items.GetSelection(), 0)
        event.SetPosition((10, 10))
        items.GetEventHandler().ProcessEvent(event)
        self.assertFalse(items.IsChecked(0))
        self.assertTrue(items.IsChecked(1))

    def test_default_model_transform_is_displayed_without_creating_override(self):
        self.assertEqual(self.frame.current_footprint_name, 'TestSwitch')
        self.assertEqual([c.GetValue() for c in self.frame.transform_fields['offset']], [0, .42, 1])
        options = self.frame.current_options()
        self.assertEqual(options['model_overrides'], {})
        self.assertEqual(options['source_action'], 'copy')
        self.assertEqual(options['symbol_nickname'], 'User_Switch')

    def test_review_is_read_only_then_apply_writes_only_temporary_destinations(self):
        plan = self.frame.display_plan()
        self.assertTrue(plan['writes'])
        self.assertTrue(self.frame.apply_button.IsEnabled())
        self.assertTrue(all(not Path(row['path']).exists() for row in plan['writes']))
        self.frame.apply_current_plan()
        self.assertTrue(self.frame._busy)
        self.assertFalse(self.frame.target_mode.IsEnabled())
        self.assertFalse(self.frame.source_path.IsEditable())
        deadline = time.monotonic()+10
        while self.frame._busy and time.monotonic()<deadline:
            wx.Yield()
            time.sleep(.01)
        self.assertFalse(self.frame._busy)
        self.assertIsNotNone(self.frame.result)
        self.assertTrue(all(Path(path).is_file() for path in self.frame.result['files']))
        self.assertTrue((self.root/'source/TestSwitch.kicad_sym').is_file())
        self.assertFalse(self.frame.apply_button.IsEnabled())
        self.assertTrue(self.frame.target_mode.IsEnabled())

    def test_changing_options_invalidates_review_and_busy_numeric_faces_stay_light(self):
        self.frame.display_plan()
        self.frame.library_name.SetValue('User_Other')
        wx.Yield()
        self.assertIsNone(self.frame.plan)
        self.assertFalse(self.frame.apply_button.IsEnabled())
        self.frame._busy_state(True)
        self.assertFalse(self.frame.model_choice.IsEnabled())
        for controls in self.frame.transform_fields.values():
            for ctrl in controls:
                self.assertFalse(ctrl.IsEnabled())
                colour = ctrl._editor.GetBackgroundColour()
                self.assertGreater(min(colour.Red(), colour.Green(), colour.Blue()), 210)
        self.frame._busy_state(False)

    def test_canvas_runs_actual_drawing_for_both_document_types(self):
        for panel in (self.frame.footprint_preview, self.frame.symbol_preview):
            with self.subTest(kind=panel.kind):
                self.assertTrue(panel.primitives)
                bitmap = wx.Bitmap(700, 360)
                dc = wx.MemoryDC(bitmap)
                with patch('library_importer.preview.wx.AutoBufferedPaintDC', return_value=dc):
                    panel._paint(None)
                dc.SelectObject(wx.NullBitmap)
                image = bitmap.ConvertToImage()
                self.assertEqual((image.GetRed(2, 2), image.GetGreen(2, 2), image.GetBlue(2, 2)), (23, 43, 60))

    def test_language_switch_and_model_controls_remain_usable(self):
        self.frame.language_choice._choose(1)
        wx.Yield()
        self.assertEqual(self.frame.language, 'en')
        self.assertEqual(self.frame.apply_button.GetLabel(), 'Import to library')
        self.frame.preview_tabs.SetSelection(2)
        wx.Yield()
        self.assertEqual(self.frame.live_preview.language, 'en')
        self.assertTrue(self.frame.live_preview.calls)
        self.assertGreaterEqual(self.frame.live_preview.GetMinSize().height, 240)
        self.assertEqual(self.frame.current_options()['model_overrides'], {})

    def test_live_tab_loads_automatically_and_transform_edits_stream_without_button(self):
        preview = self.frame.live_preview
        self.assertFalse(preview.calls, 'Scanning must not start a hidden native export.')
        self.frame.preview_tabs.SetSelection(2)
        self.assertEqual(len(preview.calls), 1)
        self.assertEqual(preview.calls[-1][1], {'model_overrides': {}})
        self.frame.display_plan()
        for key, axis, value in [('offset', 0, 2.5), ('rotation', 2, 37), ('scale', 1, 1.3)]:
            control = self.frame.transform_fields[key][axis]
            control.SetValue(value)
            event = wx.CommandEvent(wx.EVT_TEXT.typeId, control.GetId())
            event.SetEventObject(control)
            control.GetEventHandler().ProcessEvent(event)
            edit = preview.calls[-1][1]['model_overrides']['TestSwitch']
            self.assertEqual(edit[key][axis], value)
        self.assertEqual(len(preview.calls), 4)
        self.assertIsNone(self.frame.plan)
        self.assertFalse(self.frame.apply_button.IsEnabled())
        self.assertEqual(preview.calls[-1][2:], ('TestSwitch', 0))
        self.frame._reset_model(None)
        self.assertEqual(preview.calls[-1][1], {'model_overrides': {}})
        self.assertEqual([field.GetValue() for field in self.frame.transform_fields['offset']], [0, .42, 1])

    def test_live_preview_ignores_destination_validity_and_clears_on_source_change(self):
        self.frame.target_mode.SetSelection(2)
        for field in self.frame.manual_fields.values():
            field.SetValue('')
        self.frame.preview_tabs.SetSelection(2)
        preview = self.frame.live_preview
        self.assertTrue(preview.calls, 'Preview must not require configuring an import destination.')
        clears = preview.clears
        self.frame.source_path.SetValue(str(self.root/'different.zip'))
        wx.Yield()
        self.assertGreater(preview.clears, clears)
        self.assertIsNone(self.frame.inspection)
        self.assertIsNone(self.frame.current_footprint_name)
        self.assertFalse(self.frame.model_choice.IsEnabled())
        clears = preview.clears
        self.frame.load_inspection(self.scan)
        self.assertGreater(preview.clears, clears)
        self.assertIs(preview.calls[-1][0], self.scan)

    def test_downloaded_model_choice_streams_without_preview_button(self):
        (self.root/'source/Replacement.step').write_text('ISO-10303-21;\nEND-ISO-10303-21;', 'utf-8')
        self.frame.load_inspection(inspect_source(self.root/'source'))
        self.frame.preview_tabs.SetSelection(2)
        replacement_index = self.frame._model_paths.index('Replacement.step')
        self.frame.model_choice._choose(replacement_index)
        edit = self.frame.live_preview.calls[-1][1]['model_overrides']['TestSwitch']
        self.assertEqual(edit['path'], 'Replacement.step')

    def test_closing_disposes_pending_preview_work(self):
        preview = self.frame.live_preview
        self.frame.Close()
        wx.Yield()
        self.assertTrue(preview.disposed)
        self.frame = None

    def test_several_models_retain_independent_edits_when_switching_slots(self):
        footprint = parse(FOOTPRINT)
        footprint.append(['model', q('Extra.step'), ['offset', ['xyz', '1', '2', '3']],
                          ['rotate', ['xyz', '0', '0', '45']], ['scale', ['xyz', '1', '1', '1']]])
        (self.root/'source/TestSwitch.kicad_mod').write_text(dumps(footprint), 'utf-8')
        (self.root/'source/Extra.step').write_text('ISO-10303-21;\nEND-ISO-10303-21;\n', 'utf-8')
        self.frame.load_inspection(inspect_source(self.root/'source'))
        self.frame.preview_tabs.SetSelection(2)
        self.frame.transform_fields['offset'][0].SetValue(2)
        self.frame._model_values_changed(wx.CommandEvent(wx.EVT_TEXT.typeId))
        self.frame.model_slot_choice._choose(1)
        self.frame.transform_fields['rotation'][2].SetValue(180)
        self.frame._model_values_changed(wx.CommandEvent(wx.EVT_TEXT.typeId))
        self.frame.model_slot_choice._choose(0)
        self.assertEqual(self.frame.live_preview.calls[-1][3], 0)
        self.assertEqual(self.frame.transform_fields['offset'][0].GetValue(), 2)
        options = self.frame.current_options()
        edits = options['model_overrides']['TestSwitch']['edits']
        self.assertEqual({edit['model_index'] for edit in edits}, {0, 1})
        plan = self.frame.prepare_current_plan()
        output = next(write for write in plan['writes'] if write['kind'] == 'footprint')
        models = children(parse(output['data']), 'model')
        self.assertEqual(len(models), 2)
        self.assertEqual(float(child(child(models[0], 'offset'), 'xyz')[1]), 2)
        self.assertEqual(float(child(child(models[1], 'rotate'), 'xyz')[3]), 180)


if __name__ == '__main__':
    unittest.main()
