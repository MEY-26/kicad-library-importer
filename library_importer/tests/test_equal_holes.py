"""Two equal mounting holes must remain open, independently of pad order."""
import math
from pathlib import Path
import tempfile
import unittest
import zipfile

from library_importer.core import inspect_source
from library_importer.model_preview import prepare_scene
from library_importer.tests.test_preview_board import static_triangles, vertical_hits


def two_hole_footprint(reverse=False):
    # Original synthetic geometry reproduces the two-circle native export case;
    # no vendor component library or model file is included in the test suite.
    mounting = [
        '(pad "MH1" np_thru_hole circle (at -1 -.325) (size .7 .7) '
        '(drill .7) (layers "*.Cu" "*.Mask"))',
        '(pad "MH2" np_thru_hole circle (at 1 -.325) (size .7 .7) '
        '(drill .7) (layers "*.Cu" "*.Mask"))',
    ]
    if reverse:
        mounting.reverse()
    pads = [f'(pad "{index}" smd rect (at {x} {y}) (size .5 .8) '
            '(layers "F.Cu" "F.Paste" "F.Mask"))'
            for index, (x, y) in enumerate([(-1.7, .275), (1.7, .275),
                                            (-1.7, -.925), (1.7, -.925),
                                            (0, -1.825)], 1)]
    return ('(footprint "EqualHoles" (layer "F.Cu")\n'
            '(fp_rect (start -2.95 -3.075) (end 2.95 2.775) '
            '(stroke (width .1) (type default)) (layer "F.CrtYd"))\n'+
            '\n'.join(pads+mounting)+'\n)')


class EqualMountingHoleTests(unittest.TestCase):
    def test_both_equal_npth_holes_are_open_in_either_pad_order(self):
        for reverse in (False, True):
            with self.subTest(reversed_pad_order=reverse), tempfile.TemporaryDirectory(
                    prefix='li-equal-holes-') as directory:
                source = Path(directory)/'EqualHoles.kicad_mod'
                content = two_hole_footprint(reverse).encode('utf-8')
                source.write_bytes(content)
                archive = Path(directory)/'download.zip'
                with zipfile.ZipFile(archive, 'w') as package:
                    package.writestr(source.name, content)
                archive_before = archive.read_bytes()
                scene = prepare_scene(inspect_source(archive), {}, 'EqualHoles')
                try:
                    self.assertEqual(scene.model_count, 0)
                    decoded = static_triangles(scene.data)
                    body = [triangle for name, triangle in decoded if name.endswith('_PCB')]
                    all_static = [triangle for _, triangle in decoded]
                    self.assertTrue(body, 'A real PCB substrate must be present.')
                    # The preview footprint is at (20,20) mm. Drill radius is .35 mm.
                    for local_x in (-1, 1):
                        with self.subTest(hole_x_mm=local_x):
                            x, z = (20+local_x)/1000, 19.675/1000
                            for dx, dz in [(0, 0), (.00015, .0001), (-.00015, -.0001)]:
                                self.assertFalse(vertical_hits(body, x+dx, z+dz),
                                                 'Neither PCB face may cap a mounting hole.')
                                self.assertFalse(vertical_hits(all_static, x+dx, z+dz),
                                                 'Copper, mask and graphics must not fill the opening.')
                            wall = [point for triangle in body for point in triangle
                                    if abs(math.hypot(point[0]-x, point[2]-z)-.00035) < 8e-7]
                            self.assertTrue(wall, 'Each opening needs actual cylindrical hole walls.')
                            self.assertGreater(max(p[1] for p in wall)-min(p[1] for p in wall), .0014)
                    self.assertTrue(vertical_hits(body, .020, .019675),
                                    'The solid PCB bridge between the holes must be preserved.')
                    self.assertTrue(vertical_hits(body, .020, .0207),
                                    'The surrounding substrate must not disappear.')
                finally:
                    self.assertEqual(source.read_bytes(), content)
                    self.assertEqual(archive.read_bytes(), archive_before)
                    scene.cleanup()


if __name__ == '__main__':
    unittest.main()
