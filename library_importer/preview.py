"""Read-only, locally drawn 2D previews of the actual imported KiCad data."""
from __future__ import annotations

import math
import wx


def _children(node, key):
    return [item for item in node if isinstance(item, list) and item and item[0] == key]


def _child(node, key, default=None):
    return next(iter(_children(node, key)), default)


def _point(node, key, default=(0.0, 0.0)):
    item = _child(node, key)
    try:
        return float(item[1]), float(item[2])
    except (TypeError, ValueError, IndexError):
        return default


def _angle(node, key='at'):
    item = _child(node, key)
    try:
        return float(item[3])
    except (TypeError, ValueError, IndexError):
        return 0.0


def _hidden(node):
    if 'hide' in node:
        return True
    effects = _child(node, 'effects', [])
    return 'hide' in effects or _child(effects, 'hide', [None, 'no'])[1:] == ['yes']


def geometry(data, kind='footprint', name=None):
    """Return display primitives without changing the source tree or pin data."""
    from .sexpr import parse
    root = parse(data.decode('utf-8-sig') if isinstance(data, bytes) else data)
    if kind == 'symbol':
        symbols = _children(root, 'symbol')
        root = next((s for s in symbols if len(s) > 1 and s[1] == name),
                    symbols[0] if symbols else root)
    primitives, points = [], []

    def add(shape, coords, **kwargs):
        primitives.append(dict(shape=shape, points=coords, **kwargs))
        points.extend(coords)

    def visit(node):
        for item in node:
            if not isinstance(item, list) or not item:
                continue
            tag = str(item[0])
            if tag == 'symbol':
                visit(item)
            elif tag in ('fp_line', 'polyline'):
                if tag == 'fp_line':
                    coords = [_point(item, 'start'), _point(item, 'end')]
                else:
                    coords = [(float(p[1]), float(p[2])) for p in _children(_child(item, 'pts', []), 'xy')]
                if coords:
                    add('line', coords)
            elif tag in ('fp_rect', 'rectangle'):
                a, b = _point(item, 'start'), _point(item, 'end')
                add('line', [a, (b[0], a[1]), b, (a[0], b[1]), a])
            elif tag in ('fp_circle', 'circle'):
                c, end = _point(item, 'center'), _point(item, 'end')
                r = math.dist(c, end)
                add('circle', [(c[0]-r, c[1]-r), (c[0]+r, c[1]+r)])
            elif tag in ('fp_arc', 'arc'):
                # A sampled display-only arc; file geometry stays untouched.
                a, b = _point(item, 'start'), _point(item, 'end')
                mid = _child(item, 'mid')
                if mid:
                    add('line', [a, _point(item, 'mid'), b])
                else:
                    sweep = _child(item, 'angle', [None, 0])
                    r, initial = math.dist(a, b), math.atan2(b[1]-a[1], b[0]-a[0])
                    coords = [(a[0]+r*math.cos(initial+math.radians(float(sweep[1]))*i/32),
                               a[1]+r*math.sin(initial+math.radians(float(sweep[1]))*i/32)) for i in range(33)]
                    add('line', coords)
            elif tag == 'pad' and len(item) > 3:
                c, size = _point(item, 'at'), _point(item, 'size', (1, 1))
                drill = _child(item, 'drill')
                drill_size = 0.0
                if drill:
                    for atom in drill[1:]:
                        try:
                            drill_size = float(atom)
                            break
                        except (ValueError, TypeError):
                            pass
                theta = math.radians(_angle(item))
                corners = []
                for x, y in ((-size[0]/2, -size[1]/2), (size[0]/2, -size[1]/2),
                             (size[0]/2, size[1]/2), (-size[0]/2, size[1]/2)):
                    corners.append((c[0]+x*math.cos(theta)-y*math.sin(theta),
                                    c[1]+x*math.sin(theta)+y*math.cos(theta)))
                add('pad', corners, center=c, size=size, padshape=str(item[3]),
                    number=str(item[1]), angle=_angle(item), drill=drill_size)
            elif tag == 'pin':
                a, angle = _point(item, 'at'), math.radians(_angle(item))
                length = float(_child(item, 'length', [None, 2.54])[1])
                b = (a[0]+length*math.cos(angle), a[1]+length*math.sin(angle))
                pin_name = str(_child(item, 'name', [None, ''])[1])
                number = str(_child(item, 'number', [None, ''])[1])
                add('pin', [a, b], name=pin_name, number=number)
            elif tag == 'property' and len(item) > 2 and item[1] in ('Reference', 'Value') and not _hidden(item):
                add('text', [_point(item, 'at')], text=str(item[2]))
            elif tag == 'fp_text' and len(item) > 2 and item[1] == 'reference' and not _hidden(item):
                # Reference placeholder is already visible in the detail strip.
                pass

    visit(root)
    if not points:
        bounds = (-5.0, -5.0, 5.0, 5.0)
    else:
        xs, ys = zip(*points)
        bounds = min(xs), min(ys), max(xs), max(ys)
    return primitives, bounds


class PreviewPanel(wx.Panel):
    """A predictable 2D canvas; it never impersonates a rendered 3D model."""
    def __init__(self, parent, kind='footprint', language='tr'):
        super().__init__(parent)
        self.kind, self.title = kind, ''
        self.language = language
        self.primitives, self.bounds = [], (-5, -5, 5, 5)
        self._message_kind, self._message_detail = 'select', ''
        self._translate_message()
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.SetMinSize((260, 180))
        self.Bind(wx.EVT_PAINT, self._paint)
        self.Bind(wx.EVT_SIZE, lambda event: (self.Refresh(), event.Skip()))

    def _translate_message(self):
        messages = {
            'select': ('Önizlemek için bir parça seç', 'Select a part to preview'),
            'empty': ('Görüntülenecek 2B şekil bulunamadı', 'No 2D graphics to display'),
            'clear': ('Önizleme yok', 'No preview'),
            'error': ('Önizleme açılamadı: ', 'Preview unavailable: '),
            'document': ('', ''),
        }
        if self._message_kind == 'custom':
            self.message = self._message_detail
        else:
            self.message = messages[self._message_kind][1 if self.language == 'en' else 0]
            if self._message_kind == 'error':
                self.message += self._message_detail

    def set_language(self, language):
        self.language = language
        self._translate_message()
        self.Refresh()

    def set_document(self, data, kind=None, name=None):
        self.kind = kind or self.kind
        self.title = name or ''
        try:
            self.primitives, self.bounds = geometry(data, self.kind, name)
            self._message_kind = 'document' if self.primitives else 'empty'
            self._message_detail = ''
        except Exception as error:
            self.primitives = []
            self._message_kind, self._message_detail = 'error', str(error)
        self._translate_message()
        self.Refresh()

    def clear(self, message=None):
        self.primitives, self.title = [], ''
        self._message_kind = 'clear' if message is None else 'custom'
        self._message_detail = message or ''
        self._translate_message()
        self.Refresh()

    def _paint(self, event):
        dc = wx.AutoBufferedPaintDC(self)
        width, height = self.GetClientSize()
        dc.SetBackground(wx.Brush('#172b3c'))
        dc.Clear()
        dc.SetTextForeground('#d6e7ee')
        dc.SetFont(wx.Font(wx.FontInfo(9)))
        if not self.primitives:
            dc.DrawLabel(self.message, wx.Rect(15, 15, max(1, width-30), max(1, height-30)), wx.ALIGN_CENTER)
            return
        x0, y0, x1, y1 = self.bounds
        scale = min(max(1, width-110)/max(2, x1-x0), max(1, height-100)/max(2, y1-y0))
        cx, cy = (x0+x1)/2, (y0+y1)/2
        sign = -1 if self.kind == 'symbol' else 1

        def xy(p):
            return (round(width/2+(p[0]-cx)*scale), round(height/2+sign*(p[1]-cy)*scale))

        dc.SetPen(wx.Pen('#274253'))
        dc.DrawLine(width//2, 25, width//2, height-25)
        dc.DrawLine(25, height//2, width-25, height//2)
        gc = wx.GraphicsContext.Create(dc)
        if not gc:
            return
        for primitive in self.primitives:
            pts = [xy(p) for p in primitive['points']]
            shape = primitive['shape']
            if shape in ('line', 'pin'):
                gc.SetPen(wx.Pen('#75d9d1' if self.kind == 'footprint' else '#e0bf77', 2))
                path = gc.CreatePath()
                path.MoveToPoint(*pts[0])
                for p in pts[1:]:
                    path.AddLineToPoint(*p)
                gc.StrokePath(path)
                if shape == 'pin':
                    a, b = pts
                    dc.SetTextForeground('#ffffff')
                    label = primitive['number']
                    name = primitive['name']
                    dc.DrawText(label, (a[0]+b[0])//2-dc.GetTextExtent(label).width//2,
                                (a[1]+b[1])//2-17)
                    if abs(b[0]-a[0]) >= abs(b[1]-a[1]):
                        label_x = b[0]+7 if b[0] >= a[0] else b[0]-7-dc.GetTextExtent(name).width
                        dc.DrawText(name, label_x, b[1]-7)
                    else:
                        dc.DrawText(name, b[0]+7, b[1]-7)
            elif shape == 'circle':
                gc.SetPen(wx.Pen('#75d9d1', 2))
                gc.SetBrush(wx.Brush('#172b3c'))
                gc.DrawEllipse(min(pts[0][0], pts[1][0]), min(pts[0][1], pts[1][1]),
                               abs(pts[1][0]-pts[0][0]), abs(pts[1][1]-pts[0][1]))
            elif shape == 'pad':
                gc.SetPen(wx.Pen('#ffe2a0', 1))
                gc.SetBrush(wx.Brush('#c99952' if not primitive['drill'] else '#a5c2ad'))
                if primitive['padshape'] == 'circle':
                    center = xy(primitive['center'])
                    sx, sy = primitive['size']
                    gc.DrawEllipse(center[0]-sx*scale/2, center[1]-sy*scale/2, sx*scale, sy*scale)
                else:
                    path = gc.CreatePath()
                    path.MoveToPoint(*pts[0])
                    for point in pts[1:]:
                        path.AddLineToPoint(*point)
                    path.CloseSubpath()
                    gc.DrawPath(path)
                center = xy(primitive['center'])
                if primitive['drill']:
                    radius = primitive['drill']*scale/2
                    gc.SetBrush(wx.Brush('#172b3c'))
                    gc.DrawEllipse(center[0]-radius, center[1]-radius, radius*2, radius*2)
                text = primitive['number']
                dc.SetTextForeground('#ffffff')
                tw, th = dc.GetTextExtent(text)
                dc.DrawText(text, center[0]-tw//2, center[1]-th//2)
            elif shape == 'text':
                dc.SetTextForeground('#ffffff')
                dc.DrawText(primitive['text'], *pts[0])
        dc.SetTextForeground('#a6c0cc')
        dc.DrawText(self.title, 12, 10)
        dc.DrawText(f'{x1-x0:.2f} × {y1-y0:.2f} mm', 12, max(12, height-25))
