"""Synthetic library-table registration and managed destination regressions."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from library_importer.libraries import (
    LibraryError, discover_libraries, destination_for, infer_category, register_writes,
)


def entry(name, path, type_='KiCad'):
    uri = str(path).replace('\\', '/')
    return f'  (lib (name "{name}") (type "{type_}") (uri "{uri}") (options "") (descr "keep me"))'


class LibrariesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / 'config'
        self.config.mkdir()
        self.project = self.root / 'project'
        self.project.mkdir()
        self.libs = self.root / 'user'
        self.libs.mkdir()
        self.stock = self.root / 'stock-symbols'
        self.stock.mkdir()
        self.env = patch.dict(os.environ, {'KICAD10_SYMBOL_DIR': str(self.stock)}, clear=False)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def table(self, path, kind, rows):
        path.write_text('(' + kind + '\n  (version 7)\n' + '\n'.join(rows) + '\n)\n', encoding='utf-8')

    def register(self, name='User_Diode', **kwargs):
        return register_writes(name, self.libs / (name + '.kicad_sym'),
                               name, self.libs / (name + '.pretty'),
                               config_dir=self.config, **kwargs)

    def test_discovery_recurses_linked_tables_and_protects_bundled_libraries(self):
        child = self.root / 'bundled-table'
        self.table(child, 'sym_lib_table', [entry('Diode', '${KICAD10_SYMBOL_DIR}/Diode.kicad_sym')])
        self.table(self.config / 'sym-lib-table', 'sym_lib_table', [entry('KiCad', child, 'Table'),
                   entry('My Parts', self.libs / 'parts.kicad_sym')])
        result = discover_libraries(self.config)
        self.assertEqual(result['warnings'], [])
        self.assertEqual([e['name'] for e in result['symbols']], ['Diode', 'My Parts'])
        diode, custom = result['symbols']
        self.assertTrue(diode['bundled'])
        self.assertFalse(diode['writable'])
        self.assertEqual(Path(diode['path']), self.stock / 'Diode.kicad_sym')
        self.assertFalse(custom['bundled'])
        self.assertTrue(custom['writable'])
        self.assertEqual(custom['scope'], 'global')

    def test_environment_settings_and_process_override_expand_nested_variables(self):
        common = {'environment': {'vars': {'IMPORT_ROOT': str(self.libs), 'NESTED': '${IMPORT_ROOT}/symbols',
                                           'PROCESS_ROOT': str(self.root / 'wrong')}}}
        (self.config / 'kicad_common.json').write_text(json.dumps(common), encoding='utf-8')
        self.table(self.config / 'sym-lib-table', 'sym_lib_table', [
            entry('Nested', '${NESTED}/Nested.kicad_sym'), entry('Process', '${PROCESS_ROOT}/Process.kicad_sym')])
        with patch.dict(os.environ, {'PROCESS_ROOT': str(self.libs)}):
            result = discover_libraries(self.config)
        self.assertFalse(result['warnings'])
        by_name = {r['name']: r for r in result['symbols']}
        self.assertEqual(Path(by_name['Nested']['path']), self.libs / 'symbols/Nested.kicad_sym')
        self.assertEqual(Path(by_name['Process']['path']), self.libs / 'Process.kicad_sym')

    def test_missing_variable_and_link_cycle_are_warnings_not_executed(self):
        table = self.config / 'sym-lib-table'
        self.table(table, 'sym_lib_table', [entry('cycle', table, 'Table'),
                   entry('unknown', '${UNDEFINED_IMPORTER_TEST_VAR}/x.kicad_sym'),
                   entry('Safe', self.libs / 'safe.kicad_sym')])
        with patch.dict(os.environ, {}, clear=True):
            result = discover_libraries(self.config)
        self.assertEqual([r['name'] for r in result['symbols']], ['Safe'])
        self.assertEqual(len(result['warnings']), 2)
        self.assertTrue(any('cycle' in s for s in result['warnings']))
        self.assertTrue(any('Unresolved' in s for s in result['warnings']))

    def test_project_nickname_overrides_global_without_rewriting_it(self):
        self.table(self.config / 'sym-lib-table', 'sym_lib_table', [entry('Same', self.libs / 'global.kicad_sym')])
        self.table(self.project / 'sym-lib-table', 'sym_lib_table', [entry('Same', '${KIPRJMOD}/local.kicad_sym')])
        result = discover_libraries(self.config, self.project)
        self.assertEqual(len(result['symbols']), 1)
        self.assertEqual(result['symbols'][0]['scope'], 'project')
        self.assertEqual(Path(result['symbols'][0]['path']), self.project / 'local.kicad_sym')

    def test_duplicate_nickname_discovery_warns_and_registration_refuses(self):
        self.table(self.config / 'sym-lib-table', 'sym_lib_table', [
            entry('Same', self.libs / 'one.kicad_sym'), entry('Same', self.libs / 'two.kicad_sym')])
        result = discover_libraries(self.config)
        self.assertEqual(len(result['symbols']), 1)
        self.assertIn('Duplicate', result['warnings'][0])
        before = (self.config / 'sym-lib-table').read_bytes()
        with self.assertRaisesRegex(LibraryError, 'Ambiguous'):
            register_writes('Same', self.libs / 'one.kicad_sym', None, None, self.config)
        self.assertEqual((self.config / 'sym-lib-table').read_bytes(), before)

    def test_new_registrations_are_proposals_only_and_missing_side_is_omitted(self):
        proposals = register_writes('User_Diode', self.libs / 'User_Diode.kicad_sym', None, None, self.config)
        self.assertEqual(len(proposals), 1)
        self.assertFalse((self.config / 'sym-lib-table').exists())
        self.assertFalse((self.libs / 'User_Diode.kicad_sym').exists())
        self.assertIsNone(proposals[0]['before_sha256'])
        text = proposals[0]['data'].decode('utf-8')
        self.assertIn('(version 7)', text)
        self.assertIn('(name "User_Diode")', text)
        self.assertIn('(type "KiCad")', text)
        self.assertEqual(proposals[0]['kind'], 'library_table')

    def test_registration_preserves_bom_crlf_comments_links_and_original_hash(self):
        child = self.root / 'default-table'
        self.table(child, 'sym_lib_table', [entry('Existing', self.libs / 'existing.kicad_sym')])
        text = '\ufeff(sym_lib_table\r\n\t(version 7)\r\n; user note\r\n' + entry('KiCad', child, 'Table') + '\r\n)\r\n'
        path = self.config / 'sym-lib-table'
        before = text.encode('utf-8')
        path.write_bytes(before)
        proposal = register_writes('New', self.libs / 'new.kicad_sym', None, None, self.config)[0]
        updated = proposal['data'].decode('utf-8')
        self.assertTrue(updated.startswith(text[:text.rfind(')')]))
        self.assertTrue(updated.endswith(')\r\n'))
        self.assertIn('; user note\r\n', updated)
        self.assertEqual(proposal['before_sha256'], hashlib.sha256(before).hexdigest())
        self.assertEqual(path.read_bytes(), before)

    def test_existing_equal_registration_has_no_write_and_other_path_refuses(self):
        self.table(self.config / 'sym-lib-table', 'sym_lib_table', [entry('User_Diode', self.libs / 'User_Diode.kicad_sym')])
        self.table(self.config / 'fp-lib-table', 'fp_lib_table', [entry('User_Diode', self.libs / 'User_Diode.pretty')])
        self.assertEqual(self.register(), [])
        with self.assertRaisesRegex(LibraryError, 'already points'):
            register_writes('User_Diode', self.libs / 'another.kicad_sym', None, None, self.config)

    def test_equal_registration_inside_linked_table_is_not_duplicated(self):
        child = self.root / 'custom-table'
        self.table(child, 'sym_lib_table', [entry('Mine', self.libs / 'mine.kicad_sym')])
        self.table(self.config / 'sym-lib-table', 'sym_lib_table', [entry('User Tables', child, 'Table')])
        self.assertEqual(register_writes('Mine', self.libs / 'mine.kicad_sym', None, None, self.config), [])

    def test_link_table_nickname_is_reserved_and_disabled_registration_refuses(self):
        child = self.root / 'custom-table'
        self.table(child, 'sym_lib_table', [])
        self.table(self.config / 'sym-lib-table', 'sym_lib_table', [entry('Reserved', child, 'Table')])
        with self.assertRaisesRegex(LibraryError, 'linked table'):
            register_writes('Reserved', self.libs / 'r.kicad_sym', None, None, self.config)
        row = entry('Disabled', self.libs / 'd.kicad_sym')[:-1] + ' (disabled))'
        self.table(self.config / 'sym-lib-table', 'sym_lib_table', [row])
        with self.assertRaisesRegex(LibraryError, 'disabled'):
            register_writes('Disabled', self.libs / 'd.kicad_sym', None, None, self.config)

    def test_project_registration_uses_project_relative_uri_and_leaves_global_untouched(self):
        global_text = b'(sym_lib_table (version 7))\n'
        (self.config / 'sym-lib-table').write_bytes(global_text)
        proposals = register_writes('ProjectParts', self.project / 'lib/Parts.kicad_sym',
                                    'ProjectParts', self.project / 'lib/Parts.pretty',
                                    self.config, self.project)
        self.assertEqual(len(proposals), 2)
        for proposal in proposals:
            self.assertEqual(Path(proposal['path']).parent, self.project)
            self.assertIn('${KIPRJMOD}/lib/Parts.', proposal['data'].decode('utf-8'))
        self.assertEqual((self.config / 'sym-lib-table').read_bytes(), global_text)
        self.assertFalse((self.project / 'sym-lib-table').exists())

    def test_bundled_target_bad_suffix_and_incomplete_pair_refuse(self):
        with self.assertRaisesRegex(LibraryError, 'protected'):
            register_writes('Diode', self.stock / 'Diode.kicad_sym', None, None, self.config)
        with self.assertRaisesRegex(LibraryError, '.kicad_sym'):
            register_writes('Diode', self.libs / 'Diode.lib', None, None, self.config)
        with self.assertRaisesRegex(LibraryError, 'together'):
            register_writes('Diode', None, None, None, self.config)
        with self.assertRaises(LibraryError):
            register_writes('../bad', self.libs / 'Diode.kicad_sym', None, None, self.config)

    def test_malformed_table_is_reported_and_cannot_be_registered(self):
        (self.config / 'sym-lib-table').write_text('(sym_lib_table (lib (name "Broken")))', encoding='utf-8')
        self.assertIn('Incomplete', discover_libraries(self.config)['warnings'][0])
        with self.assertRaisesRegex(LibraryError, 'Incomplete'):
            self.register()

    def test_category_inference_uses_component_type_and_reference(self):
        for reference, category in [('D', 'Diode'), ('S', 'Switch'), ('J', 'Connector'),
                                     ('Q', 'Transistor'), ('U', 'IC'), ('', 'Imported')]:
            with self.subTest(reference=reference):
                self.assertEqual(infer_category({'symbols': [{'reference': reference}]}), category)
        self.assertEqual(infer_category({'symbols': [{'description': 'SPST momentary tactile keypad switch'}]}), 'Switch')

    def test_managed_destination_exact_custom_name_has_no_side_effect(self):
        result = destination_for('Switch', base_dir=self.libs)
        self.assertEqual(result['symbol_nickname'], 'User_Switch')
        self.assertEqual(result['footprint_nickname'], 'User_Switch')
        self.assertEqual(Path(result['symbol_library_path']), self.libs / 'User_Switch/User_Switch.kicad_sym')
        custom = destination_for('Diode', name='MEY_Parts', base_dir=self.libs)
        self.assertEqual(custom['symbol_nickname'], 'MEY_Parts')
        self.assertFalse(Path(custom['model_directory']).exists())
        self.assertFalse(Path(custom['source_archive_directory']).exists())
        with self.assertRaises(LibraryError):
            destination_for('Diode', name='../Oops', base_dir=self.libs)
        for invalid in ('CON', 'nul.txt', 'COM1', 'bad*name', 'trailing.', 'bad\x01name'):
            with self.subTest(invalid=invalid), self.assertRaises(LibraryError):
                destination_for('Diode', name=invalid, base_dir=self.libs)


if __name__ == '__main__':
    unittest.main()
