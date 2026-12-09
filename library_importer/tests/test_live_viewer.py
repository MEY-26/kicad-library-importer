"""Render synthetic, independently editable meshes in the real offline WebView."""
import base64
import json
from pathlib import Path
import struct
import unittest

import wx
import wx.html2


def grouped_glb():
    """One fixed pad and two model slots, sharing the same triangle geometry."""
    binary = struct.pack('<9f3H', 0,0,0, 1,0,0, 0,1,0, 0,1,2)
    binary += b'\0' * (-len(binary) % 4)
    data = {
        'asset': {'version': '2.0'}, 'scene': 0,
        'scenes': [{'nodes': [0,1,3]}],
        'nodes': [
            {'mesh': 0, 'translation': [-3,0,0], 'name': 'Fixed pad'},
            {'children': [2], 'translation': [10,0,0], 'name': 'MODEL_0'},
            {'mesh': 0},
            {'mesh': 0, 'translation': [20,0,0], 'name': 'MODEL_1'},
        ],
        'meshes': [{'primitives': [{'attributes': {'POSITION': 0}, 'indices': 1}]}],
        'buffers': [{'byteLength': len(binary)}],
        'bufferViews': [
            {'buffer': 0, 'byteOffset': 0, 'byteLength': 36},
            {'buffer': 0, 'byteOffset': 36, 'byteLength': 6},
        ],
        'accessors': [
            {'bufferView': 0, 'componentType': 5126, 'count': 3, 'type': 'VEC3'},
            {'bufferView': 1, 'componentType': 5123, 'count': 3, 'type': 'SCALAR'},
        ],
    }
    text = json.dumps(data).encode()
    text += b' ' * (-len(text) % 4)
    return (struct.pack('<III', 0x46546c67, 2, 28+len(text)+len(binary)) +
            struct.pack('<II', len(text), 0x4e4f534a) + text +
            struct.pack('<II', len(binary), 0x004e4942) + binary)


class LiveViewerTests(unittest.TestCase):
    def setUp(self):
        if not wx.html2.WebView.IsBackendAvailable(wx.html2.WebViewBackendEdge):
            self.skipTest('Edge WebView2 is unavailable.')
        self.app = wx.GetApp() or wx.App(False)
        self.frame = wx.Frame(None, size=(640,480))
        self.web = wx.html2.WebView.New(self.frame, backend=wx.html2.WebViewBackendEdge)
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self.web, 1, wx.EXPAND)
        self.frame.SetSizer(sizer)
        html = (Path(__file__).parents[1]/'viewer.html').read_text(encoding='utf-8')
        config = {'models': [{'index': 0, 'node_name': 'MODEL_0'},
                             {'index': 1, 'node_name': 'MODEL_1'}]}
        html = html.replace('__GLB_BASE64__', base64.b64encode(grouped_glb()).decode('ascii'))
        html = html.replace('__SCENE_CONFIG__', json.dumps(config))
        loop = wx.GUIEventLoop()
        self.loaded = False
        def loaded(event):
            self.loaded = True
            wx.CallAfter(loop.Exit)
        self.web.Bind(wx.html2.EVT_WEBVIEW_LOADED, loaded)
        self.web.SetPage(html, 'about:blank')
        self.frame.Show()
        guard = wx.CallLater(10000, loop.Exit)
        try:
            with wx.EventLoopActivator(loop):
                loop.Run()
        finally:
            guard.Stop()
        self.assertTrue(self.loaded, 'The embedded page must load.')
        self.assertEqual(self.script('({ready:window.libraryPreviewReady,error:window.libraryPreviewError})'),
                         {'ready': True})

    def tearDown(self):
        if hasattr(self, 'frame'):
            self.frame.Destroy()
            wx.Yield()

    def script(self, expression):
        # Synchronous WebView2 evaluation needs an active native event loop.
        loop = wx.GUIEventLoop()
        result = []
        def evaluate():
            result.append(self.web.RunScript('JSON.stringify('+expression+')'))
            wx.CallAfter(loop.Exit)
        wx.CallAfter(evaluate)
        with wx.EventLoopActivator(loop):
            loop.Run()
        success, value = result[0]
        self.assertTrue(success, value)
        return json.loads(value)

    def test_live_model_transform_preserves_other_model_fixed_pad_and_camera(self):
        before = self.script('window.libraryPreview.inspect()')
        self.assertEqual(before['triangles'], 3)
        self.assertEqual(before['staticBounds'], {'min': [-3,0,0], 'max': [-2,1,0]})
        # Scale each local axis differently, turn 90 degrees around Z, then move.
        matrix = [0,2,0,0, -3,0,0,0, 0,0,4,0, 5,0,0,1]
        after = self.script('window.libraryPreview.setTransforms('+json.dumps({
            'matrices': {'0': matrix}, 'selected': 0})+')')
        self.assertEqual(after['models']['0']['bounds'], {'min': [2,20,0], 'max': [5,22,0]})
        self.assertEqual(after['models']['1'], before['models']['1'])
        self.assertEqual(after['staticBounds'], before['staticBounds'])
        self.assertEqual(after['camera'], before['camera'])
        self.assertEqual(after['draws'], before['draws'])
        self.assertEqual(after['selected'], '0')
        expected_normals = [0,.5,0, -1/3,0,0, 0,0,.25]
        for actual, expected in zip(after['models']['0']['normalMatrix'], expected_normals):
            self.assertAlmostEqual(actual, expected)
        fitted = self.script('window.libraryPreview.setTransforms({fit:true})')
        self.assertNotEqual(fitted['camera']['center'], before['camera']['center'])

    def test_invalid_transform_batch_is_rejected_without_partial_updates(self):
        before = self.script('window.libraryPreview.inspect()')
        valid = [1,0,0,0, 0,1,0,0, 0,0,1,0, 100,0,0,1]
        invalid = [0]*16
        result = self.script('(()=>{try {window.libraryPreview.setTransforms('+json.dumps({
            'matrices': {'0': valid, '1': invalid}})+');return {accepted:true};}'
            'catch(error){return {error:error.message,state:window.libraryPreview.inspect()};}})()')
        self.assertIn('error', result)
        self.assertEqual(result['state'], before)

    def test_help_and_errors_remain_outside_the_model_canvas(self):
        def layout():
            return self.script('(()=>{const rectangle=id=>{const r=document.getElementById(id)'
                               '.getBoundingClientRect();return {top:r.top,bottom:r.bottom,height:r.height};};'
                               'return {canvas:rectangle("view"),hint:rectangle("hint"),'
                               'error:rectangle("error"),statusHidden:'
                               'getComputedStyle(document.getElementById("status")).display==="none",'
                               'viewportHeight:innerHeight};})()')
        first = layout()
        self.assertTrue(first['statusHidden'], 'Mesh statistics must not cover the component.')
        self.assertGreater(first['canvas']['height'], 150)
        self.assertGreater(first['hint']['height'], 0)
        self.assertLessEqual(first['canvas']['bottom'], first['hint']['top'])
        self.assertLessEqual(first['hint']['bottom'], first['viewportHeight'])
        self.assertEqual(first['error']['height'], 0)
        # A long translated hint must grow below the canvas, never over it.
        self.script('document.getElementById("hint").textContent='+json.dumps('Long translated hint. '*18))
        wrapped = layout()
        self.assertGreater(wrapped['hint']['height'], first['hint']['height'])
        self.assertLessEqual(wrapped['canvas']['bottom'], wrapped['hint']['top'])
        self.script('document.getElementById("error").textContent="Preview unavailable"')
        failed = layout()
        self.assertGreater(failed['error']['height'], 0)
        self.assertLessEqual(failed['canvas']['bottom'], failed['hint']['top'])
        self.assertLessEqual(failed['hint']['bottom'], failed['error']['top'])
        self.assertLessEqual(failed['error']['bottom'], failed['viewportHeight'])


if __name__ == '__main__':
    unittest.main()
