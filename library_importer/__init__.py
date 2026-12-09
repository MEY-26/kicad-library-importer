"""Library Importer: local third-party KiCad library installation."""
import os
import sys

__version__ = '0.1.5'

if os.environ.get('LIBRARY_IMPORTER_HEADLESS') != '1' and 'pcbnew' in sys.modules:
    try:
        import wx
        if wx.GetApp() is not None:
            from .plugin import register_plugin
            register_plugin()
    except ImportError:
        pass
