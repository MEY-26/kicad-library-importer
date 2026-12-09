"""Synthetic component packages; no third-party library content is distributed."""
from pathlib import Path
import hashlib
import json
import os
import stat
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from library_importer import core
from library_importer.sexpr import parse, dumps, children, child


SYMBOL = '''(kicad_symbol_lib (version 20211014) (generator vendor)
 (symbol "TEST-PART" (in_bom yes) (on_board yes)
  (property "Reference" "D" (at 0 4 0) (effects (font (size 1 1))))
  (property "Value" "TEST-PART" (at 0 2 0) (effects (font (size 1 1))))
  (property "Footprint" "TESTFP" (at 0 0 0) (effects (font (size 1 1)) hide))
  (rectangle (start -1 1) (end 1 -1) (stroke (width 0.1) (type default)) (fill (type background)))
  (pin passive line (at -3 0 0) (length 2) (name "A" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))
  (pin passive line (at 3 0 180) (length 2) (name "K" (effects (font (size 1 1)))) (number "2" (effects (font (size 1 1)))))
 ))'''

FOOTPRINT = '''(module "TESTFP" (layer F.Cu)
 (fp_text reference "D**" (at 0 -3) (layer F.SilkS) (effects (font (size 1 1) (thickness 0.15))))
 (pad "1" smd rect (at -1 0) (size 1 1) (layers F.Cu F.Paste F.Mask))
 (pad "2" smd rect (at 1 0) (size 1 1) (layers F.Cu F.Paste F.Mask))
 (model "case.stp" (at (xyz 0.1 -0.2 0.3)) (scale (xyz 1 2 3)) (rotate (xyz 0 90 180))))'''


class ImportCoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.source=self.root/'download.zip'
        self.target=self.root/'target'
        self.assets={'part/KiCad/test.kicad_sym':SYMBOL.encode(),
                     'part/KiCad/TESTFP.kicad_mod':FOOTPRINT.encode(),
                     'part/3D/case.stp':b'ISO-10303-21;\nTEST MODEL DATA\nEND-ISO-10303-21;',
                     'license.txt':b'Synthetic test license',
                     'part/other/DoNotRun.bat':b'echo MUST NOT EXECUTE'}
        self.make_zip()

    def tearDown(self):
        self.temp.cleanup()

    def make_zip(self,assets=None):
        with zipfile.ZipFile(self.source,'w',compression=zipfile.ZIP_DEFLATED) as archive:
            for name,data in (assets or self.assets).items():archive.writestr(name,data)

    def options(self,**overrides):
        return dict(symbol_library_path=str(self.target/'User_Diode.kicad_sym'),
                    footprint_library_path=str(self.target/'User_Diode.pretty'),
                    model_directory=str(self.target/'3dmodels'),
                    symbol_nickname='User_Diode',footprint_nickname='User_Diode',
                    **overrides)

    def plan(self,**options):
        return core.build_plan(core.inspect_source(self.source),self.options(**options))

    def test_inspection_only_reports_kicad_assets_and_does_not_execute_or_write(self):
        before=self.source.read_bytes(); inventory=core.inspect_source(self.source)
        self.assertEqual([s['name'] for s in inventory['symbols']],['TEST-PART'])
        self.assertEqual([s['name'] for s in inventory['footprints']],['TESTFP'])
        self.assertEqual(inventory['footprints'][0]['pads'],2)
        self.assertEqual(len(inventory['models']),1)
        self.assertEqual(self.source.read_bytes(),before)
        self.assertFalse(self.target.exists())
        self.assertNotIn('part/other/DoNotRun.bat',inventory['_assets'])

    def test_flat_symbol_is_normalized_and_footprint_is_fully_qualified(self):
        plan=self.plan(); self.assertFalse(self.target.exists())
        core.apply_plan(plan)
        root=parse((self.target/'User_Diode.kicad_sym').read_text())
        symbol=children(root,'symbol')[0]
        self.assertFalse(children(symbol,'pin'))
        units=children(symbol,'symbol')
        self.assertEqual([n[1] for n in units],['TEST-PART_0_1','TEST-PART_1_1'])
        self.assertEqual(len(children(units[1],'pin')),2)
        self.assertEqual(core._prop(symbol,'Footprint'),'User_Diode:TESTFP')
        self.assertEqual(core._prop(symbol,'Reference'),'D')

    def test_legacy_model_at_is_converted_from_inches_to_mm_without_losing_rotation_scale(self):
        inventory=core.inspect_source(self.source)
        model=inventory['footprints'][0]['models'][0]
        for actual,expected in zip(model['offset'],[2.54,-5.08,7.62]):self.assertAlmostEqual(actual,expected)
        core.apply_plan(core.build_plan(inventory,self.options()))
        fp=parse((self.target/'User_Diode.pretty/TESTFP.kicad_mod').read_text())
        attached=children(fp,'model')[0]
        self.assertIsNone(child(attached,'at'))
        saved=core._model_info(attached)
        self.assertEqual(saved['scale'],[1,2,3])
        self.assertEqual(saved['rotation'],[0,90,180])
        self.assertEqual(Path(saved['path']),self.target/'3dmodels/case.stp')

    def test_repeated_import_is_idempotent(self):
        core.apply_plan(self.plan())
        self.assertEqual(self.plan()['writes'],[])

    def test_merges_existing_symbol_library_without_losing_unrelated_symbols_or_header(self):
        self.target.mkdir()
        old='(kicad_symbol_lib (version 20241209) (generator retained) (symbol "KEEP" (property "Value" "untouched")))'
        destination=self.target/'User_Diode.kicad_sym';destination.write_text(old)
        core.apply_plan(self.plan())
        root=parse(destination.read_text())
        self.assertEqual(child(root,'generator')[1],'retained')
        self.assertEqual(child(root,'version')[1],'20241209')
        self.assertEqual([s for s in children(root,'symbol') if s[1]=='KEEP'][0],children(parse(old),'symbol')[0])

    def test_rename_conflict_updates_symbol_units_value_and_footprint_link(self):
        core.apply_plan(self.plan())
        sym=self.target/'User_Diode.kicad_sym'; sym.write_text(sym.read_text().replace('(length 2)','(length 3)'))
        fp=self.target/'User_Diode.pretty/TESTFP.kicad_mod';fp.write_text(fp.read_text().replace('(size 1 1)','(size 2 2)'))
        result=core.apply_plan(self.plan(conflict='rename'))
        self.assertEqual(result['symbol_map'],{'TEST-PART':'TEST-PART_2'})
        self.assertEqual(result['footprint_map'],{'TESTFP':'TESTFP_2'})
        tree=parse(sym.read_text());node=[s for s in children(tree,'symbol') if s[1]=='TEST-PART_2'][0]
        self.assertEqual(core._prop(node,'Value'),'TEST-PART_2')
        self.assertEqual(core._prop(node,'Footprint'),'User_Diode:TESTFP_2')
        self.assertEqual([s[1] for s in children(node,'symbol')],['TEST-PART_2_0_1','TEST-PART_2_1_1'])

    def test_skip_keeps_existing_symbols_and_footprints(self):
        core.apply_plan(self.plan())
        fp=self.target/'User_Diode.pretty/TESTFP.kicad_mod';changed=fp.read_bytes()+b'\n; kept\n';fp.write_bytes(changed)
        sym=self.target/'User_Diode.kicad_sym';changed_sym=sym.read_text().replace('(length 2)','(length 3)');sym.write_text(changed_sym)
        result=core.apply_plan(self.plan(conflict='skip'))
        self.assertEqual(fp.read_bytes(),changed)
        self.assertEqual(sym.read_text(),changed_sym)
        self.assertTrue(any('Existing symbol kept' in n for n in result['warnings']))

    def test_replace_creates_a_recoverable_backup(self):
        core.apply_plan(self.plan())
        sym=self.target/'User_Diode.kicad_sym';old=sym.read_bytes().replace(b'(length 2)',b'(length 3)');sym.write_bytes(old)
        result=core.apply_plan(self.plan(conflict='replace'))
        backup=Path(result['backup_dir']);manifest=json.loads((backup/'manifest.json').read_text())
        entry=[e for e in manifest['files'] if e['path']==str(sym)][0]
        self.assertEqual((backup/entry['backup']).read_bytes(),old)
        self.assertEqual(manifest['state'],'committed')

    def test_source_stays_untouched_by_default(self):
        before=hashlib.sha256(self.source.read_bytes()).hexdigest()
        result=core.apply_plan(self.plan())
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(),before)
        self.assertIsNone(result['source_moved_to'])

    def test_optional_move_happens_only_after_success_and_preserves_original_archive_bytes(self):
        before=self.source.read_bytes();plan=self.plan(source_action='move')
        self.assertTrue(self.source.exists())
        result=core.apply_plan(plan)
        self.assertFalse(self.source.exists())
        self.assertEqual(Path(result['source_moved_to']).read_bytes(),before)
        self.assertTrue((self.target/'User_Diode.kicad_sym').exists())

    def test_stale_source_after_scan_and_after_preview_is_rejected(self):
        inventory=core.inspect_source(self.source)
        plan=core.build_plan(inventory,self.options())
        with zipfile.ZipFile(self.source,'a') as archive:archive.writestr('new.txt','changed')
        with self.assertRaisesRegex(core.ImportError,'source changed|Source changed'):
            core.build_plan(inventory,self.options())
        with self.assertRaisesRegex(core.ImportError,'Source changed'):
            core.apply_plan(plan)
        self.assertFalse(self.target.exists())

    def test_stale_destination_does_not_overwrite_external_changes(self):
        plan=self.plan();self.target.mkdir();destination=self.target/'User_Diode.kicad_sym';destination.write_text('external edit')
        with self.assertRaisesRegex(core.ImportError,'Destination changed'):
            core.apply_plan(plan)
        self.assertEqual(destination.read_text(),'external edit')
        self.assertFalse((self.target/'3dmodels').exists())

    def test_transaction_failure_rolls_back_outputs_and_does_not_move_source(self):
        plan=self.plan(source_action='move')
        original_replace=core.os.replace;calls=[]
        def fail_second(source,target):
            calls.append(target)
            if len(calls)==2:raise OSError('simulated locked destination')
            return original_replace(source,target)
        with patch.object(core.os,'replace',side_effect=fail_second):
            with self.assertRaisesRegex(core.ImportError,'rolled back'):core.apply_plan(plan)
        self.assertTrue(self.source.exists())
        for item in plan['writes']:self.assertFalse(Path(item['path']).exists())
        manifest=list((self.target/'ImportBackups').glob('*/manifest.json'))
        self.assertEqual(json.loads(manifest[0].read_text())['state'],'rolled-back')

    def test_library_table_is_in_the_same_transaction(self):
        table=self.root/'config/sym-lib-table';table.parent.mkdir();old=b'(sym_lib_table (version 7))\n';table.write_bytes(old)
        extra=[{'path':str(table),'kind':'library-table','data':b'(sym_lib_table (version 7) (lib (name "User_Diode") (type "KiCad") (uri "dest")))\n','before_sha256':hashlib.sha256(old).hexdigest()}]
        result=core.apply_plan(self.plan(extra_writes=extra))
        self.assertIn(str(table),result['files'])
        self.assertIn('User_Diode',table.read_text())

    def test_table_changed_before_planning_is_rejected(self):
        table=self.root/'sym-lib-table';table.write_text('(sym_lib_table (version 7))')
        with self.assertRaisesRegex(core.ImportError,'Destination changed'):
            self.plan(extra_writes=[{'path':str(table),'data':b'(sym_lib_table (version 7))','before_sha256':'0'*64}])

    def test_malicious_zip_paths_and_symlinks_are_rejected_without_extraction(self):
        for name in ('../escape.kicad_mod','/absolute.kicad_mod','C:/evil.kicad_mod','folder\\..\\evil.kicad_mod','folder./test.kicad_sym'):
            with self.subTest(name=name):
                self.make_zip({name:FOOTPRINT.encode()})
                with self.assertRaises(core.ImportError):core.inspect_source(self.source)
        with zipfile.ZipFile(self.source,'w') as z:
            info=zipfile.ZipInfo('evil.kicad_mod');info.create_system=3;info.external_attr=(stat.S_IFLNK|0o777)<<16;z.writestr(info,'../elsewhere')
        with self.assertRaisesRegex(core.ImportError,'Linked archive'):core.inspect_source(self.source)
        self.assertFalse((self.root/'escape.kicad_mod').exists())

    def test_duplicate_case_insensitive_zip_names_are_rejected(self):
        with zipfile.ZipFile(self.source,'w') as z:
            z.writestr('part.kicad_sym',SYMBOL);z.writestr('PART.kicad_sym',SYMBOL)
        with self.assertRaisesRegex(core.ImportError,'Duplicate'):core.inspect_source(self.source)

    def test_decompression_bomb_limit_is_applied_to_ignored_vendor_files_too(self):
        self.make_zip({'ignored.txt':b'a'*(2*1024*1024),**self.assets})
        with self.assertRaisesRegex(core.ImportError,'compression ratio'):core.inspect_source(self.source)

    def test_ambiguous_model_name_requires_exact_selection(self):
        self.assets['other/3D/case.stp']=b'different model';self.make_zip()
        with self.assertRaisesRegex(core.ImportError,'Ambiguous 3D'):self.plan()
        plan=self.plan(model_overrides={'TESTFP':{'path':'part/3D/case.stp'}})
        self.assertTrue(any(i['kind']=='3d-model' for i in plan['writes']))

    def test_remote_model_references_are_rejected_before_any_destination_write(self):
        for reference in ('https://untrusted.invalid/case.stp','ftp://untrusted.invalid/case.stp','//server/share/case.stp',r'\\server\share\case.stp','file://server/share/case.stp','file:///C:/case.stp'):
            with self.subTest(reference=reference):
                node=parse(FOOTPRINT);children(node,'model')[0][1]=reference
                self.assets['part/KiCad/TESTFP.kicad_mod']=dumps(node).encode();self.make_zip()
                with self.assertRaisesRegex(core.ImportError,'Network/URL 3D'):self.plan()
                self.assertFalse(self.target.exists())

    def test_explicit_local_model_selection_can_replace_a_vendor_remote_reference(self):
        node=parse(FOOTPRINT);children(node,'model')[0][1]='https://untrusted.invalid/case.stp'
        self.assets['part/KiCad/TESTFP.kicad_mod']=dumps(node).encode();self.make_zip()
        plan=self.plan(model_overrides={'TESTFP':{'path':'part/3D/case.stp'}})
        core.apply_plan(plan)
        fp=parse((self.target/'User_Diode.pretty/TESTFP.kicad_mod').read_text())
        self.assertEqual(Path(children(fp,'model')[0][1]),self.target/'3dmodels/case.stp')

    def test_local_kicad_variable_reference_can_be_retained_with_a_warning(self):
        node=parse(FOOTPRINT);children(node,'model')[0][1]='${KICAD10_3DMODEL_DIR}/Diode_SMD.3dshapes/not-supplied.step'
        self.assets['part/KiCad/TESTFP.kicad_mod']=dumps(node).encode();self.make_zip()
        plan=self.plan()
        self.assertTrue(any('external reference preserved' in n for n in plan['warnings']))
        footprint=next(n for n in plan['writes'] if n['kind']=='footprint')
        self.assertIn('${KICAD10_3DMODEL_DIR}',footprint['data'].decode())

    def test_multiple_models_keep_unedited_model_and_adjust_only_selected_index(self):
        second='(model "second.step" (offset (xyz 1 2 3)) (scale (xyz 1 1 1)) (rotate (xyz 10 20 30)))'
        self.assets['part/KiCad/TESTFP.kicad_mod']=FOOTPRINT[:-1].encode()+second.encode()+b')'
        self.assets['part/3D/second.step']=b'second model';self.make_zip()
        core.apply_plan(self.plan(model_overrides={'TESTFP':{'model_index':1,'offset':[9,8,7]}}))
        fp=parse((self.target/'User_Diode.pretty/TESTFP.kicad_mod').read_text())
        models=[core._model_info(m) for m in children(fp,'model')]
        self.assertEqual(len(models),2)
        self.assertAlmostEqual(models[0]['offset'][0],2.54)
        self.assertEqual(models[1]['offset'],[9,8,7])
        self.assertEqual(models[1]['rotation'],[10,20,30])

    def test_invalid_nonfinite_or_negative_scale_transform_is_rejected(self):
        for override in ({'scale':[1,0,1]},{'scale':[1,-1,1]},{'offset':[0,float('nan'),0]},{'rotation':[1,2]}):
            with self.subTest(override=override):
                with self.assertRaises(core.ImportError):self.plan(model_overrides={'TESTFP':override})
        self.assertFalse(self.target.exists())

    def test_multiple_model_edits_can_be_committed_together_without_losing_slots(self):
        second='(model "second.step" (offset (xyz 1 2 3)) (scale (xyz 1 1 1)) (rotate (xyz 10 20 30)))'
        self.assets['part/KiCad/TESTFP.kicad_mod']=FOOTPRINT[:-1].encode()+second.encode()+b')'
        self.assets['part/3D/second.step']=b'second model';self.make_zip()
        edits={'TESTFP':{'edits':[{'model_index':0,'offset':[4,5,6]},{'model_index':1,'rotation':[90,0,45]}]}}
        core.apply_plan(self.plan(model_overrides=edits))
        fp=parse((self.target/'User_Diode.pretty/TESTFP.kicad_mod').read_text())
        models=[core._model_info(m) for m in children(fp,'model')]
        self.assertEqual(models[0]['offset'],[4,5,6]);self.assertEqual(models[0]['rotation'],[0,90,180])
        self.assertEqual(models[1]['offset'],[1,2,3]);self.assertEqual(models[1]['rotation'],[90,0,45])

    def test_single_symbol_file_does_not_import_unrelated_downloaded_symbols(self):
        folder=self.root/'unpacked';folder.mkdir()
        selected=folder/'test.kicad_sym';selected.write_text(SYMBOL)
        (folder/'TESTFP.kicad_mod').write_text(FOOTPRINT)
        (folder/'unrelated.kicad_sym').write_text(SYMBOL.replace('TEST-PART','OTHER'))
        inventory=core.inspect_source(selected)
        self.assertEqual([s['name'] for s in inventory['symbols']],['TEST-PART'])
        self.assertEqual([s['name'] for s in inventory['footprints']],['TESTFP'])

    def test_directory_source_cannot_be_its_own_destination(self):
        folder=self.root/'unpacked';folder.mkdir();(folder/'test.kicad_sym').write_text(SYMBOL)
        inventory=core.inspect_source(folder)
        opts=self.options();opts['symbol_library_path']=str(folder/'nested/forbidden.kicad_sym')
        with self.assertRaisesRegex(core.ImportError,'selected source'):core.build_plan(inventory,opts)
        self.assertFalse((folder/'nested').exists())

    def test_symbol_inheritance_parent_is_imported_and_renamed_with_dependency(self):
        tree=parse(SYMBOL);tree.append(['symbol','DERIVED',['extends','TEST-PART'],['property','Value','DERIVED']])
        self.assets['part/KiCad/test.kicad_sym']=dumps(tree).encode();self.make_zip()
        plan=self.plan(symbol_names=['DERIVED'])
        self.assertEqual(set(plan['symbol_map']),{'DERIVED','TEST-PART'})
        core.apply_plan(plan)
        root=parse((self.target/'User_Diode.kicad_sym').read_text())
        self.assertEqual(len(children(root,'symbol')),2)

    def test_renamed_inherited_import_is_idempotent_and_parent_id_is_relinked(self):
        core.apply_plan(self.plan())
        destination=self.target/'User_Diode.kicad_sym'
        destination.write_text(destination.read_text().replace('(length 2)','(length 3)'))
        tree=parse(SYMBOL);tree.append(['symbol','DERIVED',['extends','TEST-PART'],['property','Value','DERIVED']])
        self.assets['part/KiCad/test.kicad_sym']=dumps(tree).encode();self.make_zip()
        plan=self.plan(symbol_names=['DERIVED']);core.apply_plan(plan)
        self.assertEqual(plan['symbol_map']['TEST-PART'],'TEST-PART_2')
        root=parse(destination.read_text());derived=[s for s in children(root,'symbol') if s[1]=='DERIVED'][0]
        self.assertEqual(child(derived,'extends')[1],'TEST-PART_2')
        self.assertEqual(self.plan(symbol_names=['DERIVED'])['writes'],[])

    def test_circular_symbol_inheritance_is_rejected_before_writing(self):
        tree=['kicad_symbol_lib',['version','20211014'],['symbol','A',['extends','B']],['symbol','B',['extends','A']]]
        self.assets['part/KiCad/test.kicad_sym']=dumps(tree).encode();self.make_zip()
        with self.assertRaisesRegex(core.ImportError,'Circular inherited'):self.plan()
        self.assertFalse(self.target.exists())


class SExpressionTests(unittest.TestCase):
    def test_quoted_tokens_round_trip_without_becoming_syntax(self):
        text='(root (name "a \\\"quoted\\\" \\\\ path") (message "first\\nsecond") (n -0.1))'
        tree=parse(text)
        self.assertEqual(parse(dumps(tree)),tree)

    def test_malformed_and_deep_input_is_rejected(self):
        for text in ('(root','root)','(root) (extra)','(root "unterminated)','(root \x00)','('*200+'x'+')'*200):
            with self.subTest(text=text[:30]):
                with self.assertRaises(ValueError):parse(text)


if __name__=='__main__':
    unittest.main()
