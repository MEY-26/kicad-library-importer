"""Local component import planning and reversible, conflict-aware file writes.

Vendor downloads are data only. No vendor script, executable or macro is run.
The only optional converter is the KiCad installation's own kicad-cli.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
import zipfile

from .sexpr import parse, dumps, q, head, child, children


class ImportError(ValueError):
    """A readable import problem, before any destructive source cleanup."""


MAX_FILES = 5000
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024
MODEL_SUFFIXES = {'.step','.stp','.wrl','.vrml'}
DATA_SUFFIXES = MODEL_SUFFIXES | {'.kicad_sym','.kicad_mod','.lib','.mod','.dcm'}
FLAT_GRAPHICS = {'rectangle','circle','arc','polyline','bezier','text','text_box'}


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _safe_relative(name):
    name = str(name).replace('\\','/')
    path = PurePosixPath(name)
    if not name or not path.parts or path.is_absolute() or any(p in ('..','') for p in path.parts) or any(':' in p or '\x00' in p for p in path.parts):
        raise ImportError('Unsafe path in source package: '+name)
    if any(p.rstrip(' .') != p for p in path.parts):
        raise ImportError('Ambiguous Windows path in source package: '+name)
    return path.as_posix()


def _is_reparse(path):
    return path.is_symlink() or bool(getattr(path.lstat(),'st_file_attributes',0) & 0x400)


def _check_parent_links(path):
    path = Path(path).absolute()
    for part in (path, *path.parents):
        if part.exists() and _is_reparse(part):
            raise ImportError('Linked/junction paths are not supported: '+str(part))


def _wanted(name):
    path = PurePosixPath(name)
    return path.suffix.lower() in DATA_SUFFIXES or any(word in path.name.lower() for word in ('license','licence','copyright','readme','part_info')) and path.suffix.lower() in {'.txt','.md'}


def _inventory(path):
    """Return bounded asset bytes and a source fingerprint without extraction."""
    source = Path(os.path.abspath(os.path.expanduser(str(path))))
    if not source.exists():
        raise ImportError('Source not found: '+str(source))
    _check_parent_links(source)
    files, hashes, total, names = {}, {}, 0, set()
    def accept(name, size, reader):
        nonlocal total
        name = _safe_relative(name)
        key = name.casefold()
        if key in names:
            raise ImportError('Duplicate/ambiguous source path: '+name)
        names.add(key)
        total += size
        if len(names)>MAX_FILES or size>MAX_FILE_BYTES or total>MAX_TOTAL_BYTES:
            raise ImportError('Source exceeds the import size/file-count limits')
        data = reader()
        if len(data)!=size:
            raise ImportError('Source changed while reading: '+name)
        hashes[name] = _hash(data)
        if _wanted(name):
            files[name] = data
    if source.is_file() and source.suffix.lower()=='.zip':
        if source.stat().st_size>MAX_TOTAL_BYTES:
            raise ImportError('Source ZIP exceeds the import size limit')
        try:
            with zipfile.ZipFile(source) as archive:
                for info in archive.infolist():
                    _safe_relative(info.filename)
                    mode = info.external_attr >> 16
                    if stat.S_ISLNK(mode):
                        raise ImportError('Linked archive entries are not supported: '+info.filename)
                    if info.is_dir():
                        continue
                    if info.flag_bits & 1:
                        raise ImportError('Encrypted source ZIP files are not supported')
                    if info.file_size>1024*1024 and info.file_size/max(1,info.compress_size)>1000:
                        raise ImportError('Archive compression ratio exceeds the safe import limit')
                    accept(info.filename,info.file_size,lambda item=info:archive.read(item))
        except (zipfile.BadZipFile,RuntimeError,NotImplementedError) as error:
            raise ImportError('Cannot read the source ZIP: '+str(error)) from error
        kind = 'zip'
        fingerprint = _hash(source.read_bytes())
    elif source.is_dir():
        directory_count=0
        for folder, dirs, filenames in os.walk(source,followlinks=False):
            directory_count+=1
            if directory_count>MAX_FILES:raise ImportError('Source contains too many folders')
            for name in dirs+filenames:
                target=Path(folder)/name
                if _is_reparse(target):
                    raise ImportError('Linked source entries are not supported: '+str(target))
            for name in filenames:
                target=Path(folder)/name
                accept(target.relative_to(source).as_posix(),target.stat().st_size,target.read_bytes)
        kind='directory'
        fingerprint=_hash(json.dumps(hashes,sort_keys=True).encode())
    elif source.is_file() and source.suffix.lower() in DATA_SUFFIXES:
        # A single-file selection includes nearby KiCad/model companions, not
        # arbitrary contents of a potentially very large Downloads directory.
        targets=[source]
        companion_footprints=set()
        if source.suffix.lower()=='.kicad_sym':
            tree=_parse(source.read_bytes(),source.name)
            companion_footprints={_prop(n,'Footprint').split(':',1)[-1].casefold() for n in children(tree,'symbol') if _prop(n,'Footprint')}
        elif source.suffix.lower()=='.lib':
            companion_footprints={m.casefold() for m in re.findall(r'^F2\s+"([^"\r\n]*)"',_text(source.read_bytes(),source.name),re.M)}
        for item in source.parent.iterdir():
            if item==source or _is_reparse(item):
                continue
            if item.is_file() and (item.suffix.lower() in MODEL_SUFFIXES or item.suffix.lower()=='.kicad_mod' and item.stem.casefold() in companion_footprints):
                targets.append(item)
            elif item.is_file() and any(n in item.name.casefold() for n in ('license','licence','copyright')) and item.suffix.lower() in ('.txt','.md'):
                targets.append(item)
            elif item.is_dir() and (item.suffix.lower()=='.pretty' or item.name.casefold() in {'3d','models','3dmodels'}):
                for candidate in item.rglob('*'):
                    if _is_reparse(candidate):
                        raise ImportError('Linked companion entries are not supported')
                    if candidate.is_file() and (candidate.suffix.lower() in MODEL_SUFFIXES or candidate.suffix.lower()=='.kicad_mod' and candidate.stem.casefold() in companion_footprints):
                        targets.append(candidate)
        for target in sorted(set(targets)):
            accept(target.relative_to(source.parent).as_posix(),target.stat().st_size,target.read_bytes)
        kind='file'
        fingerprint=_hash(json.dumps(hashes,sort_keys=True).encode())
    else:
        raise ImportError('Choose a ZIP, a folder or a KiCad library/model file')
    return source,kind,files,fingerprint


def read_asset(source,path):
    _,_,files,_=_inventory(source)
    relative=_safe_relative(path)
    try:
        return files[relative]
    except KeyError:
        raise ImportError('Asset is not present in the selected source: '+relative) from None


def _text(data,name):
    try:
        return data.decode('utf-8-sig')
    except UnicodeError as error:
        raise ImportError('KiCad file must be UTF-8: '+name) from error


def _parse(data,name):
    try:
        return parse(_text(data,name))
    except ValueError as error:
        raise ImportError('Cannot parse '+name+': '+str(error)) from error


def _find_cli():
    candidates=[Path(sys.executable).parent/'kicad-cli.exe',Path(sys.executable).parent/'kicad-cli']
    found=shutil.which('kicad-cli')
    if found:
        candidates.append(Path(found))
    program=os.environ.get('ProgramFiles')
    if program:
        candidates.append(Path(program)/'KiCad/10.0/bin/kicad-cli.exe')
    return next((p for p in candidates if p.is_file()),None)


def _convert_legacy(data):
    cli=_find_cli()
    if not cli:
        raise ImportError('Legacy .lib conversion requires the KiCad kicad-cli installation')
    with tempfile.TemporaryDirectory(prefix='kicad-library-import-') as folder:
        source=Path(folder)/'input.lib'; target=Path(folder)/'output.kicad_sym'
        source.write_bytes(data)
        flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
        result=subprocess.run([str(cli),'sym','upgrade','--force','--output',str(target),str(source)],capture_output=True,timeout=45,creationflags=flags)
        if result.returncode or not target.is_file():
            raise ImportError('KiCad could not convert this legacy symbol library')
        return target.read_bytes()


def _prop(symbol,name):
    item=next((p for p in children(symbol,'property') if len(p)>2 and p[1]==name),None)
    return str(item[2]) if item else ''


def _set_prop(symbol,name,value):
    item=next((p for p in children(symbol,'property') if len(p)>2 and p[1]==name),None)
    if item:
        item[2]=q(value)
    else:
        symbol.append(['property',q(name),q(value),['at','0','0','0'],['effects',['font',['size','1.27','1.27']],['hide','yes']]])


def _xyz(node,key,default,*,old_inches=False):
    outer=child(node,key)
    inner=child(outer,'xyz') if outer else None
    if not inner:
        return list(default)
    try:
        values=[float(v) for v in inner[1:4]]
    except (ValueError,TypeError):
        raise ImportError('Non-numeric 3D transform') from None
    if len(values)!=3 or not all(math.isfinite(v) for v in values):
        raise ImportError('Invalid 3D transform')
    return [v*25.4 for v in values] if old_inches else values


def _model_info(model):
    if len(model)<2:
        raise ImportError('3D model reference has no path')
    old=child(model,'offset') is None and child(model,'at') is not None
    return {'path':str(model[1]),'offset':_xyz(model,'at' if old else 'offset',(0,0,0),old_inches=old),
            'rotation':_xyz(model,'rotate',(0,0,0)),'scale':_xyz(model,'scale',(1,1,1))}


def inspect_source(path):
    source,kind,assets,fingerprint=_inventory(path)
    symbols,footprints,models,warnings=[],[],[],[]
    trees={}; symbol_nodes={}; footprint_nodes={}
    modern={PurePosixPath(n).with_suffix('').as_posix().casefold() for n in assets if n.lower().endswith('.kicad_sym')}
    for name,data in sorted(assets.items()):
        suffix=PurePosixPath(name).suffix.lower()
        if suffix in MODEL_SUFFIXES:
            models.append({'path':name,'name':PurePosixPath(name).name,'bytes':len(data)})
        elif suffix=='.kicad_sym' or suffix=='.lib' and data.lstrip().startswith(b'EESchema-LIBRARY') and PurePosixPath(name).with_suffix('').as_posix().casefold() not in modern:
            converted=_convert_legacy(data) if suffix=='.lib' else data
            tree=_parse(converted,name)
            if head(tree)!='kicad_symbol_lib':
                raise ImportError('Not a KiCad symbol library: '+name)
            trees[name]=tree
            for node in children(tree,'symbol'):
                if len(node)<2:
                    raise ImportError('Unnamed symbol in '+name)
                symbol_name=str(node[1])
                if symbol_name in symbol_nodes:
                    if symbol_nodes[symbol_name]==node:
                        continue
                    raise ImportError('Different symbols share a source name; choose a narrower folder/file: '+symbol_name)
                symbol_nodes[symbol_name]=node
                symbols.append({'name':symbol_name,'path':name,'footprint':_prop(node,'Footprint'),'reference':_prop(node,'Reference'),'description':_prop(node,'ki_description'),'legacy_converted':suffix=='.lib'})
                if any(head(n) in FLAT_GRAPHICS|{'pin'} for n in node if isinstance(n,list)):
                    warnings.append('Flat vendor symbol will be normalized into KiCad units: '+symbol_name)
        elif suffix=='.kicad_mod':
            node=_parse(data,name)
            if head(node) not in ('module','footprint') or len(node)<2:
                raise ImportError('Not a KiCad footprint: '+name)
            fp_name=str(node[1])
            if fp_name in footprint_nodes:
                if footprint_nodes[fp_name]==node:
                    continue
                raise ImportError('Different footprints share a source name; choose a narrower folder/file: '+fp_name)
            footprint_nodes[fp_name]=node
            footprints.append({'name':fp_name,'path':name,'pads':len(children(node,'pad')),'models':[_model_info(m) for m in children(node,'model')]})
    if not symbols and not footprints:
        raise ImportError('No supported KiCad symbols or .kicad_mod footprints were found')
    if any(n.lower().endswith('.mod') for n in assets) and not footprints:
        warnings.append('Legacy .mod footprint libraries need conversion in KiCad before import')
    return {'source':str(source),'source_kind':kind,'symbols':symbols,'footprints':footprints,'models':models,'warnings':warnings,
            '_assets':assets,'_fingerprint':fingerprint,'_trees':trees,'_symbols':symbol_nodes,'_footprints':footprint_nodes}


def _safe_name(name):
    name=str(name).strip()
    if not name or name in ('.','..') or any(c in name for c in '<>:"/\\|?*\x00') or any(ord(c)<32 for c in name) or name.rstrip(' .')!=name or len(name)>180:
        raise ImportError('Invalid library/item file name: '+name)
    if name.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}:
        raise ImportError('Reserved file name: '+name)
    return name


def _absolute(path):
    path=Path(os.path.abspath(os.path.expanduser(str(path))))
    _check_parent_links(path)
    return path


def _inside(path,folder):
    try:
        path.relative_to(folder)
        return True
    except ValueError:
        return False


def _existing_hash(path):
    if path.exists():
        if not path.is_file():
            raise ImportError('Expected a file at destination: '+str(path))
        return _hash(path.read_bytes())
    return None


def _normalize_symbol(node):
    node=deepcopy(node); name=str(node[1])
    graphics=[n for n in node[2:] if isinstance(n,list) and head(n) in FLAT_GRAPHICS]
    pins=[n for n in node[2:] if isinstance(n,list) and head(n)=='pin']
    if graphics or pins:
        node[:]=[n for n in node if not isinstance(n,list) or head(n) not in FLAT_GRAPHICS|{'pin'}]
        if graphics:node.append(['symbol',q(name+'_0_1'),*graphics])
        if pins:node.append(['symbol',q(name+'_1_1'),*pins])
    return node


def _rename_symbol(node,new_name):
    old=str(node[1]);node=deepcopy(node);node[1]=q(new_name)
    for part in children(node,'symbol'):
        if len(part)>1 and str(part[1]).startswith(old+'_'):
            part[1]=q(new_name+str(part[1])[len(old):])
    if _prop(node,'Value')==old:
        _set_prop(node,'Value',new_name)
    return node


def _transform(model,override):
    result=deepcopy(model)
    for key,default in [('offset',(0,0,0)),('rotation',(0,0,0)),('scale',(1,1,1))]:
        try:
            value=[float(n) for n in override.get(key,result.get(key,default))]
        except (TypeError,ValueError):
            raise ImportError('3D '+key+' must contain three numbers') from None
        if len(value)!=3 or not all(math.isfinite(n) for n in value) or key=='scale' and any(n<=0 for n in value):
            raise ImportError('Invalid 3D '+key+' values')
        result[key]=value
    return result


def _model_node(path,model):
    _guard_model_path(str(path))
    def xyz(key):
        return ['xyz',*(format(v,'.12g') for v in model[key])]
    return ['model',q(Path(path).as_posix()),['offset',xyz('offset')],['scale',xyz('scale')],['rotate',xyz('rotation')]]


def _guard_model_path(reference):
    """Never hand an explicit remote vendor reference to KiCad's model loader."""
    normalized=str(reference).strip(' \t\r\n\ufeff').replace('\\','/')
    if normalized.startswith('//') or re.match(r'^[A-Za-z][A-Za-z0-9+.-]*://',normalized) or normalized.casefold().startswith('file:'):
        raise ImportError('Network/URL 3D model references are not supported in the local importer. Choose a model supplied in the source package: '+str(reference))


def _resolve_model(reference,fp_path,models):
    _guard_model_path(reference)
    ref=str(reference).replace('\\','/')
    by_path={m['path'].casefold():m['path'] for m in models}
    relative=(PurePosixPath(fp_path).parent/PurePosixPath(ref)).as_posix()
    for candidate in (ref,relative):
        if candidate.casefold() in by_path:
            return by_path[candidate.casefold()]
    base=PurePosixPath(ref).name.casefold()
    matching=[m['path'] for m in models if PurePosixPath(m['path']).name.casefold()==base]
    if len(matching)==1:
        return matching[0]
    if len(matching)>1:
        raise ImportError('Ambiguous 3D model reference; choose an exact source model: '+reference)
    return None


def build_plan(inspection,options):
    """Build bytes and names without writing destinations or changing source."""
    source=Path(inspection['source'])
    _,_,_,fingerprint=_inventory(source)
    if fingerprint!=inspection.get('_fingerprint'):
        raise ImportError('The selected source changed. Scan it again before importing.')
    opts=dict(options); policy=opts.get('conflict','rename')
    if policy not in ('skip','rename','replace'):
        raise ImportError('Unknown conflict policy')
    action=opts.get('source_action','copy')
    if action not in ('copy','move'):
        raise ImportError('Choose copy or move for the source action')
    sym_path=_absolute(opts['symbol_library_path']) if opts.get('symbol_library_path') else None
    fp_path=_absolute(opts['footprint_library_path']) if opts.get('footprint_library_path') else None
    if sym_path and sym_path.suffix.lower()!='.kicad_sym':raise ImportError('Symbol destination must end in .kicad_sym')
    if fp_path and fp_path.suffix.lower()!='.pretty':raise ImportError('Footprint destination must be a .pretty folder')
    if sym_path is None and fp_path is None:raise ImportError('Choose a destination library')
    model_dir=_absolute(opts.get('model_directory') or (fp_path.parent/'3dmodels' if fp_path else sym_path.parent/'3dmodels'))
    sym_nick=_safe_name(opts.get('symbol_nickname') or (sym_path.stem if sym_path else 'Imported'))
    fp_nick=_safe_name(opts.get('footprint_nickname') or (fp_path.stem if fp_path else 'Imported'))
    warnings=list(inspection.get('warnings',[])); writes=[]; reserved={}; parts=[]; model_paths=[]
    selected_symbols=list(inspection['_symbols']) if opts.get('symbol_names') is None else list(opts['symbol_names'])
    selected_fps=list(inspection['_footprints']) if opts.get('footprint_names') is None else list(opts['footprint_names'])
    for name in selected_symbols:
        if name not in inspection['_symbols']:raise ImportError('Unknown selected symbol: '+name)
    for name in selected_fps:
        if name not in inspection['_footprints']:raise ImportError('Unknown selected footprint: '+name)
    if selected_symbols and not sym_path:raise ImportError('Choose a destination symbol library')
    if selected_fps and not fp_path:raise ImportError('Choose a destination footprint library')
    if not selected_symbols and not selected_fps:raise ImportError('No symbols or footprints selected')
    def add_write(path,data,kind,*,before=None,explicit_before=False):
        path=_absolute(path)
        if inspection['source_kind']=='directory' and _inside(path,source) or inspection['source_kind']=='file' and path==source or path==source:
            raise ImportError('An import destination must not overwrite or modify the selected source')
        key=str(path).casefold()
        existing=_existing_hash(path)
        if explicit_before and before!=existing:
            raise ImportError('Destination changed while preparing registration: '+str(path))
        if key in reserved:
            if reserved[key]['data']!=data:raise ImportError('Two import items target the same file: '+str(path))
            return
        entry={'path':str(path),'data':bytes(data),'kind':kind,'action':'unchanged' if existing==_hash(data) else 'replace' if existing else 'create','before_sha256':existing}
        reserved[key]=entry
        if entry['action']!='unchanged':writes.append(entry)
    # Existing symbol library is parsed once; unrelated symbols and headers stay.
    if sym_path and sym_path.exists():
        sym_tree=_parse(sym_path.read_bytes(),str(sym_path))
        if head(sym_tree)!='kicad_symbol_lib':raise ImportError('Destination is not a KiCad symbol library')
    else:
        sym_tree=['kicad_symbol_lib',['version','20211014'],['generator','library_importer']]
    existing_symbols={str(n[1]):n for n in children(sym_tree,'symbol')}
    # Bring selected inherited symbols' dependencies along, without inventing them.
    for name in selected_symbols:
        extends=child(inspection['_symbols'][name],'extends')
        if extends and len(extends)>1:
            parent=str(extends[1])
            if parent in inspection['_symbols'] and parent not in selected_symbols:selected_symbols.append(parent)
            elif parent not in inspection['_symbols'] and parent not in existing_symbols:raise ImportError('Missing inherited symbol parent: '+parent)
    symbol_map={}; prepared_symbols={}
    for name in selected_symbols:
        _safe_name(name); prepared_symbols[name]=_normalize_symbol(inspection['_symbols'][name])
    # Allocate parents before derived symbols so comparisons use the final
    # extends ID. This also makes a renamed inherited import idempotent.
    ordered_symbols=[];visiting=set();visited=set()
    def order_symbol(name):
        if name in visiting:raise ImportError('Circular inherited symbol dependency: '+name)
        if name in visited:return
        visiting.add(name)
        extends=child(prepared_symbols[name],'extends')
        if extends and len(extends)>1 and str(extends[1]) in prepared_symbols:order_symbol(str(extends[1]))
        visiting.remove(name);visited.add(name);ordered_symbols.append(name)
    for name in prepared_symbols:order_symbol(name)
    # Source footprints can be excluded deliberately; the link is retained but
    # unresolved imports are made explicit in the preview warnings.
    fp_rows={r['name']:r for r in inspection['footprints']}
    fp_map={}
    used_models={}
    for name in selected_fps:
        _safe_name(name); node=deepcopy(inspection['_footprints'][name]); row=fp_rows[name]
        override=opts.get('model_overrides',{}).get(name,{})
        raw_models=list(row['models'])
        edits=override.get('edits',[]) if 'edits' in override else [override] if override else []
        edit_map={}
        for edit in edits:
            if not isinstance(edit,dict):raise ImportError('A 3D model edit must contain named settings')
            try:edit_index=int(edit.get('model_index',0))
            except (ValueError,TypeError):raise ImportError('Invalid 3D model index') from None
            if edit_index in edit_map:raise ImportError('More than one edit targets the same 3D model slot')
            if len(raw_models)>1 and 'model_index' not in edit:raise ImportError('Choose which 3D model to adjust for footprint '+name)
            edit_map[edit_index]=edit
        if not raw_models and len(edit_map)==1 and 0 in edit_map and edit_map[0].get('path'):
            raw_models=[{'path':edit_map[0]['path'],'offset':[0,0,0],'rotation':[0,0,0],'scale':[1,1,1]}]
        elif not raw_models and len(inspection['models'])==1 and len(selected_fps)==1:
            raw_models=[{'path':inspection['models'][0]['path'],'offset':[0,0,0],'rotation':[0,0,0],'scale':[1,1,1]}]
            warnings.append('The single source 3D model is attached to the single footprint: '+name)
        for edit_index,edit in edit_map.items():
            if not 0<=edit_index<len(raw_models):raise ImportError('3D model index is out of range for '+name)
            if edit.get('path'):raw_models[edit_index]=dict(raw_models[edit_index],path=edit['path'])
        linked=[]
        for model_index,model in enumerate(raw_models):
            transform_override=edit_map.get(model_index,{})
            relative=_resolve_model(model['path'],row['path'],inspection['models'])
            if not relative:
                warnings.append('3D model not supplied; external reference preserved for '+name+': '+model['path'])
                linked.append((None,_transform(model,transform_override)));continue
            data=inspection['_assets'][relative]
            filename=_safe_name(PurePosixPath(relative).name)
            destination=model_dir/filename
            original_destination=destination; index=2
            while destination.exists() and destination.read_bytes()!=data or str(destination).casefold() in used_models and used_models[str(destination).casefold()]!=data:
                if policy=='replace':break
                if policy=='skip':raise ImportError('A different 3D model has this destination name. Choose rename or replace: '+filename)
                destination=model_dir/(original_destination.stem+'_'+str(index)+original_destination.suffix);index+=1
            used_models[str(destination).casefold()]=data
            linked.append((destination,_transform(model,transform_override)))
            add_write(destination,data,'3d-model');model_paths.append(str(destination))
        if raw_models:
            node[:]=[v for v in node if not isinstance(v,list) or head(v)!='model']
            for destination,model in linked:
                if destination:
                    node.append(_model_node(destination,model))
                else:
                    # Preserve unresolved external model path and source units by
                    # rebuilding its already normalized mm transform explicitly.
                    node.append(_model_node(model['path'],_transform(model,{})))
        target_name=name; index=2
        while True:
            candidate=deepcopy(node);candidate[1]=q(target_name)
            target=fp_path/(_safe_name(target_name)+'.kicad_mod')
            if not target.exists():break
            old=_parse(target.read_bytes(),str(target))
            if old==candidate:
                # A semantic match is already installed. Preserve its original
                # formatting/comments rather than rewriting canonical bytes.
                candidate=None;break
            if policy=='skip':
                warnings.append('Existing footprint kept: '+target_name);candidate=None;break
            if policy=='replace':break
            target_name=name+'_'+str(index);index+=1
        fp_map[name]=target_name
        if candidate is not None:add_write(target,dumps(candidate).encode(),'footprint')
    # Allocate symbol names after footprint IDs are known; child-unit names and
    # Value are renamed with the root symbol, not just the library filename.
    for name in ordered_symbols:
        node=prepared_symbols[name]
        extends=child(node,'extends')
        if extends and len(extends)>1 and str(extends[1]) in symbol_map:extends[1]=q(symbol_map[str(extends[1])])
        link=_prop(node,'Footprint'); short=link.split(':',1)[-1]
        if short in fp_map:_set_prop(node,'Footprint',fp_nick+':'+fp_map[short])
        elif link:
            warnings.append('Symbol footprint link is not supplied by this import: '+name+' → '+link)
        target_name=name;index=2
        while target_name in existing_symbols or target_name in symbol_map.values():
            candidate=_rename_symbol(node,target_name)
            if target_name in existing_symbols and existing_symbols[target_name]==candidate:break
            if policy=='skip' or policy=='replace':break
            target_name=name+'_'+str(index);index+=1
        symbol_map[name]=target_name
    changed=False
    for name,node in prepared_symbols.items():
        target_name=symbol_map[name]; node=_rename_symbol(node,target_name)
        extends=child(node,'extends')
        if extends and len(extends)>1 and str(extends[1]) in symbol_map:extends[1]=q(symbol_map[str(extends[1])])
        existing=existing_symbols.get(target_name)
        if existing is not None and policy=='skip' and existing!=node:
            warnings.append('Existing symbol kept: '+target_name)
        elif existing!=node:
            if existing is not None:
                sym_tree[sym_tree.index(existing)]=node
            else:sym_tree.append(node)
            existing_symbols[target_name]=node;changed=True
        short=_prop(node,'Footprint').split(':',1)[-1]
        parts.append({'source_name':name,'symbol_name':target_name,'symbol_id':sym_nick+':'+target_name,'footprint_name':short,'footprint_id':_prop(node,'Footprint')})
    if changed:
        # Keep version compatibility when adding symbols newer than this target.
        versions=[int(child(t,'version',['version','20211014'])[1]) for t in inspection['_trees'].values()]
        current=child(sym_tree,'version')
        if current and versions:current[1]=str(max(int(current[1]),*versions))
        add_write(sym_path,dumps(sym_tree).encode(),'symbol-library')
    if not selected_symbols:
        parts=[{'source_name':n,'symbol_name':'','symbol_id':'','footprint_name':fp_map[n],'footprint_id':fp_nick+':'+fp_map[n]} for n in selected_fps]
    license_dir=_absolute(opts.get('license_directory') or model_dir.parent/'Licenses'/re.sub(r'[^A-Za-z0-9_.-]','_',source.stem))
    for relative,data in inspection['_assets'].items():
        if any(word in PurePosixPath(relative).name.lower() for word in ('license','licence','copyright')) and PurePosixPath(relative).suffix.lower() in ('.txt','.md'):
            filename=PurePosixPath(relative).name
            if len([n for n in inspection['_assets'] if PurePosixPath(n).name.casefold()==filename.casefold()])>1:
                filename=_hash(relative.encode())[:8]+'-'+filename
            add_write(license_dir/_safe_name(filename),data,'license')
    for item in opts.get('extra_writes',[]):
        data=item['data'].encode('utf-8') if isinstance(item['data'],str) else item['data']
        _parse(data,str(item['path']))
        add_write(item['path'],data,item.get('kind','library-table'),before=item.get('before_sha256'),explicit_before='before_sha256' in item)
    backup_root=_absolute(opts.get('backup_directory') or model_dir.parent/'ImportBackups')
    archive_dir=_absolute(opts.get('source_archive_directory') or model_dir.parent/'ImportedSources')
    if inspection['source_kind']=='directory' and (_inside(backup_root,source) or action=='move' and _inside(archive_dir,source)):
        raise ImportError('Backup/archive folders must be outside the selected source folder')
    if action=='move' and inspection['source_kind']=='file':
        warnings.append('Only the selected source file is moved; companion files stay in their original folder.')
    return {'source':str(source),'source_kind':inspection['source_kind'],'source_fingerprint':fingerprint,'source_action':action,'source_archive_directory':str(archive_dir),'writes':writes,'warnings':list(dict.fromkeys(warnings)),'parts':parts,'symbol_map':symbol_map,'footprint_map':fp_map,'symbol_ids':[p['symbol_id'] for p in parts if p['symbol_id']],'model_paths':list(dict.fromkeys(model_paths)),'backup_root':str(backup_root),'options':{k:v for k,v in opts.items() if k!='extra_writes'}}


def _manifest(plan,backup_dir,entries,state,error=None):
    data={'format':1,'state':state,'created_utc':datetime.now(timezone.utc).isoformat(),'source':plan['source'],'source_action':plan['source_action'],'files':entries,'parts':plan['parts']}
    if error:data['error']=str(error)
    (backup_dir/'manifest.json').write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n','utf-8')


def apply_plan(plan):
    """Stage and replace all files, rolling back any incomplete transaction."""
    _,_,_,fingerprint=_inventory(plan['source'])
    if fingerprint!=plan['source_fingerprint']:
        raise ImportError('Source changed after preview. Scan and preview again.')
    writes=plan['writes']
    for item in writes:
        path=_absolute(item['path'])
        if _existing_hash(path)!=item['before_sha256']:
            raise ImportError('Destination changed after preview. Preview again: '+str(path))
    backup_dir=_absolute(plan['backup_root'])/(datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8])
    backup_dir.mkdir(parents=True,exist_ok=False)
    staged=[];committed=[];created_dirs=[];entries=[]
    try:
        for number,item in enumerate(writes):
            path=Path(item['path']);missing=[];parent=path.parent
            while not parent.exists():missing.append(parent);parent=parent.parent
            for directory in reversed(missing):directory.mkdir();created_dirs.append(directory)
            previous=path.read_bytes() if path.exists() else None
            backup_name=f'{number:04d}-'+path.name if previous is not None else None
            if previous is not None:(backup_dir/backup_name).write_bytes(previous)
            entry={'path':str(path),'backup':backup_name,'before_sha256':item['before_sha256'],'after_sha256':_hash(item['data']),'kind':item['kind']}
            entries.append(entry)
            with tempfile.NamedTemporaryFile(prefix='.library-import-',suffix='.tmp',dir=path.parent,delete=False) as stream:
                stream.write(item['data']);stream.flush();os.fsync(stream.fileno());temp=Path(stream.name)
            staged.append((temp,path,item,entry))
        _manifest(plan,backup_dir,entries,'prepared')
        for temp,path,item,entry in staged:
            _check_parent_links(path)
            if _existing_hash(path)!=item['before_sha256']:
                raise ImportError('Destination changed during import: '+str(path))
            os.replace(temp,path);committed.append((path,entry))
        _manifest(plan,backup_dir,entries,'committed')
    except Exception as error:
        rollback_errors=[]
        for path,entry in reversed(committed):
            try:
                if _existing_hash(path)!=entry['after_sha256']:
                    raise ImportError('A committed output was edited externally; retained without overwriting it: '+str(path))
                if entry['backup']:
                    # A fresh temporary file avoids using a patched os.replace
                    # again when recovering from a failed replacement.
                    shutil.copyfile(backup_dir/entry['backup'],path)
                else:path.unlink()
            except Exception as rollback_error:rollback_errors.append(str(rollback_error))
        for temp,_,_,_ in staged:
            if temp.exists():temp.unlink()
        for directory in reversed(created_dirs):
            try:directory.rmdir()
            except OSError:pass
        _manifest(plan,backup_dir,entries,'rollback-incomplete' if rollback_errors else 'rolled-back',str(error)+(' / '+'; '.join(rollback_errors) if rollback_errors else ''))
        raise ImportError('Import failed; '+('some external edits were retained. ' if rollback_errors else 'output changes were rolled back. ')+'Backup: '+str(backup_dir)+' / '+str(error)) from error
    result={'files':[i['path'] for i in writes],'parts':plan['parts'],'symbol_map':plan['symbol_map'],'footprint_map':plan['footprint_map'],'symbol_ids':plan['symbol_ids'],'model_paths':plan['model_paths'],'warnings':list(plan['warnings']),'backup_dir':str(backup_dir),'source_moved_to':None}
    if plan['source_action']=='move':
        source=Path(plan['source']);archive=_absolute(plan['source_archive_directory'])
        try:
            # Same-volume os.replace is atomic and never performs a recursive
            # delete after a partially failed cross-volume copy.
            archive.mkdir(parents=True,exist_ok=True)
            target=archive/source.name;index=2
            while target.exists():target=archive/(source.stem+'_'+str(index)+source.suffix);index+=1
            if _inventory(source)[3]!=plan['source_fingerprint']:
                raise ImportError('Source changed during import; it was left in place')
            os.replace(source,target);result['source_moved_to']=str(target)
        except Exception as error:
            result['warnings'].append('Library import succeeded; source move was not completed. Source cleanup was not forced: '+str(error))
    return result
