"""Interactive local library import with reviewed destinations and real previews."""
from __future__ import annotations

from pathlib import Path
import threading

import wx
import wx.lib.scrolledpanel

from .ui_controls import (
    LightButton, LightCheckBox, LightCheckListBox, LightChoice,
    LightNotebook, LightSpinCtrlDouble, WHITE, TEXT, MUTED, LINE, SOFT,
    install_light_native_theme,
)
from .preview import PreviewPanel
from . import __version__
from .model_preview import LivePreviewPanel


class PartCheckList(LightCheckListBox):
    """Preview by clicking a row; change inclusion only at its checkbox."""
    def _click(self, event):
        if not self.IsEnabled():
            return
        index = self.VirtualHitTest(event.GetY())
        if index == wx.NOT_FOUND:
            return
        self.SetFocus()
        if event.GetX() < self.FromDIP(27):
            self._toggle(index)
        else:
            self.SetSelection(index)
            selected = wx.CommandEvent(wx.EVT_LISTBOX.typeId, self.GetId())
            selected.SetEventObject(self)
            selected.SetInt(index)
            selected.SetString(self.GetString(index))
            self.GetEventHandler().ProcessEvent(selected)


class MainFrame(wx.Frame):
    def __init__(self, parent=None, initial_source='', project_dir=None, config_dir=None):
        work_area = wx.GetClientDisplayRect()
        initial_size = (min(1220, max(950, work_area.width-60)), min(1000, max(700, work_area.height-70)))
        super().__init__(parent, title='Library Importer '+__version__, size=initial_size)
        icon = Path(__file__).with_name('toolbar-48.png')
        if icon.is_file():
            self.SetIcon(wx.Icon(str(icon), wx.BITMAP_TYPE_PNG))
        self.SetMinSize((950, 700))
        self.project_dir = str(project_dir) if project_dir else None
        self.config_dir = str(config_dir) if config_dir else None
        self.inspection = None
        self.plan = None
        self.result = None
        self.current_footprint_name = None
        self._current_model_index = 0
        self._models = {}
        self._records = []
        self._busy = False
        self._ignore_changes = True
        self._model_dirty = False
        self._labels, self._choice_labels = [], []
        self._dynamic_text = {}
        self._review_kind = None
        self._buttons = []
        try:
            from .settings import load_settings
            self._preferences = load_settings()
        except Exception:
            self._preferences = {}
        self.language = self._preferences.get('language', 'tr')
        self._build(initial_source)
        install_light_native_theme(self)
        self._ignore_changes = False
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self._load_library_choices()
        self.Center()
        if initial_source:
            wx.CallAfter(self.inspect_current_source)

    def tr(self, turkish, english):
        return english if self.language == 'en' else turkish

    def label(self, widget, turkish, english):
        widget.SetLabel(self.tr(turkish, english))
        self._labels.append((widget, turkish, english))
        return widget

    def localized(self, widget, turkish, english):
        """Keep current status/summary text translatable after it changes."""
        self._dynamic_text[widget] = (turkish, english)
        widget.SetLabel(self.tr(turkish, english))

    def static(self, parent, turkish, english, bold=False, colour=TEXT):
        widget = self.label(wx.StaticText(parent), turkish, english)
        widget.SetForegroundColour(colour)
        if bold:
            widget.SetFont(widget.GetFont().Bold())
        return widget

    def button(self, parent, turkish, english, callback):
        widget = self.label(LightButton(parent), turkish, english)
        widget.Bind(wx.EVT_BUTTON, callback)
        self._buttons.append(widget)
        return widget

    def choice(self, parent, pairs, selection=0):
        widget = LightChoice(parent, choices=[self.tr(*pair) for pair in pairs])
        widget.SetSelection(selection)
        self._choice_labels.append((widget, pairs))
        return widget

    @staticmethod
    def entry(parent, value='', readonly=False):
        entry = wx.TextCtrl(parent, value=str(value), style=wx.TE_READONLY if readonly else 0)
        entry.SetBackgroundColour(WHITE)
        entry.SetForegroundColour(TEXT)
        return entry

    def _build(self, initial_source):
        self.SetBackgroundColour(SOFT)
        self.SetFont(wx.Font(wx.FontInfo(9).FaceName('Segoe UI')))
        shell = wx.Panel(self)
        shell.SetBackgroundColour(SOFT)
        outer = wx.BoxSizer(wx.VERTICAL)
        header = wx.Panel(shell)
        header.SetBackgroundColour('#172e43')
        hs = wx.BoxSizer(wx.HORIZONTAL)
        brand = wx.BoxSizer(wx.VERTICAL)
        heading = wx.StaticText(header, label='Library Importer')
        heading.SetFont(wx.Font(wx.FontInfo(21).Bold().FaceName('Segoe UI')))
        heading.SetForegroundColour(WHITE)
        title_width, title_height = heading.GetTextExtent('Library Importer')
        heading.SetMinSize((title_width+14, title_height+8))
        brand.Add(heading)
        sub = self.static(header, 'İndirilen parçaları seç, kütüphaneni belirle, tek adımda ekle.',
                          'Choose downloaded parts, choose a library, import together.', colour='#c8dce5')
        brand.Add(sub, 0, wx.TOP, 5)
        hs.Add(brand, 1, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 12)
        version = wx.StaticText(header, label='KiCad 10  ·  v'+__version__)
        version.SetForegroundColour('#c8dce5')
        hs.Add(version, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 18)
        self.language_choice = LightChoice(header, choices=['Türkçe', 'English'], size=(100, -1))
        self.language_choice.SetSelection(1 if self.language == 'en' else 0)
        self.language_choice.Bind(wx.EVT_CHOICE, self._change_language)
        hs.Add(self.language_choice, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 17)
        header.SetSizer(hs)
        outer.Add(header, 0, wx.EXPAND)

        source_panel = wx.Panel(shell)
        source_panel.SetBackgroundColour(WHITE)
        ss = wx.BoxSizer(wx.VERTICAL)
        ss.Add(self.static(source_panel, '1 · Kaynak dosya veya klasör', '1 · Source file or folder', True),
               0, wx.LEFT | wx.RIGHT | wx.TOP, 12)
        sr = wx.BoxSizer(wx.HORIZONTAL)
        self.source_path = self.entry(source_panel, initial_source or self._preferences.get('last_source', ''))
        self.source_path.SetName('Source path')
        sr.Add(self.source_path, 1, wx.EXPAND | wx.RIGHT, 6)
        sr.Add(self.button(source_panel, 'Dosya…', 'File…', self._browse_file), 0, wx.RIGHT, 6)
        sr.Add(self.button(source_panel, 'Klasör…', 'Folder…', self._browse_folder), 0, wx.RIGHT, 6)
        self.scan_button = self.button(source_panel, 'İncele', 'Inspect', self.inspect_current_source)
        sr.Add(self.scan_button)
        ss.Add(sr, 0, wx.EXPAND | wx.ALL, 8)
        self.summary = self.static(source_panel, 'ZIP, klasör, .kicad_sym veya .kicad_mod seç. Kaynağa varsayılan olarak dokunulmaz.',
                                   'Choose a ZIP, folder, .kicad_sym or .kicad_mod. Copying preserves the source.')
        ss.Add(self.summary, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        source_panel.SetSizer(ss)
        outer.Add(source_panel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 12)

        split = wx.SplitterWindow(shell, style=wx.SP_LIVE_UPDATE | wx.SP_3DSASH)
        split.SetMinimumPaneSize(300)
        left = wx.lib.scrolledpanel.ScrolledPanel(split)
        left.SetBackgroundColour(WHITE)
        ls = wx.BoxSizer(wx.VERTICAL)
        ls.Add(self.static(left, '2 · Kütüphane ve aktarım', '2 · Library and import', True), 0, wx.ALL, 12)
        ls.Add(self.static(left, 'Hedef seçimi', 'Destination'), 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        self.target_mode = self.choice(left, [
            ('Otomatik kategori / özel kütüphane', 'Automatic category / custom library'),
            ('Mevcut kütüphanelerden seç', 'Choose existing libraries'),
            ('Dosya yollarını kendim belirleyeceğim', 'Specify destination paths'),
        ])
        ls.Add(self.target_mode, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        self.target_mode.Bind(wx.EVT_CHOICE, self._target_mode_changed)

        self.auto_panel = wx.Panel(left)
        self.auto_panel.SetBackgroundColour(WHITE)
        au = wx.BoxSizer(wx.VERTICAL)
        self.library_name = self.entry(self.auto_panel, self._preferences.get('library_name', ''))
        au.Add(self.static(self.auto_panel, 'Kütüphane adı', 'Library name'), 0, wx.BOTTOM, 4)
        au.Add(self.library_name, 0, wx.EXPAND | wx.BOTTOM, 10)
        self.base_dir = self.entry(self.auto_panel, self._preferences.get('base_dir', ''))
        au.Add(self.static(self.auto_panel, 'Özel kütüphane ana klasörü (isteğe bağlı)', 'Custom library root (optional)'), 0, wx.BOTTOM, 4)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(self.base_dir, 1, wx.RIGHT, 5)
        row.Add(self.button(self.auto_panel, 'Seç…', 'Browse…', self._browse_destination_root))
        au.Add(row, 0, wx.EXPAND)
        self.auto_panel.SetSizer(au)
        ls.Add(self.auto_panel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        self.existing_panel = wx.Panel(left)
        self.existing_panel.SetBackgroundColour(WHITE)
        ex = wx.BoxSizer(wx.VERTICAL)
        ex.Add(self.static(self.existing_panel, 'Sembol kütüphanesi', 'Symbol library'), 0, wx.BOTTOM, 4)
        self.symbol_choice = LightChoice(self.existing_panel)
        ex.Add(self.symbol_choice, 0, wx.EXPAND | wx.BOTTOM, 10)
        ex.Add(self.static(self.existing_panel, 'Footprint kütüphanesi', 'Footprint library'), 0, wx.BOTTOM, 4)
        self.footprint_choice = LightChoice(self.existing_panel)
        ex.Add(self.footprint_choice, 0, wx.EXPAND)
        self.existing_panel.SetSizer(ex)
        self.existing_panel.Hide()
        ls.Add(self.existing_panel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        self.manual_panel = wx.Panel(left)
        self.manual_panel.SetBackgroundColour(WHITE)
        man = wx.BoxSizer(wx.VERTICAL)
        self.manual_fields = {}
        for key, tr, en in (
            ('symbol_library_path', 'Sembol dosyası (.kicad_sym)', 'Symbol file (.kicad_sym)'),
            ('symbol_nickname', 'Sembol kütüphanesi adı', 'Symbol library nickname'),
            ('footprint_library_path', 'Footprint klasörü (.pretty)', 'Footprint directory (.pretty)'),
            ('footprint_nickname', 'Footprint kütüphanesi adı', 'Footprint library nickname'),
            ('model_directory', '3D model klasörü', '3D model directory'),
        ):
            man.Add(self.static(self.manual_panel, tr, en), 0, wx.BOTTOM, 4)
            ctrl = self.entry(self.manual_panel)
            self.manual_fields[key] = ctrl
            man.Add(ctrl, 0, wx.EXPAND | wx.BOTTOM, 9)
        self.manual_panel.SetSizer(man)
        self.manual_panel.Hide()
        ls.Add(self.manual_panel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        self.target_note = self.static(left,
            'KiCad ile gelen kategoriler için User_Diode gibi size ait bir kütüphane oluşturulur. Özel mevcut kütüphaneler doğrudan kullanılabilir.',
            'Bundled categories use your own companion library, such as User_Diode. Existing custom libraries can be used directly.', colour=MUTED)
        self.target_note.Wrap(330)
        ls.Add(self.target_note, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        ls.Add(self.static(left, 'Aynı isim zaten varsa', 'If a name already exists'), 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        self.conflict_choice = self.choice(left, [('Yeni ad oluştur', 'Create a new name'),
                                                  ('Mevcut parçayı atla', 'Skip existing part'),
                                                  ('Yedekleyip değiştir', 'Back up and replace')])
        ls.Add(self.conflict_choice, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        ls.Add(self.static(left, 'Kaynak dosyası', 'Original source'), 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        self.source_action = self.choice(left, [('Kopyala; kaynak yerinde kalsın', 'Copy; keep the original'),
                                                ('Aktarımdan sonra ImportedSources içine taşı', 'Move to ImportedSources after import')])
        ls.Add(self.source_action, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        self.scope_choice = self.choice(left, [('Genel KiCad kütüphanelerine kaydet', 'Register in global KiCad libraries'),
                                               ('Yalnız bu projeye kaydet', 'Register for this project only')])
        if not self.project_dir:
            self.scope_choice.Set(['Genel KiCad kütüphanelerine kaydet' if self.language == 'tr' else 'Register in global KiCad libraries'])
            self.scope_choice.SetSelection(0)
        ls.Add(self.scope_choice, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        left.SetSizer(ls)
        left.SetupScrolling(scroll_x=False)
        self.left_panel = left

        right = wx.Panel(split)
        right.SetBackgroundColour(WHITE)
        rs = wx.BoxSizer(wx.VERTICAL)
        rs.Add(self.static(right, 'Bulunan parçalar · işaretli olanlar aktarılır', 'Detected parts · checked items will be imported', True),
               0, wx.ALL, 12)
        self.parts_list = PartCheckList(right, size=(-1, 72))
        self.parts_list.Bind(wx.EVT_LISTBOX, self._part_selected)
        self.parts_list.Bind(wx.EVT_CHECKLISTBOX, self._part_checked)
        rs.Add(self.parts_list, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        self.detail = self.static(right, 'Bir sembol veya footprint seçerek önizle.', 'Select a symbol or footprint to preview.', colour=MUTED)
        rs.Add(self.detail, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        self.preview_tabs = LightNotebook(right)
        self.footprint_preview = PreviewPanel(self.preview_tabs, 'footprint', language=self.language)
        self.symbol_preview = PreviewPanel(self.preview_tabs, 'symbol', language=self.language)
        self.preview_tabs.AddPage(self.footprint_preview, self.tr('Footprint', 'Footprint'))
        self.preview_tabs.AddPage(self.symbol_preview, self.tr('Sembol', 'Symbol'))
        self.model_panel = self._build_model_panel(self.preview_tabs)
        self.preview_tabs.AddPage(self.model_panel, self.tr('Canlı 3B', 'Live 3D'))
        self.preview_tabs.Bind(wx.EVT_NOTEBOOK_PAGE_CHANGED, self._preview_tab_changed)
        rs.Add(self.preview_tabs, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        right.SetSizer(rs)
        split.SplitVertically(left, right, 385)
        split.SetSashGravity(0.0)
        outer.Add(split, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 12)

        review_panel = wx.Panel(shell)
        review_panel.SetBackgroundColour(WHITE)
        rv = wx.BoxSizer(wx.VERTICAL)
        rv.Add(self.static(review_panel, '3 · Aktarım planı', '3 · Import plan', True), 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)
        self.review = wx.TextCtrl(review_panel, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_DONTWRAP,
                                  size=(-1, 80))
        self.review.SetBackgroundColour(WHITE)
        self.review.SetForegroundColour(TEXT)
        rv.Add(self.review, 1, wx.EXPAND | wx.ALL, 12)
        review_panel.SetSizer(rv)
        outer.Add(review_panel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 12)
        footer = wx.BoxSizer(wx.HORIZONTAL)
        self.status = self.static(shell, 'Hazır · önce kaynağı incele.', 'Ready · inspect a source first.', colour=MUTED)
        footer.Add(self.status, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        self.plan_button = self.button(shell, 'Planı göster', 'Review plan', self.display_plan)
        self.apply_button = self.button(shell, 'Kütüphaneye ekle', 'Import to library', self.apply_current_plan)
        self.apply_button.Enable(False)
        footer.Add(self.plan_button, 0, wx.RIGHT, 8)
        footer.Add(self.apply_button)
        outer.Add(footer, 0, wx.EXPAND | wx.ALL, 12)
        shell.SetSizer(outer)
        frame_sizer = wx.BoxSizer(wx.VERTICAL)
        frame_sizer.Add(shell, 1, wx.EXPAND)
        self.SetSizer(frame_sizer)

        self.source_path.Bind(wx.EVT_TEXT, self._source_changed)
        for control in [self.library_name, self.base_dir, *self.manual_fields.values()]:
            control.Bind(wx.EVT_TEXT, self._changed)
        for control in (self.symbol_choice, self.footprint_choice, self.conflict_choice,
                        self.source_action, self.scope_choice):
            control.Bind(wx.EVT_CHOICE, self._changed)

    def _build_model_panel(self, parent):
        panel = wx.Panel(parent)
        panel.SetBackgroundColour(WHITE)
        outer = wx.BoxSizer(wx.HORIZONTAL)
        controls = wx.lib.scrolledpanel.ScrolledPanel(panel, size=(350, -1))
        controls.SetBackgroundColour(WHITE)
        controls.SetMinSize((350, 120))
        box = wx.BoxSizer(wx.VERTICAL)
        box.Add(self.static(controls, 'Footprint üzerindeki bağlı model', 'Associated model on the footprint'),
                0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        self.model_slot_choice = LightChoice(controls)
        self.model_slot_choice.Bind(wx.EVT_CHOICE, self._model_slot_changed)
        box.Add(self.model_slot_choice, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        box.Add(self.static(controls, 'İndirilen dosyadan model seç (isteğe bağlı)', 'Choose a downloaded model file (optional)'),
                0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        self.model_choice = LightChoice(controls)
        self.model_choice.Bind(wx.EVT_CHOICE, self._model_changed)
        box.Add(self.model_choice, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        grid = wx.FlexGridSizer(4, 4, 4, 5)
        grid.Add(wx.StaticText(controls), 0)
        for axis in ('X', 'Y', 'Z'):
            grid.Add(wx.StaticText(controls, label=axis), 0, wx.ALIGN_CENTER)
        self.transform_fields = {}
        for key, tr, en, default, minimum, maximum, inc in (
            ('offset', 'Ofset (mm)', 'Offset (mm)', 0, -10000, 10000, .1),
            ('rotation', 'Dönüş (°)', 'Rotation (°)', 0, -36000, 36000, 1),
            ('scale', 'Ölçek', 'Scale', 1, .0001, 10000, .01),
        ):
            grid.Add(self.static(controls, tr, en), 0, wx.ALIGN_CENTER_VERTICAL)
            fields = []
            for axis in ('X', 'Y', 'Z'):
                field = LightSpinCtrlDouble(controls, min=minimum, max=maximum, initial=default, inc=inc, size=(68, -1))
                field.SetDigits(4 if key == 'scale' else 3)
                field.SetName(f'Model {key} {axis}')
                field.Bind(wx.EVT_TEXT, self._model_values_changed)
                fields.append(field)
                grid.Add(field, 1, wx.EXPAND)
            self.transform_fields[key] = fields
        for col in (1, 2, 3):
            grid.AddGrowableCol(col)
        box.Add(grid, 0, wx.EXPAND | wx.ALL, 12)
        self.model_note = self.static(controls,
            'Değerler değiştikçe 3B görünüm yenilenir. Footprint ve padler sabit kalır.',
            'The 3D view updates as values change. The footprint and pads stay fixed.', colour=MUTED)
        self.model_note.Wrap(305)
        box.Add(self.model_note, 0, wx.EXPAND | wx.ALL, 12)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(self.button(controls, 'Kaynak değerleri', 'Restore source values', self._reset_model), 0, wx.RIGHT, 8)
        box.Add(row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        controls.SetSizer(box)
        controls.SetupScrolling(scroll_x=False)
        outer.Add(controls, 0, wx.EXPAND)
        self.model_controls = controls
        self.live_preview = LivePreviewPanel(panel, language=self.language)
        self.live_preview.SetMinSize((240, 240))
        outer.Add(self.live_preview, 1, wx.EXPAND)
        panel.SetSizer(outer)
        self._model_layout_horizontal = True

        def resize(event):
            horizontal = panel.GetClientSize().width >= 660
            if horizontal != self._model_layout_horizontal:
                self._model_layout_horizontal = horizontal
                outer.SetOrientation(wx.HORIZONTAL if horizontal else wx.VERTICAL)
                controls.SetMinSize((350, 120) if horizontal else (-1, 130))
                self.live_preview.SetMinSize((240, 240) if horizontal else (-1, 160))
                panel.Layout()
                controls.SetupScrolling(scroll_x=False)
            event.Skip()

        panel.Bind(wx.EVT_SIZE, resize)
        return panel

    def _change_language(self, event):
        self._save_model_values()
        self.language = 'en' if self.language_choice.GetSelection() == 1 else 'tr'
        for widget, tr, en in self._labels:
            widget.SetLabel(self.tr(tr, en))
        for widget, (tr, en) in self._dynamic_text.items():
            widget.SetLabel(self.tr(tr, en))
        for widget, pairs in self._choice_labels:
            selected = widget.GetSelection()
            translated = [self.tr(*pair) for pair in pairs]
            if widget is self.scope_choice and not self.project_dir:
                translated = translated[:1]
            widget.Set(translated)
            widget.SetSelection(min(max(0, selected), len(translated)-1))
        self.preview_tabs.SetPageText(1, self.tr('Sembol', 'Symbol'))
        self.preview_tabs.SetPageText(2, self.tr('Canlı 3B', 'Live 3D'))
        self.footprint_preview.set_language(self.language)
        self.symbol_preview.set_language(self.language)
        self.live_preview.set_language(self.language)
        self.target_note.Wrap(330)
        self.model_note.Wrap(305)
        self._load_library_choices()
        self._render_parts(keep_selection=True)
        if self.inspection:
            footprint = next((f for f in self.inspection['footprints']
                              if f['name'] == self.current_footprint_name), None)
            self._load_model_values(footprint, self._current_model_index)
        if self._review_kind == 'plan' and self.plan is not None:
            self._render_plan(self.plan)
        elif self._review_kind == 'result' and self.result is not None:
            self._render_result(self.result)
        self.Layout()
        self.left_panel.SetupScrolling(scroll_x=False)

    def _browse_file(self, event):
        with wx.FileDialog(self, self.tr('İndirilen parçayı seç', 'Choose a downloaded component'),
                           wildcard='Library files (*.zip;*.kicad_sym;*.kicad_mod)|*.zip;*.kicad_sym;*.kicad_mod|All files|*.*',
                           style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as dialog:
            if dialog.ShowModal() == wx.ID_OK:
                self.source_path.SetValue(dialog.GetPath())
                self.inspect_current_source()

    def _browse_folder(self, event):
        with wx.DirDialog(self, self.tr('Parça klasörünü seç', 'Choose the component folder')) as dialog:
            if dialog.ShowModal() == wx.ID_OK:
                self.source_path.SetValue(dialog.GetPath())
                self.inspect_current_source()

    def _browse_destination_root(self, event):
        with wx.DirDialog(self, self.tr('Kütüphane ana klasörü', 'Library root'), defaultPath=self.base_dir.GetValue()) as dialog:
            if dialog.ShowModal() == wx.ID_OK:
                self.base_dir.SetValue(dialog.GetPath())

    def _source_changed(self, event):
        if not self._ignore_changes:
            self.inspection = None
            self.current_footprint_name = None
            self.live_preview.clear()
            self._load_model_values(None)
            self._invalidate()
        event.Skip()

    def _changed(self, event=None):
        if not self._ignore_changes:
            self._invalidate()
        if event:
            event.Skip()

    def _invalidate(self):
        self.plan = None
        self.apply_button.Enable(False)
        self.localized(self.status, 'Seçimler değişti · aktarım planını yenile.', 'Options changed · review the plan again.')

    def _target_mode_changed(self, event):
        selected = self.target_mode.GetSelection()
        self.auto_panel.Show(selected == 0)
        self.existing_panel.Show(selected == 1)
        self.manual_panel.Show(selected == 2)
        self.left_panel.Layout()
        self.left_panel.SetupScrolling(scroll_x=False)
        self._changed(event)

    def _load_library_choices(self):
        from .libraries import discover_libraries
        old_symbol = self.symbol_choice.GetStringSelection()
        old_footprint = self.footprint_choice.GetStringSelection()
        previous = {}
        for key, choice in (('symbols', self.symbol_choice), ('footprints', self.footprint_choice)):
            entries = getattr(self, '_libraries', {}).get(key, [])
            index = choice.GetSelection()
            if 0 <= index < len(entries):
                previous[key] = (entries[index]['name'], entries[index]['path'])
        try:
            self._libraries = discover_libraries(config_dir=self.config_dir, project_dir=self.project_dir)
        except Exception as error:
            self._libraries = {'symbols': [], 'footprints': [], 'warnings': [str(error)]}
        for key, ctrl, old in (('symbols', self.symbol_choice, old_symbol), ('footprints', self.footprint_choice, old_footprint)):
            self._libraries[key] = sorted(
                (entry for entry in self._libraries.get(key, [])
                 if entry.get('enabled', True) and str(entry.get('format', 'KiCad')).casefold() == 'kicad'),
                key=lambda item: item['name'].casefold())
            labels = []
            for lib in self._libraries[key]:
                suffix = self.tr(' · özel kategori', ' · companion library') if lib.get('bundled') else ''
                labels.append(lib['name']+suffix)
            ctrl.Set(labels)
            same = next((i for i, lib in enumerate(self._libraries[key])
                         if (lib['name'], lib['path']) == previous.get(key)), None)
            if same is not None:
                ctrl.SetSelection(same)
            elif not ctrl.SetStringSelection(old) and labels:
                preferred = next((i for i, lib in enumerate(self._libraries[key]) if not lib.get('bundled') and lib.get('writable')), 0)
                ctrl.SetSelection(preferred)

    def _busy_state(self, busy, message=''):
        self._busy = busy
        for button in self._buttons:
            button.Enable(not busy)
        self.apply_button.Enable(not busy and self.plan is not None)
        for choice in (self.language_choice, self.target_mode, self.symbol_choice, self.footprint_choice,
                       self.conflict_choice, self.source_action, self.scope_choice, self.parts_list):
            choice.Enable(not busy)
        for entry in (self.source_path, self.library_name, self.base_dir, *self.manual_fields.values()):
            entry.SetEditable(not busy)
            entry.SetBackgroundColour(WHITE)
        self.model_choice.Enable(not busy and self.current_footprint_name is not None)
        self.model_slot_choice.Enable(not busy and self.current_footprint_name is not None)
        for fields in self.transform_fields.values():
            for control in fields:
                control.Enable(not busy and self.current_footprint_name is not None)
        if message:
            self.status.SetLabel(message)

    def _run_background(self, operation, finish, message):
        if self._busy:
            return
        self._busy_state(True, message)

        def worker():
            try:
                result, error = operation(), None
            except Exception as problem:
                result, error = None, str(problem)
            wx.CallAfter(done, result, error)

        def done(result, error):
            if self.IsBeingDeleted():
                return
            self._busy_state(False)
            if error:
                self._show_error(error)
            else:
                finish(result)

        threading.Thread(target=worker, daemon=True, name='LibraryImporter').start()

    def inspect_current_source(self, event=None):
        if self._busy:
            return
        from .core import inspect_source
        source = self.source_path.GetValue().strip().strip('"')
        if not source:
            self._show_error(self.tr('Önce bir dosya veya klasör seç.', 'Choose a file or folder first.'))
            return
        self._run_background(lambda: inspect_source(source), self.load_inspection,
                             self.tr('Kaynak inceleniyor…', 'Inspecting source…'))

    def load_inspection(self, inspection):
        """Public entry useful for deterministic previews and integration tests."""
        from .libraries import infer_category, destination_for
        self.inspection, self.plan, self.result = inspection, None, None
        self._models = {}
        self.live_preview.clear()
        self.current_footprint_name = None
        self._ignore_changes = True
        self.source_path.ChangeValue(str(inspection['source']))
        category = infer_category(inspection)
        destination = destination_for(category)
        if not self.library_name.GetValue().strip() or self.library_name.GetValue().startswith('User_'):
            self.library_name.ChangeValue(destination['symbol_nickname'])
        for key, field in self.manual_fields.items():
            field.ChangeValue(str(destination.get(key, '')))
        self._ignore_changes = False
        self._model_dirty = False
        self.localized(self.summary,
            f"{len(inspection.get('symbols', []))} sembol · {len(inspection.get('footprints', []))} footprint · {len(inspection.get('models', []))} 3D model · {category}",
            f"{len(inspection.get('symbols', []))} symbols · {len(inspection.get('footprints', []))} footprints · {len(inspection.get('models', []))} 3D models · {category}")
        self._render_parts()
        self.review.SetValue('\n'.join(inspection.get('warnings', [])))
        self._review_kind = 'inspection'
        self.localized(self.status, 'Kaynak hazır · hedefi kontrol edip planı göster.', 'Source ready · check the destination and review the plan.')
        self.apply_button.Enable(False)

    def _render_parts(self, keep_selection=False):
        if not self.inspection:
            return
        old_selection = self.parts_list.GetSelection() if keep_selection else 0
        old_checked = [self.parts_list.IsChecked(i) for i in range(self.parts_list.GetCount())] if keep_selection else []
        self._records = [('symbol', part) for part in self.inspection.get('symbols', [])]
        self._records += [('footprint', part) for part in self.inspection.get('footprints', [])]
        labels = [self.tr('Sembol', 'Symbol')+'  ·  '+p['name'] if kind == 'symbol' else 'Footprint  ·  '+p['name']
                  for kind, p in self._records]
        self.parts_list.Set(labels)
        for i in range(len(labels)):
            self.parts_list.Check(i, old_checked[i] if i < len(old_checked) else True)
        if labels:
            self.parts_list.SetSelection(min(max(0, old_selection), len(labels)-1))
            if not keep_selection:
                self._part_selected()
        else:
            self.footprint_preview.clear()
            self.symbol_preview.clear()
            self.current_footprint_name = None
            self._load_model_values(None)
            self.live_preview.clear()

    def _part_checked(self, event):
        self._part_selected()
        self._invalidate()

    def _part_selected(self, event=None):
        if not self.inspection:
            return
        index = self.parts_list.GetSelection()
        if not 0 <= index < len(self._records):
            return
        from .core import read_asset
        self._save_model_values()
        kind, part = self._records[index]
        fp = part if kind == 'footprint' else next((f for f in self.inspection.get('footprints', [])
             if f['name'] == str(part.get('footprint', '')).split(':')[-1]), None)
        symbol = part if kind == 'symbol' else next((s for s in self.inspection.get('symbols', [])
             if str(s.get('footprint', '')).split(':')[-1] == part['name']), None)
        if fp:
            self.footprint_preview.set_document(read_asset(self.inspection['source'], fp['path']), name=fp['name'])
            self.current_footprint_name = fp['name']
        else:
            self.current_footprint_name = None
            self.footprint_preview.clear()
        if symbol:
            self.symbol_preview.set_document(read_asset(self.inspection['source'], symbol['path']), name=symbol['name'])
        else:
            self.symbol_preview.clear()
        description = str(part.get('description', ''))[:110]
        prefix = f"{part['name']}   ·   "
        self.localized(self.detail,
                       prefix+(f"{fp.get('pads', 0)} pad   ·   " if fp else '')+description,
                       prefix+(f"{fp.get('pads', 0)} pads   ·   " if fp else '')+description)
        self._load_model_values(fp)

    def _load_model_values(self, footprint, model_index=0):
        self._ignore_changes = True
        models = self.inspection.get('models', []) if self.inspection else []
        source_models = footprint.get('models', []) if footprint else []
        self._current_model_index = max(0, min(model_index, len(source_models)-1))
        slots = [f"{i+1} · {model.get('path', '')}" for i, model in enumerate(source_models)]
        self.model_slot_choice.Set(slots or [self.tr('Yeni model bağlantısı', 'New model association')])
        self.model_slot_choice.SetSelection(self._current_model_index)
        self._model_paths = [None]+[model['path'] for model in models]
        self.model_choice.Set([self.tr('Kaynak model bağlantısını koru', 'Keep source model association')]+[str(model['path']) for model in models])
        values = dict(offset=[0, 0, 0], rotation=[0, 0, 0], scale=[1, 1, 1])
        if footprint:
            if source_models:
                values.update(source_models[self._current_model_index])
            override = self._models.get(footprint['name'], {})
            if 'edits' in override:
                override = next((edit for edit in override['edits'] if edit.get('model_index') == self._current_model_index), {})
            values.update(override)
        selected_path = values.get('path')
        selected = self._model_paths.index(selected_path) if selected_path in self._model_paths else 0
        self.model_choice.SetSelection(selected)
        for key, controls in self.transform_fields.items():
            for control, value in zip(controls, values.get(key, [1, 1, 1] if key == 'scale' else [0, 0, 0])):
                control.SetValue(float(value))
                control.Enable(bool(footprint))
        self.model_choice.Enable(bool(footprint))
        self.model_slot_choice.Enable(bool(footprint))
        self._ignore_changes = False
        self._model_dirty = False
        self._sync_live_preview()

    def _save_model_values(self):
        if self._ignore_changes or not self.current_footprint_name or not self._model_dirty:
            return
        values = {key: [float(control.GetValue()) for control in controls]
                  for key, controls in self.transform_fields.items()}
        index = self.model_choice.GetSelection()
        if index > 0 and index < len(getattr(self, '_model_paths', [])):
            values['path'] = self._model_paths[index]
        footprint = next((f for f in self.inspection.get('footprints', []) if f['name'] == self.current_footprint_name), {})
        if len(footprint.get('models', [])) > 1:
            values['model_index'] = self._current_model_index
            edits = self._models.get(self.current_footprint_name, {}).get('edits', [])
            edits = [edit for edit in edits if edit.get('model_index') != self._current_model_index]+[values]
            self._models[self.current_footprint_name] = {'edits': edits}
        else:
            self._models[self.current_footprint_name] = values

    def _model_slot_changed(self, event):
        index = self.model_slot_choice.GetSelection()
        self._save_model_values()
        footprint = next((f for f in self.inspection.get('footprints', []) if f['name'] == self.current_footprint_name), None)
        self._load_model_values(footprint, index)

    def _model_values_changed(self, event):
        if not self._ignore_changes:
            self._model_dirty = True
            self._save_model_values()
            self._invalidate()
            self._sync_live_preview()
        event.Skip()

    def _model_changed(self, event):
        self._model_dirty = True
        self._save_model_values()
        self._changed(event)
        self._sync_live_preview()

    def _reset_model(self, event):
        name = self.current_footprint_name
        if name:
            existing = self._models.get(name, {})
            if 'edits' in existing:
                edits = [edit for edit in existing['edits'] if edit.get('model_index') != self._current_model_index]
                if edits:
                    self._models[name] = {'edits': edits}
                else:
                    self._models.pop(name, None)
            else:
                self._models.pop(name, None)
            footprint = next((f for f in self.inspection.get('footprints', []) if f['name'] == name), None)
            self._load_model_values(footprint, self._current_model_index)
            self._invalidate()

    def _preview_tab_changed(self, event):
        if event.GetEventObject() is self.preview_tabs:
            self._sync_live_preview()
        event.Skip()

    def _sync_live_preview(self):
        """Geometry is prepared only when its tab is visible; edits then stream live."""
        if self.preview_tabs.GetSelection() != 2:
            return
        if not self.inspection or not self.current_footprint_name:
            self.live_preview.clear()
            return
        self._save_model_values()
        # The preview owns temporary destinations and never needs the import paths.
        options = {'model_overrides': self._models}
        self.live_preview.set_selection(self.inspection, options,
                                        self.current_footprint_name,
                                        selected_model=self._current_model_index)

    def _preview_3d(self, event=None):
        """Compatibility entry for callers that previously opened a separate preview."""
        if self.preview_tabs.GetSelection() == 2:
            self._sync_live_preview()
        else:
            self.preview_tabs.SetSelection(2)

    def current_options(self):
        from .libraries import destination_for, infer_category
        if not self.inspection:
            raise ValueError(self.tr('Kaynak dosyayı önce incele.', 'Inspect the source first.'))
        self._save_model_values()
        category = infer_category(self.inspection)
        base_dir = self.base_dir.GetValue().strip() or None
        name = self.library_name.GetValue().strip() or None
        destination = destination_for(category, name=name, base_dir=base_dir)
        mode = self.target_mode.GetSelection()
        if mode == 1:
            for key, choice, prefix in [('symbols', self.symbol_choice, 'symbol'), ('footprints', self.footprint_choice, 'footprint')]:
                index = choice.GetSelection()
                if 0 <= index < len(self._libraries.get(key, [])):
                    entry = self._libraries[key][index]
                    if entry.get('bundled'):
                        own = destination_for(entry['name'], base_dir=base_dir)
                        destination[prefix+'_nickname'] = own[prefix+'_nickname']
                        destination[prefix+'_library_path'] = own[prefix+'_library_path']
                        if prefix == 'footprint':
                            destination['model_directory'] = own['model_directory']
                    else:
                        if not entry.get('writable'):
                            raise ValueError(self.tr(
                                'Seçilen özel kütüphaneye yazılamıyor. Otomatik kategori veya farklı bir hedef seç: ',
                                'The selected custom library is not writable. Choose automatic category or another destination: ')+entry['name'])
                        destination[prefix+'_nickname'] = entry['name']
                        destination[prefix+'_library_path'] = entry['path']
                        if prefix == 'footprint':
                            destination['model_directory'] = str(Path(entry['path']).with_suffix('.3dshapes'))
        elif mode == 2:
            destination.update({key: field.GetValue().strip() for key, field in self.manual_fields.items()})
        selected = [record for i, record in enumerate(self._records) if self.parts_list.IsChecked(i)]
        destination.update(
            symbol_names=[part['name'] for kind, part in selected if kind == 'symbol'],
            footprint_names=[part['name'] for kind, part in selected if kind == 'footprint'],
            conflict=('rename', 'skip', 'replace')[max(0, self.conflict_choice.GetSelection())],
            source_action='move' if self.source_action.GetSelection() == 1 else 'copy',
            model_overrides=dict(self._models),
        )
        return destination

    def prepare_current_plan(self):
        """Read-only preparation; table changes join the same backend transaction."""
        from .core import build_plan
        from .libraries import register_writes
        options = self.current_options()
        if not options['symbol_names'] and not options['footprint_names']:
            raise ValueError(self.tr('En az bir sembol veya footprint işaretle.', 'Check at least one symbol or footprint.'))
        project_dir = self.project_dir if self.scope_choice.GetSelection() == 1 else None
        options['extra_writes'] = register_writes(
            options['symbol_nickname'] if options['symbol_names'] else None,
            options['symbol_library_path'] if options['symbol_names'] else None,
            options['footprint_nickname'] if options['footprint_names'] else None,
            options['footprint_library_path'] if options['footprint_names'] else None,
            config_dir=self.config_dir, project_dir=project_dir,
        )
        self.plan = build_plan(self.inspection, options)
        return self.plan

    def display_plan(self, event=None):
        if self._busy:
            return None
        try:
            plan = self.prepare_current_plan()
        except Exception as error:
            self._show_error(str(error))
            return None
        self._review_kind = 'plan'
        self._render_plan(plan)
        self.apply_button.Enable(True)
        self.localized(self.status, 'Plan hazır · yolları kontrol edip Kütüphaneye ekle düğmesine bas.',
                       'Plan ready · check the paths, then import to the library.')
        return plan

    def _render_plan(self, plan):
        rows = [self.tr('Aktarılacak dosyalar:', 'Destination files:')]
        for write in plan.get('writes', []):
            rows.append(f"  {write.get('action', 'write')} · {write.get('kind', '')} · {write['path']}")
        for part in plan.get('parts', []):
            final_id = part.get('symbol_id') or part.get('footprint_id') or part.get('symbol_name') or part.get('footprint_name')
            rows.append('  → '+str(final_id))
        if plan.get('warnings'):
            rows += ['', self.tr('Notlar:', 'Notes:'), *plan['warnings']]
        rows += ['', self.tr('Değiştirilen dosyalar yedeklenir. Aktarım öncesinde hedefler yeniden kontrol edilir.',
                              'Changed files are backed up. Destinations are checked again before importing.')]
        if self.source_action.GetSelection() == 1:
            rows.append(self.tr('Kaynak, başarılı aktarımdan sonra ImportedSources klasörüne taşınacak.',
                                'After successful import, the original source will move to ImportedSources.'))
        self.review.SetValue('\n'.join(rows))

    def _render_result(self, result):
        rows = [self.tr('Aktarım tamamlandı.', 'Import complete.')]
        rows += [str(item) for item in result.get('symbol_ids', [])]
        rows += [str(item) for item in result.get('files', [])]
        if result.get('backup_dir'):
            rows += ['', self.tr('Yedek: ', 'Backup: ')+str(result['backup_dir'])]
        if result.get('source_moved_to'):
            rows += [self.tr('Kaynak taşındı: ', 'Original moved to: ')+str(result['source_moved_to'])]
        rows += result.get('warnings', [])
        rows += ['', self.tr('Açık sembol/footprint editörünü yeniden açarak kütüphane listesini yenileyebilirsin.',
                              'Reopen an existing symbol/footprint editor to refresh its library list.')]
        self.review.SetValue('\n'.join(rows))

    def apply_current_plan(self, event=None):
        if self._busy:
            return
        if self.plan is None:
            self.display_plan()
            return
        from .core import apply_plan
        plan = self.plan

        def finish(result):
            self.result, self.plan = result, None
            self.apply_button.Enable(False)
            self._review_kind = 'result'
            self._render_result(result)
            self.localized(self.status, 'Tamamlandı · kaynak ve hedef bilgileri aşağıda.', 'Complete · source and destination details are shown below.')
            self._save_preferences()
            self._load_library_choices()

        self._run_background(lambda: apply_plan(plan), finish, self.tr('Dosyalar aktarılıyor ve kütüphaneler kaydediliyor…',
                                                                    'Importing files and registering libraries…'))

    def _show_error(self, message):
        self.localized(self.status, 'İşlem tamamlanamadı · ayrıntıya bak.', 'The operation could not complete · see details.')
        self._review_kind = 'error'
        self.review.SetValue(str(message))
        wx.MessageBox(str(message), 'Library Importer', wx.OK | wx.ICON_ERROR, self)

    def _save_preferences(self):
        try:
            from .settings import save_settings
            save_settings(dict(language=self.language, last_source=self.source_path.GetValue(),
                               library_name=self.library_name.GetValue(), base_dir=self.base_dir.GetValue()))
        except Exception:
            pass

    def _on_close(self, event):
        if self._busy:
            self.localized(self.status, 'Devam eden aktarımın bitmesini bekle.', 'Wait for the current operation to finish.')
            event.Veto()
            return
        self._save_preferences()
        self.live_preview.dispose()
        event.Skip()
