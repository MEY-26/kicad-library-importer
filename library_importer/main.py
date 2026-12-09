"""Standalone entry point using KiCad's bundled Python."""
from __future__ import annotations

import argparse
import os


def main():
    os.environ['LIBRARY_IMPORTER_HEADLESS'] = '1'
    parser = argparse.ArgumentParser(description='Import downloaded KiCad libraries locally.')
    parser.add_argument('source', nargs='?', default='')
    parser.add_argument('--config-dir')
    parser.add_argument('--project-dir')
    args = parser.parse_args()
    import wx
    from .gui import MainFrame
    from .model_preview import show_preview
    app = wx.App(False)
    frame = MainFrame(initial_source=args.source, config_dir=args.config_dir, project_dir=args.project_dir)
    frame.on_preview_3d = show_preview
    frame.Show()
    app.MainLoop()


if __name__ == '__main__':
    main()
