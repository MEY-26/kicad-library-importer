"""Exercise dielectric repair independently of KiCad's native GLB exporter."""
import json
import math
import struct
import unittest

import pcbnew

from library_importer.preview_geometry import repair_board_body
from library_importer.tests.test_preview_board import static_triangles, vertical_hits


BOUNDS = (17.0, 17.0, 23.0, 23.0)


def native_coupon():
    """A native-shaped GLB with distinct body/copper data and a translated node."""
    # The repair must infer the body's world-space height and retain placement.
    corners = [(x / 1000 - .001, y - .002, z / 1000 + .001)
               for x in (17, 23) for y in (-.00075, .00075) for z in (17, 23)]
    indices = (0, 1, 3, 0, 3, 2, 4, 6, 7, 4, 7, 5,
               0, 4, 5, 0, 5, 1, 2, 3, 7, 2, 7, 6,
               0, 2, 6, 0, 6, 4, 1, 5, 7, 1, 7, 3)
    points = [corners[index] for index in indices]
    binary = struct.pack('<' + '3f' * len(points),
                         *(value for point in points for value in point))
    document = {
        'asset': {'version': '2.0'}, 'scene': 0, 'scenes': [{'nodes': [0, 1]}],
        'nodes': [{'mesh': 0, 'translation': [.001, .002, -.001]},
                  {'mesh': 1, 'name': 'native_copper'}],
        'meshes': [
            {'name': 'Preview_PCB', 'primitives': [
                {'attributes': {'POSITION': 0}, 'material': 0, 'mode': 4}]},
            {'name': 'Preview_copper', 'primitives': [
                {'attributes': {'POSITION': 0}, 'material': 1, 'mode': 4}]}],
        'materials': [{'name': 'dielectric'}, {'name': 'copper'}],
        'buffers': [{'byteLength': len(binary)}],
        'bufferViews': [{'buffer': 0, 'byteOffset': 0, 'byteLength': len(binary)}],
        'accessors': [{'bufferView': 0, 'componentType': 5126, 'count': len(points),
                       'type': 'VEC3'}],
    }
    text = json.dumps(document).encode('utf-8')
    text += b' ' * (-len(text) % 4)
    payload = (struct.pack('<II', len(text), 0x4e4f534a) + text +
               struct.pack('<II', len(binary), 0x004e4942) + binary)
    return struct.pack('<III', 0x46546c67, 2, 12 + len(payload)) + payload, document, binary


def decoded_glb(data):
    size = struct.unpack_from('<I', data, 12)[0]
    document = json.loads(data[20:20 + size])
    binary_size = struct.unpack_from('<I', data, 20 + size)[0]
    return document, data[28 + size:28 + size + binary_size]


def drilled_board(specifications):
    board = pcbnew.CreateEmptyBoard()
    footprint = pcbnew.FOOTPRINT(board)
    board.Add(footprint)
    for x, y, width, height, angle, plated in specifications:
        pad = pcbnew.PAD(footprint)
        pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH if plated else pcbnew.PAD_ATTRIB_NPTH)
        pad.SetDrillShape(pcbnew.PAD_DRILL_SHAPE_CIRCLE if width == height
                          else pcbnew.PAD_DRILL_SHAPE_OBLONG)
        pad.SetDrillSize(pcbnew.VECTOR2I(pcbnew.FromMM(width), pcbnew.FromMM(height)))
        pad.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y)))
        pad.SetOrientation(pcbnew.EDA_ANGLE(angle, pcbnew.DEGREES_T))
        footprint.Add(pad)
    return board


class DielectricGeometryTests(unittest.TestCase):
    def repair(self, specifications):
        native, _, _ = native_coupon()
        board = drilled_board(specifications)
        data = repair_board_body(native, board, BOUNDS)
        return data, [triangle for name, triangle in static_triangles(data)
                      if name.endswith('_PCB')]

    def assert_open(self, triangles, x_mm, y_mm):
        self.assertFalse(vertical_hits(triangles, x_mm / 1000, y_mm / 1000))

    def assert_solid(self, triangles, x_mm, y_mm):
        self.assertTrue(vertical_hits(triangles, x_mm / 1000, y_mm / 1000))

    def test_rotated_oval_opens_both_ends_and_preserves_material_beside_slot(self):
        _, body = self.repair([(20, 20, 1, 2, 45, False)])
        # A 45-degree vertical capsule points along (+X,+Y) in PCB coordinates.
        for distance in (-.9, -.5, 0, .5, .9):
            offset = distance / math.sqrt(2)
            self.assert_open(body, 20 + offset, 20 + offset)
        for distance in (-.65, .65):
            offset = distance / math.sqrt(2)
            self.assert_solid(body, 20 + offset, 20 - offset)
        self.assert_solid(body, 21.1, 21.1)

    def test_overlapping_holes_have_union_opening_and_no_internal_walls(self):
        specifications = [(19.75, 20, 1, 1, 0, False),
                          (20.25, 20, 1, 1, 0, False)]
        for holes in (specifications, specifications[::-1]):
            with self.subTest(reverse=holes != specifications):
                _, body = self.repair(holes)
                for x in (19.3, 19.75, 20, 20.25, 20.7):
                    self.assert_open(body, x, 20)
                self.assert_solid(body, 20, 20.6)
                projected_area = sum(
                    abs((b[0] - a[0]) * (c[2] - a[2]) -
                        (b[2] - a[2]) * (c[0] - a[0])) / 2 * 1e6
                    for a, b, c in body if min(a[1], b[1], c[1]) > 0)
                radius, distance = .5, .5
                overlap = (2 * radius**2 * math.acos(distance / (2 * radius)) -
                           distance / 2 * math.sqrt(4 * radius**2 - distance**2))
                expected_area = 36 - (2 * math.pi * radius**2 - overlap)
                self.assertAlmostEqual(projected_area, expected_area, delta=.01)
                for a, b, c in body:
                    if max(a[1], b[1], c[1]) - min(a[1], b[1], c[1]) < .001:
                        continue
                    x = (a[0] + b[0] + c[0]) / 3 * 1000
                    y = (a[2] + b[2] + c[2]) / 3 * 1000
                    self.assertFalse(all(math.hypot(x - centre, y - 20) < .495
                                         for centre in (19.75, 20.25)),
                                     'Overlapping drills must not leave buried walls.')

    def test_pth_dielectric_boundary_leaves_room_for_native_plated_barrel(self):
        board = drilled_board([(20, 20, 1, 1, 0, True),
                               (21.5, 20, 1, 1, 0, False)])
        native, _, _ = native_coupon()
        data = repair_board_body(native, board, BOUNDS)
        body = [triangle for name, triangle in static_triangles(data)
                if name.endswith('_PCB')]
        plating = pcbnew.ToMM(board.GetDesignSettings().GetHolePlatingThickness())
        self.assertGreater(plating, .005)
        self.assert_open(body, 20, 20 + .5 + plating / 2)
        self.assert_solid(body, 20, 20 + .5 + plating + .01)
        self.assert_solid(body, 21.5, 20 + .5 + plating / 2)

    def test_repair_preserves_other_meshes_materials_nodes_and_original_buffer(self):
        native, before, binary = native_coupon()
        repaired = repair_board_body(native, drilled_board([(20, 20, 1, 2, 30, False)]),
                                     BOUNDS)
        after, repaired_binary = decoded_glb(repaired)
        self.assertEqual(after['meshes'][1:], before['meshes'][1:])
        self.assertEqual(after['materials'], before['materials'])
        self.assertEqual(after['nodes'], before['nodes'])
        self.assertEqual(after['scenes'], before['scenes'])
        self.assertEqual(after['accessors'][:len(before['accessors'])], before['accessors'])
        self.assertEqual(after['bufferViews'][:len(before['bufferViews'])], before['bufferViews'])
        self.assertEqual(repaired_binary[:len(binary)], binary)
        self.assertGreater(len(repaired_binary), len(binary))
        self.assertEqual(after['meshes'][0]['primitives'][0]['material'], 0)
        body = [triangle for name, triangle in static_triangles(repaired)
                if name.endswith('_PCB')]
        heights = [point[1] for triangle in body for point in triangle]
        self.assertAlmostEqual(min(heights), -.00075, places=8)
        self.assertAlmostEqual(max(heights), .00075, places=8)


if __name__ == '__main__':
    unittest.main()
