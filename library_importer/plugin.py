"""KiCad PCB Editor toolbar entry; never edits the open board."""
from pathlib import Path
import pcbnew
import wx

_plugin = None
_frame = None


class LibraryImporterPlugin(pcbnew.ActionPlugin):
    def defaults(self):
        self.name = 'Library Importer'
        self.category = 'Library management'
        self.description = 'Import local symbol, footprint and 3D model downloads'
        self.show_toolbar_button = True
        self.icon_file_name = str(Path(__file__).with_name('toolbar-24.png'))

    def Run(self):
        global _frame
        if _frame is not None:
            try:
                if not _frame.IsBeingDeleted():
                    _frame.Show()
                    _frame.Raise()
                    return
            except RuntimeError:
                pass
        from .gui import MainFrame
        from .model_preview import show_preview
        board = pcbnew.GetBoard()
        filename = board.GetFileName() if board else ''
        _frame = MainFrame(project_dir=str(Path(filename).parent) if filename else None)
        _frame.on_preview_3d = show_preview
        _frame.Show()


def register_plugin():
    global _plugin
    if _plugin is None:
        _plugin = LibraryImporterPlugin()
        _plugin.register()
