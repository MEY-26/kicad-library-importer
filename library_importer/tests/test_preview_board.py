"""Inspect real GLB triangles to verify the small PCB and drilled openings."""
import json
from pathlib import Path
import struct
import tempfile
import unittest
import zipfile

import pcbnew

from library_importer.core import inspect_source
from library_importer.model_preview import prepare_scene
from library_importer.tests.test_native_transforms import TETRA_STEP, _mul, _node_matrix, _point


FOOTPRINT = '''(footprint "HoleBoard" (layer "F.Cu")
 (fp_rect (start -5 -4) (end 5 4) (stroke (width .2) (type default)) (layer "F.SilkS"))
 (pad "MH" np_thru_hole circle (at -3 0) (size 1 1) (drill 1) (layers "*.Cu" "*.Mask"))
 (pad "1" thru_hole circle (at 3 0) (size 2 2) (drill 1) (layers "*.Cu" "*.Mask"))
 (pad "SLOT" np_thru_hole oval (at 0 2) (size 1 2) (drill oval 1 2) (layers "*.Cu" "*.Mask"))
 (model "Tetra.step" (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0))))'''


def static_triangles(data):
    """Decode world-space native triangles independently of the WebGL viewer."""
    size = struct.unpack_from('<I', data, 12)[0]
    document = json.loads(data[20:20+size])
    binary = data[28+size:]
    result = []

    def accessor(index):
        item = document['accessors'][index]
        view = document['bufferViews'][item['bufferView']]
        count = 3 if item['type'] == 'VEC3' else 1
        formats = {5121: 'B', 5123: 'H', 5125: 'I', 5126: 'f'}
        fmt = '<' + formats[item['componentType']] * count
        start = view.get('byteOffset', 0) + item.get('byteOffset', 0)
        stride = view.get('byteStride', struct.calcsize(fmt))
        return [struct.unpack_from(fmt, binary, start+i*stride) for i in range(item['count'])]

    def visit(index, parent, model=False):
        node = document['nodes'][index]
        model = model or node.get('name', '').startswith('LI_MODEL_')
        world = _mul(parent, _node_matrix(node))
        if 'mesh' in node and not model:
            mesh = document['meshes'][node['mesh']]
            for primitive in mesh['primitives']:
                points = [_point(world, xyz) for xyz in accessor(primitive['attributes']['POSITION'])]
                indices = ([value[0] for value in accessor(primitive['indices'])]
                           if 'indices' in primitive else list(range(len(points))))
                for offset in range(0, len(indices), 3):
                    result.append((mesh.get('name', ''), tuple(points[i] for i in indices[offset:offset+3])))
        for child in node.get('children', []):
            visit(child, world, model)

    identity = [1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]
    for index in document['scenes'][document.get('scene', 0)]['nodes']:
        visit(index, identity)
    return result


def vertical_hits(triangles, x, z):
    """Intersect a vertical glTF-Y ray with top/bottom triangles, excluding walls."""
    hits = []
    for a, b, c in triangles:
        denominator = (b[2]-c[2])*(a[0]-c[0]) + (c[0]-b[0])*(a[2]-c[2])
        if abs(denominator) < 1e-15:
            continue
        u = ((b[2]-c[2])*(x-c[0]) + (c[0]-b[0])*(z-c[2])) / denominator
        v = ((c[2]-a[2])*(x-c[0]) + (a[0]-c[0])*(z-c[2])) / denominator
        w = 1-u-v
        if min(u, v, w) >= -1e-7:
            hits.append(u*a[1] + v*b[1] + w*c[1])
    return hits


class PreviewBoardTests(unittest.TestCase):
    def test_native_board_is_nominal_1_6_mm_and_round_and_oval_holes_are_open(self):
        with tempfile.TemporaryDirectory(prefix='li-board-test-') as directory:
            source = Path(directory)/'source'
            source.mkdir()
            (source/'HoleBoard.kicad_mod').write_text(FOOTPRINT, 'utf-8')
            (source/'Tetra.step').write_text(TETRA_STEP, 'utf-8')
            before = {p.name: p.read_bytes() for p in source.iterdir()}
            archive = Path(directory)/'download.zip'
            with zipfile.ZipFile(archive, 'w') as package:
                for path in source.iterdir():
                    package.writestr(path.name, path.read_bytes())
            archive_before = archive.read_bytes()
            scene = prepare_scene(inspect_source(archive), {}, 'HoleBoard')
            try:
                board = pcbnew.LoadBoard(str(scene.board_path))
                self.assertAlmostEqual(pcbnew.ToMM(board.GetDesignSettings().GetBoardThickness()), 1.6)
                self.assertEqual(scene.config['board']['thickness_mm'], 1.6)
                self.assertEqual(scene.config['board']['margin_mm'], 2.0)
                triangles = static_triangles(scene.data)
                body = [triangle for name, triangle in triangles if name.endswith('_PCB')]
                self.assertTrue(body, 'The native GLB must contain the solid PCB body.')
                body_y = [point[1] for triangle in body for point in triangle]
                # KiCad's nominal finished thickness includes copper and mask;
                # the exported dielectric body is about 1.51 mm, not 1.6 mm.
                self.assertGreater(max(body_y)-min(body_y), .0014)
                self.assertLess(max(body_y)-min(body_y), .0016)
                all_y = [point[1] for name, triangle in triangles
                         if name.endswith('_PCB') or name.endswith('_soldermask')
                         for point in triangle]
                self.assertAlmostEqual((max(all_y)-min(all_y))*1000, 1.6, delta=.02)
                all_static = [triangle for _, triangle in triangles]
                # Footprint position is (20,20) mm; PCB X/Y maps to glTF X/Z.
                for label, x, y in [('NPTH', -3, 0), ('PTH', 3, 0),
                                     ('oval centre', 0, 2), ('oval end', 0, 2.6)]:
                    with self.subTest(hole=label):
                        self.assertFalse(vertical_hits(body, (20+x)/1000, (20+y)/1000),
                                         'The real board mesh must not bridge the drilled opening.')
                        self.assertFalse(vertical_hits(all_static, (20+x)/1000, (20+y)/1000),
                                         'Copper and soldermask must not cover the hole either.')
                for x, y in [(-3, 1), (3, 1), (1.1, 2), (0, -2)]:
                    self.assertTrue(vertical_hits(body, (20+x)/1000, (20+y)/1000),
                                    'There must be solid board material beside the holes.')
                self.assertFalse(vertical_hits(body, .001, .001), 'The PCB must remain a small local sample.')
                self.assertEqual(before, {p.name: p.read_bytes() for p in source.iterdir()})
                self.assertEqual(archive.read_bytes(), archive_before)
            finally:
                scene.cleanup()


if __name__ == '__main__':
    unittest.main()
