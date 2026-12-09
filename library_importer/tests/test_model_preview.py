"""Exercise the real embedded renderer with a tiny synthetic GLB mesh."""
import json
from pathlib import Path
import struct
import tempfile
import unittest

import wx
import wx.html2

from library_importer.model_preview import PreviewFrame


def triangle_glb():
    binary=struct.pack('<9f3H',-1,0,0,1,0,0,0,1,0,0,1,2)
    binary+=b'\0'*((-len(binary))%4)
    scene={'asset':{'version':'2.0'},'scene':0,'scenes':[{'nodes':[0]}],
           'nodes':[{'mesh':0}],'meshes':[{'primitives':[{'attributes':{'POSITION':0},'indices':1}]}],
           'buffers':[{'byteLength':len(binary)}],
           'bufferViews':[{'buffer':0,'byteOffset':0,'byteLength':36},
                          {'buffer':0,'byteOffset':36,'byteLength':6}],
           'accessors':[{'bufferView':0,'componentType':5126,'count':3,'type':'VEC3'},
                        {'bufferView':1,'componentType':5123,'count':3,'type':'SCALAR'}]}
    data=json.dumps(scene).encode();data+=b' '*((-len(data))%4)
    return struct.pack('<III',0x46546c67,2,28+len(data)+len(binary))+struct.pack('<II',len(data),0x4e4f534a)+data+struct.pack('<II',len(binary),0x004e4942)+binary


class ModelPreviewTests(unittest.TestCase):
    def test_real_preview_window_constructs_and_renders_embedded_geometry(self):
        if not wx.html2.WebView.IsBackendAvailable(wx.html2.WebViewBackendEdge):
            self.skipTest('Optional Edge WebView2 is unavailable; native KiCad fallback remains available.')
        app=wx.GetApp() or wx.App(False)
        frame=PreviewFrame(None,'Synthetic triangle',Path(tempfile.gettempdir())/'Synthetic.kicad_pcb',triangle_glb())
        loop=wx.GUIEventLoop()
        state=[]
        def loaded(event):
            ok,value=frame.web.RunScript("JSON.stringify({ready:window.libraryPreviewReady,error:window.libraryPreviewError})")
            if ok:
                state.append(json.loads(value))
                wx.CallAfter(loop.Exit)
        frame.web.Bind(wx.html2.EVT_WEBVIEW_LOADED,loaded)
        guard=wx.CallLater(10000,loop.Exit)
        try:
            frame.Show()
            with wx.EventLoopActivator(loop):
                loop.Run()
            self.assertTrue(state,'The embedded page must finish loading.')
            self.assertEqual(state[-1],{'ready':True},'The real GLB/WebGL renderer must render without JavaScript errors.')
        finally:
            guard.Stop()
            frame.Destroy()
            wx.Yield()


if __name__=='__main__':unittest.main()
