"""Triangulate the rectangular preview PCB with its actual drilled openings.

KiCad's native GLB exporter can leave a planar cap over the second of two
identical holes. Keep the native models, pads and mask, and rebuild only the
dielectric coupon from KiCad's own effective drill polygons.
"""
from __future__ import annotations

import json
import math
import struct


MAX_HOLES = 2000
MAX_PIECES = 100000
MAX_VERTICES = 1500000
EPS = 1e-10


def _area(points):
    return sum(a[0]*b[1]-b[0]*a[1] for a, b in zip(points, points[1:]+points[:1]))/2


def _clean(points):
    result = []
    for point in points:
        value = (float(point[0]), float(point[1]))
        if not result or math.dist(value, result[-1]) > EPS:
            result.append(value)
    if len(result)>1 and math.dist(result[0], result[-1]) <= EPS:
        result.pop()
    return result if len(result)>=3 and abs(_area(result))>EPS*EPS else []


def _ccw(points):
    points = _clean(points)
    return points if _area(points)>=0 else points[::-1]


def _split(points, a, b):
    """Split a convex polygon by a directed line; return left and right pieces."""
    left, right = [], []
    def distance(p):
        return (b[0]-a[0])*(p[1]-a[1])-(b[1]-a[1])*(p[0]-a[0])
    previous = points[-1]
    d_previous = distance(previous)
    for current in points:
        d_current = distance(current)
        if (d_previous>0 and d_current<0) or (d_previous<0 and d_current>0):
            fraction = d_previous/(d_previous-d_current)
            intersection = tuple(previous[i]+fraction*(current[i]-previous[i]) for i in range(2))
            left.append(intersection)
            right.append(intersection)
        if d_current>=0:
            left.append(current)
        if d_current<=0:
            right.append(current)
        previous, d_previous = current, d_current
    return _clean(left), _clean(right)


def _bounds(points):
    return min(p[0] for p in points), min(p[1] for p in points), max(p[0] for p in points), max(p[1] for p in points)


def _subtract_convex(polygon, hole):
    p, h = _bounds(polygon), _bounds(hole)
    if p[2]<=h[0] or h[2]<=p[0] or p[3]<=h[1] or h[3]<=p[1]:
        return [polygon]
    remaining, outside = polygon, []
    for a, b in zip(hole, hole[1:]+hole[:1]):
        remaining, part = _split(remaining, a, b)
        if part:
            outside.append(part)
        if not remaining:
            break
    return outside


def _mul(a, b):
    return [sum(a[k*4+r]*b[c*4+k] for k in range(4)) for c in range(4) for r in range(4)]


def _matrix(node):
    if 'matrix' in node:
        return list(node['matrix'])
    x,y,z,w = node.get('rotation', [0,0,0,1])
    sx,sy,sz = node.get('scale', [1,1,1])
    return [(1-2*y*y-2*z*z)*sx,(2*x*y+2*z*w)*sx,(2*x*z-2*y*w)*sx,0,
            (2*x*y-2*z*w)*sy,(1-2*x*x-2*z*z)*sy,(2*y*z+2*x*w)*sy,0,
            (2*x*z+2*y*w)*sz,(2*y*z-2*x*w)*sz,(1-2*x*x-2*y*y)*sz,0,
            *node.get('translation',[0,0,0]),1]


def _point(matrix, xyz):
    return tuple(sum(matrix[col*4+row]*xyz[col] for col in range(3))+matrix[12+row] for row in range(3))


def _inverse_affine(matrix):
    a,b,c = [matrix[i:i+3] for i in (0,4,8)]
    def cross(u,v):
        return [u[1]*v[2]-u[2]*v[1],u[2]*v[0]-u[0]*v[2],u[0]*v[1]-u[1]*v[0]]
    first,second,third = cross(b,c),cross(c,a),cross(a,b)
    determinant = sum(a[i]*first[i] for i in range(3))
    if not math.isfinite(determinant) or abs(determinant)<1e-20:
        raise ValueError('The native PCB has a singular placement transform.')
    rows = [[value/determinant for value in row] for row in (first,second,third)]
    result = [rows[row][col] if col<3 and row<3 else int(col==row)
              for col in range(4) for row in range(4)]
    for row in range(3):
        result[12+row] = -sum(rows[row][col]*matrix[12+col] for col in range(3))
    return result


def _glb(data):
    if len(data)<20 or struct.unpack_from('<III', data)!=(0x46546c67,2,len(data)):
        raise ValueError('Invalid native GLB data.')
    chunks = []
    offset = 12
    while offset<len(data):
        size,kind = struct.unpack_from('<II',data,offset)
        if offset+8+size>len(data):
            raise ValueError('Truncated native GLB chunk.')
        chunks.append((kind,data[offset+8:offset+8+size]))
        offset += 8+size
    document = json.loads(next(value for kind,value in chunks if kind==0x4e4f534a))
    binary = bytearray(next(value for kind,value in chunks if kind==0x004e4942))
    return document,binary,[(kind,value) for kind,value in chunks if kind not in (0x4e4f534a,0x004e4942)]


def _positions(document, binary, index):
    item = document['accessors'][index]
    view = document['bufferViews'][item['bufferView']]
    if item['componentType']!=5126 or item['type']!='VEC3' or view.get('buffer',0)!=0:
        raise ValueError('Unsupported native PCB positions.')
    start = view.get('byteOffset',0)+item.get('byteOffset',0)
    stride = view.get('byteStride',12)
    return [struct.unpack_from('<3f',binary,start+i*stride) for i in range(item['count'])]


def _native_polygons(board, bounds_mm):
    import pcbnew
    left,top,right,bottom = bounds_mm
    outer = [(left,top),(right,top),(right,bottom),(left,bottom)]
    solid = pcbnew.SHAPE_POLY_SET()
    solid.NewOutline()
    for x,y in outer:
        solid.Append(pcbnew.FromMM(x),pcbnew.FromMM(y))
    union = pcbnew.SHAPE_POLY_SET()
    holes = []
    plating = board.GetDesignSettings().GetHolePlatingThickness()
    for footprint in board.GetFootprints():
        for pad in footprint.Pads():
            # KiCad calls an oval slot "routed", so HasDrilledHole() excludes
            # it even though it has a real opening through the board.
            drill = pad.GetDrillSize()
            if drill.x<=0 or drill.y<=0:
                continue
            if len(holes)>=MAX_HOLES:
                raise ValueError('The preview contains too many drilled holes.')
            polygon = pcbnew.SHAPE_POLY_SET()
            # The dielectric opening surrounds the plated barrel. Its inner
            # channel remains the specified drill size in the untouched copper.
            clearance = plating if pad.GetAttribute()==pcbnew.PAD_ATTRIB_PTH else 0
            if not pad.TransformHoleToPolygon(polygon,clearance,pcbnew.FromMM(.001),pcbnew.ERROR_INSIDE):
                continue
            for index in range(polygon.OutlineCount()):
                chain = polygon.COutline(index)
                points = _ccw([(pcbnew.ToMM(chain.CPoint(i).x),pcbnew.ToMM(chain.CPoint(i).y))
                               for i in range(chain.PointCount())])
                if points:
                    # Effective drilled pad shapes are circles or capsules.
                    if any((b[0]-a[0])*(c[1]-b[1])-(b[1]-a[1])*(c[0]-b[0]) < -EPS
                           for a,b,c in zip(points,points[1:]+points[:1],points[2:]+points[:2])):
                        raise ValueError('The native drill contour is not convex.')
                    holes.append(points)
            union.BooleanAdd(polygon)
    if holes:
        solid.BooleanSubtract(union)
    contours = []
    for index in range(solid.OutlineCount()):
        for chain,is_hole in [(solid.COutline(index),False)]+[
                (solid.CHole(index,hole),True) for hole in range(solid.HoleCount(index))]:
            points = _ccw([(pcbnew.ToMM(chain.CPoint(i).x),pcbnew.ToMM(chain.CPoint(i).y))
                           for i in range(chain.PointCount())])
            if points:
                contours.append((points,is_hole))
    return outer,holes,contours


def repair_board_body(data, board, bounds_mm):
    """Return a GLB with only its dielectric body rebuilt around real pad holes."""
    document,binary,extra = _glb(data)
    body_indices = [i for i,mesh in enumerate(document.get('meshes',[]))
                    if mesh.get('name','').endswith('_PCB')]
    if len(body_indices)!=1:
        raise ValueError('The preview must contain one native PCB body.')
    body_index = body_indices[0]
    placements = []
    identity = [1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1]
    def visit(index,parent):
        node = document['nodes'][index]
        world = _mul(parent,_matrix(node))
        if node.get('mesh')==body_index:
            placements.append(world)
        for child in node.get('children',[]):
            visit(child,world)
    for index in document['scenes'][document.get('scene',0)]['nodes']:
        visit(index,identity)
    if len(placements)!=1:
        raise ValueError('The native PCB body placement is ambiguous.')
    placement = placements[0]
    inverse = _inverse_affine(placement)
    mesh = document['meshes'][body_index]
    heights = [ _point(placement,point)[1] for primitive in mesh['primitives']
                for point in _positions(document,binary,primitive['attributes']['POSITION']) ]
    bottom,top = min(heights),max(heights)
    if not all(math.isfinite(value) for value in (bottom,top)) or top<=bottom:
        raise ValueError('The native PCB body has no physical thickness.')
    outer,holes,contours = _native_polygons(board,bounds_mm)
    pieces = [outer]
    for hole in holes:
        next_pieces = []
        for polygon in pieces:
            next_pieces.extend(_subtract_convex(polygon,hole))
            if len(next_pieces)>MAX_PIECES:
                raise ValueError('The preview PCB surface is too complex.')
        pieces = next_pieces
    if not pieces:
        raise ValueError('The drilled openings remove the entire preview PCB.')
    positions,normals = [],[]
    def vertex(world,normal):
        if len(positions)//3>=MAX_VERTICES:
            raise ValueError('The preview PCB mesh is too large.')
        positions.extend(_point(inverse,world))
        # M^T maps world normals back to the preserved mesh-local coordinates.
        local = [sum(placement[column*4+row]*normal[row] for row in range(3)) for column in range(3)]
        length = math.sqrt(sum(value*value for value in local)) or 1
        normals.extend(value/length for value in local)
    def point(xy,height):
        return (xy[0]/1000,height,xy[1]/1000)
    for polygon in pieces:
        for i in range(1,len(polygon)-1):
            a,b,c = polygon[0],polygon[i],polygon[i+1]
            for xy in (a,c,b):
                vertex(point(xy,top),(0,1,0))
            for xy in (a,b,c):
                vertex(point(xy,bottom),(0,-1,0))
    for contour,is_hole in contours:
        for a,b in zip(contour,contour[1:]+contour[:1]):
            dx,dz = b[0]-a[0],b[1]-a[1]
            length = math.hypot(dx,dz)
            if length<=EPS:
                continue
            direction = -1 if is_hole else 1
            normal = (direction*dz/length,0,-direction*dx/length)
            corners = [point(a,bottom),point(b,bottom),point(b,top),point(a,top)]
            order = (0,1,2,0,2,3) if is_hole else (0,2,1,0,3,2)
            for index in order:
                vertex(corners[index],normal)
    def append_accessor(values):
        binary.extend(b'\0'*(-len(binary)%4))
        start = len(binary)
        binary.extend(struct.pack('<'+'f'*len(values),*values))
        view = len(document['bufferViews'])
        document['bufferViews'].append(dict(buffer=0,byteOffset=start,byteLength=len(values)*4,target=34962))
        index = len(document['accessors'])
        document['accessors'].append(dict(bufferView=view,componentType=5126,count=len(values)//3,type='VEC3',
                                         min=[min(values[axis::3]) for axis in range(3)],
                                         max=[max(values[axis::3]) for axis in range(3)]))
        return index
    primitive = dict(attributes={'POSITION':append_accessor(positions),'NORMAL':append_accessor(normals)},mode=4)
    if 'material' in mesh['primitives'][0]:
        primitive['material'] = mesh['primitives'][0]['material']
    mesh['primitives'] = [primitive]
    document['buffers'][0]['byteLength'] = len(binary)
    text = json.dumps(document,separators=(',',':'),allow_nan=False).encode('utf-8')
    text += b' '*(-len(text)%4)
    binary.extend(b'\0'*(-len(binary)%4))
    chunks = [(0x4e4f534a,text),(0x004e4942,bytes(binary)),*extra]
    payload = b''.join(struct.pack('<II',len(value),kind)+value for kind,value in chunks)
    return struct.pack('<III',0x46546c67,2,12+len(payload))+payload
