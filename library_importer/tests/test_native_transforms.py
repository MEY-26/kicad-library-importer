"""Check live model placement against real KiCad native 3D exports.

All geometry is an original four-face tetrahedron, created inside temporary
folders. No downloaded vendor files or user library tables are used.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import pcbnew

from library_importer.core import inspect_source
from library_importer.model_preview import kicad_cli, model_matrix, prepare_scene


FOOTPRINT = '''(footprint "Tetra" (layer "F.Cu")
 (pad "1" smd rect (at -2 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))
 (pad "2" smd rect (at 2 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))
 (fp_rect (start -3 -2) (end 3 2) (stroke (width .2) (type default)) (layer "F.SilkS"))
 (model "Tetra.step" (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0))))'''


def _mul(a, b):
    return [sum(a[k * 4 + row] * b[col * 4 + k] for k in range(4))
            for col in range(4) for row in range(4)]


def _point(matrix, xyz):
    return tuple(sum(matrix[col * 4 + row] * xyz[col] for col in range(3)) + matrix[12 + row]
                 for row in range(3))


def _node_matrix(node):
    if 'matrix' in node:
        return node['matrix']
    x, y, z, w = node.get('rotation', [0, 0, 0, 1])
    sx, sy, sz = node.get('scale', [1, 1, 1])
    tx, ty, tz = node.get('translation', [0, 0, 0])
    return [(1-2*y*y-2*z*z)*sx, (2*x*y+2*z*w)*sx, (2*x*z-2*y*w)*sx, 0,
            (2*x*y-2*z*w)*sy, (1-2*x*x-2*z*z)*sy, (2*y*z+2*x*w)*sy, 0,
            (2*x*z+2*y*w)*sz, (2*y*z-2*x*w)*sz, (1-2*x*x-2*y*y)*sz, 0,
            tx, ty, tz, 1]


def _world_vertices(data, exclude_board_body=False):
    """Independent GLB reader, retaining the named model root per vertex."""
    count = struct.unpack_from('<I', data, 12)[0]
    doc = json.loads(data[20:20+count])
    binary = data[28+count:]
    groups = {}
    identity = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]

    def visit(index, parent, group='static'):
        node = doc['nodes'][index]
        if node.get('name', '').startswith('LI_MODEL_'):
            group = node['name']
        matrix = _mul(parent, _node_matrix(node))
        if 'mesh' in node:
            mesh = doc['meshes'][node['mesh']]
            for primitive in ([] if exclude_board_body and mesh.get('name', '').endswith('_PCB')
                              else mesh['primitives']):
                accessor = doc['accessors'][primitive['attributes']['POSITION']]
                view = doc['bufferViews'][accessor['bufferView']]
                start = view.get('byteOffset', 0) + accessor.get('byteOffset', 0)
                stride = view.get('byteStride', 12)
                assert accessor['componentType'] == 5126 and accessor['type'] == 'VEC3'
                points = groups.setdefault(group, [])
                for i in range(accessor['count']):
                    points.append(_point(matrix, struct.unpack_from('<3f', binary, start+i*stride)))
        for child in node.get('children', []):
            visit(child, matrix, group)

    for index in doc['scenes'][doc.get('scene', 0)]['nodes']:
        visit(index, identity)
    return groups


class NativeTransformTests(unittest.TestCase):
    def test_neutral_and_offset_matrices_use_kicad_mm_and_axis_conventions(self):
        origin = [.02, .001595, .02]
        neutral = model_matrix({'offset': [0, 0, 0], 'rotation': [0, 0, 0], 'scale': [1, 1, 1]}, origin)
        for actual, expected in zip(neutral, [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]):
            self.assertAlmostEqual(actual, expected, places=12)
        translated = model_matrix({'offset': [2, 3, 4], 'rotation': [0, 0, 0], 'scale': [1, 1, 1]}, origin)
        self.assertEqual(len(translated), 16)
        for actual, expected in zip(_point(translated, origin), [.022, .005595, .017]):
            self.assertAlmostEqual(actual, expected, places=12)

    def test_combined_rotations_and_anisotropic_scale_match_native_calibration(self):
        # Independently captured from KiCad 10.0.5's GLB quaternion and mesh:
        # q=(-.3600421736976788,-.4638269102503289,.19662822552874043,.7852207150935986).
        expected = [.5908846518073251, .7713451316238468, .704188906600158, 0,
                    .04032221801197969, 1.0614623170703017, -1.1965249133111857, 0,
                    -.6960015230017644, .30641777724759117, .2483747687786941, 0,
                    .024038023486159677, -.017653290573155893, -.0001428162708457005, 1]
        matrix = model_matrix({'offset': [2, 3, 4], 'rotation': [30, 40, 50],
                               'scale': [1.2, .8, 1.6]}, [.02, .001595, .02])
        for actual, value in zip(matrix, expected):
            self.assertAlmostEqual(actual, value, places=11)

    def test_live_two_model_placement_matches_real_native_export_without_moving_pads(self):
        for side, angle in [('F.Cu', 0), ('F.Cu', 37), ('B.Cu', 0), ('B.Cu', 37)]:
            with self.subTest(side=side, angle=angle):
                self._assert_native_placement(side, angle)

    def _assert_native_placement(self, side, angle):
        with tempfile.TemporaryDirectory(prefix='li-native-test-') as folder:
            root = Path(folder)
            source = root/'source'
            source.mkdir()
            (source/'Tetra.step').write_text(TETRA_STEP, encoding='utf-8')
            multiple = FOOTPRINT[:-1] + '\n (model "Tetra.step" (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0))))'
            multiple = multiple.replace('(layer "F.Cu")', f'(layer "{side}") (at 0 0 {angle})', 1)
            (source/'Tetra.kicad_mod').write_text(multiple, encoding='utf-8')
            footprint_text = (source/'Tetra.kicad_mod').read_text('utf-8')
            from library_importer.sexpr import parse, dumps, q
            tree = parse(footprint_text)
            tree.append(['fp_text', 'user', q('HIDE IN PREVIEW'), ['at', '0', '-5'],
                         ['layer', q('F.SilkS')], ['effects', ['font', ['size', '1', '1']]]])
            tree.append(['property', q('Custom'), q('ALSO HIDE'), ['at', '0', '5', '0'],
                         ['layer', q('F.SilkS')], ['effects', ['font', ['size', '1', '1']]]])
            (source/'Tetra.kicad_mod').write_text(dumps(tree), encoding='utf-8')
            before = {path.name: path.read_bytes() for path in source.iterdir()}
            inventory = inspect_source(source)
            settings = {'offset': [2, 3, 4], 'rotation': [30, 40, 50], 'scale': [1.2, .8, 1.6]}
            options = {'symbol_library_path': str(root/'User.kicad_sym'),
                       'footprint_library_path': str(root/'User.pretty'),
                       'model_directory': str(root/'User.3dshapes'),
                       'symbol_nickname': 'User', 'footprint_nickname': 'User',
                       'model_overrides': {'Tetra': {'edits': [dict(settings, model_index=0)]}}}
            # Embedded KiCad's board factory returns None. The preview must
            # still render using its isolated native process, not host SWIG.
            with patch('pcbnew.CreateEmptyBoard', return_value=None):
                scene = prepare_scene(inventory, options, 'Tetra')
            try:
                self.assertEqual(scene.model_count, 2)
                self.assertFalse((root/'User.pretty').exists(), 'Preview must never import into user destinations.')
                # Board-body tessellation is independently checked in the drill
                # tests; the placement oracle checks unchanged pads and models.
                vertices = _world_vertices(scene.data, exclude_board_body=True)
                self.assertIn('static', vertices)
                self.assertIn('LI_MODEL_0', vertices)
                self.assertIn('LI_MODEL_1', vertices)
                self.assertGreater(len(vertices['static']), 0)
                model_config = scene.config['models'][0]
                if side != 'F.Cu' or angle:
                    self.assertIn('placement_matrix', model_config)
                delta = model_matrix(settings, model_config['origin'], model_config.get('placement_matrix'))
                predicted = [_point(delta, point) for point in vertices['LI_MODEL_0']]

                # Use KiCad itself as the oracle, with the exact values that will
                # be saved into the imported footprint rather than an alternate
                # implementation of Euler angles.
                board = pcbnew.LoadBoard(str(scene.board_path))
                fixed = next(fp for fp in board.GetFootprints() if fp.GetReference() == 'LI_FOOTPRINT')
                self.assertTrue(all(not field.IsVisible() for field in fixed.GetFields()))
                self.assertFalse(any(isinstance(item, (pcbnew.PCB_TEXT, pcbnew.PCB_TEXTBOX))
                                     for item in fixed.GraphicalItems()))
                model_fp = next(fp for fp in board.GetFootprints() if fp.GetReference() == 'LI_MODEL_0')
                model = model_fp.Models()[0]
                for vector, values in [(model.m_Offset, settings['offset']),
                                       (model.m_Rotation, settings['rotation']),
                                       (model.m_Scale, settings['scale'])]:
                    vector.x, vector.y, vector.z = values
                native_board = root/'Native.kicad_pcb'
                pcbnew.SaveBoard(str(native_board), board)
                output = root/'Native.glb'
                result = subprocess.run([str(kicad_cli()), 'pcb', 'export', 'glb', '--force',
                                         '--include-pads', '--include-silkscreen', '--include-soldermask',
                                         '-o', str(output), str(native_board)],
                                        capture_output=True, timeout=30,
                                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
                native = _world_vertices(output.read_bytes(), exclude_board_body=True)
                for point in predicted:
                    error = min(math.dist(point, actual) for actual in native['LI_MODEL_0'])
                    self.assertLess(error, 3e-8, 'Live geometry must match native KiCad placement within 0.03 micrometres.')
                for group in ('static', 'LI_MODEL_1'):
                    self.assertEqual(len(vertices[group]), len(native[group]))
                    for point in vertices[group]:
                        self.assertLess(min(math.dist(point, actual) for actual in native[group]), 3e-8)
                self.assertEqual(before, {path.name: path.read_bytes() for path in source.iterdir()})
            finally:
                temp_root = Path(scene.root)
                scene.cleanup()
                self.assertFalse(temp_root.exists(), 'Owned preview files should be removed after use.')


TETRA_STEP = """ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('Synthetic tetrahedron for local tests'),'2;1');
FILE_NAME('tetra.step','2026-11-04T00:00:00',('Test'),('Test'),'Library Importer','Library Importer','');
FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));
ENDSEC;
DATA;
#1=APPLICATION_CONTEXT('automotive design');
#2=APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,#1);
#3=PRODUCT_CONTEXT('',#1,'mechanical');
#4=PRODUCT('Tetra','Tetra','',(#3));
#5=PRODUCT_DEFINITION_FORMATION('','',#4);
#6=PRODUCT_DEFINITION_CONTEXT('part definition',#1,'design');
#7=PRODUCT_DEFINITION('design','',#5,#6);
#8=PRODUCT_DEFINITION_SHAPE('','',#7);
#9=(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.));
#10=(NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.));
#11=(NAMED_UNIT(*) SI_UNIT($,.STERADIAN.) SOLID_ANGLE_UNIT());
#12=UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-7),#9,'distance_accuracy_value','confusion accuracy');
#13=(GEOMETRIC_REPRESENTATION_CONTEXT(3) GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#12)) GLOBAL_UNIT_ASSIGNED_CONTEXT((#9,#10,#11)) REPRESENTATION_CONTEXT('',''));
#14=CARTESIAN_POINT('',(0.0,0.0,0.0));
#15=CARTESIAN_POINT('',(5.0,0.0,0.0));
#16=CARTESIAN_POINT('',(0.0,3.0,0.0));
#17=CARTESIAN_POINT('',(0.0,0.0,2.0));
#18=VERTEX_POINT('',#14);
#19=VERTEX_POINT('',#15);
#20=VERTEX_POINT('',#16);
#21=VERTEX_POINT('',#17);
#22=DIRECTION('',(1.0,0.0,0.0));
#23=VECTOR('',#22,5.0);
#24=LINE('',#14,#23);
#25=EDGE_CURVE('',#18,#19,#24,.T.);
#26=DIRECTION('',(0.0,1.0,0.0));
#27=VECTOR('',#26,3.0);
#28=LINE('',#14,#27);
#29=EDGE_CURVE('',#18,#20,#28,.T.);
#30=DIRECTION('',(0.0,0.0,1.0));
#31=VECTOR('',#30,2.0);
#32=LINE('',#14,#31);
#33=EDGE_CURVE('',#18,#21,#32,.T.);
#34=DIRECTION('',(-0.8574929257125441,0.5144957554275265,0.0));
#35=VECTOR('',#34,5.830951894845301);
#36=LINE('',#15,#35);
#37=EDGE_CURVE('',#19,#20,#36,.T.);
#38=DIRECTION('',(-0.9284766908852594,0.0,0.3713906763541037));
#39=VECTOR('',#38,5.385164807134504);
#40=LINE('',#15,#39);
#41=EDGE_CURVE('',#19,#21,#40,.T.);
#42=DIRECTION('',(0.0,-0.8320502943378437,0.5547001962252291));
#43=VECTOR('',#42,3.605551275463989);
#44=LINE('',#16,#43);
#45=EDGE_CURVE('',#20,#21,#44,.T.);
#46=ORIENTED_EDGE('',*,*,#29,.T.);
#47=ORIENTED_EDGE('',*,*,#37,.F.);
#48=ORIENTED_EDGE('',*,*,#25,.F.);
#49=EDGE_LOOP('',(#46,#47,#48));
#50=FACE_OUTER_BOUND('',#49,.T.);
#51=DIRECTION('',(0.0,0.0,-1.0));
#52=DIRECTION('',(0.0,1.0,0.0));
#53=AXIS2_PLACEMENT_3D('',#14,#51,#52);
#54=PLANE('',#53);
#55=ADVANCED_FACE('',(#50),#54,.T.);
#56=ORIENTED_EDGE('',*,*,#25,.T.);
#57=ORIENTED_EDGE('',*,*,#41,.T.);
#58=ORIENTED_EDGE('',*,*,#33,.F.);
#59=EDGE_LOOP('',(#56,#57,#58));
#60=FACE_OUTER_BOUND('',#59,.T.);
#61=DIRECTION('',(0.0,-1.0,0.0));
#62=DIRECTION('',(1.0,0.0,0.0));
#63=AXIS2_PLACEMENT_3D('',#14,#61,#62);
#64=PLANE('',#63);
#65=ADVANCED_FACE('',(#60),#64,.T.);
#66=ORIENTED_EDGE('',*,*,#33,.T.);
#67=ORIENTED_EDGE('',*,*,#45,.F.);
#68=ORIENTED_EDGE('',*,*,#29,.F.);
#69=EDGE_LOOP('',(#66,#67,#68));
#70=FACE_OUTER_BOUND('',#69,.T.);
#71=DIRECTION('',(-1.0,0.0,0.0));
#72=DIRECTION('',(0.0,0.0,1.0));
#73=AXIS2_PLACEMENT_3D('',#14,#71,#72);
#74=PLANE('',#73);
#75=ADVANCED_FACE('',(#70),#74,.T.);
#76=ORIENTED_EDGE('',*,*,#37,.T.);
#77=ORIENTED_EDGE('',*,*,#45,.T.);
#78=ORIENTED_EDGE('',*,*,#41,.F.);
#79=EDGE_LOOP('',(#76,#77,#78));
#80=FACE_OUTER_BOUND('',#79,.T.);
#81=DIRECTION('',(0.3157894736842105,0.5263157894736842,0.7894736842105263));
#82=DIRECTION('',(-0.8574929257125441,0.5144957554275265,0.0));
#83=AXIS2_PLACEMENT_3D('',#15,#81,#82);
#84=PLANE('',#83);
#85=ADVANCED_FACE('',(#80),#84,.T.);
#86=CLOSED_SHELL('',(#55,#65,#75,#85));
#87=MANIFOLD_SOLID_BREP('Tetra',#86);
#88=ADVANCED_BREP_SHAPE_REPRESENTATION('',(#87),#13);
#89=SHAPE_DEFINITION_REPRESENTATION(#8,#88);
ENDSEC;
END-ISO-10303-21;
"""


if __name__ == '__main__':
    unittest.main()
