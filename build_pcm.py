"""Build only the importer runtime; downloaded components are never bundled."""
from pathlib import Path
import hashlib
import json
import re
import zipfile

ROOT=Path(__file__).resolve().parent
FILES=('__init__.py','main.py','plugin.py','core.py','sexpr.py','libraries.py',
       'gui.py','preview.py','model_preview.py','preview_geometry.py','native_preview_worker.py','settings.py','ui_controls.py',
       'viewer.html','icon.svg','toolbar-24.png','toolbar-48.png','pcm-icon.png',
       'README.md','LICENSE','THIRD_PARTY_NOTICES.txt')


def build(root=ROOT, output=None):
    root=Path(root)
    source=root/'library_importer'
    metadata=json.loads((root/'metadata.json').read_text(encoding='utf-8'))
    version=metadata['versions'][0]['version']
    code_version=re.search(r"^__version__\s*=\s*['\"]([^'\"]+)",
                           (source/'__init__.py').read_text(encoding='utf-8'), re.M)
    if code_version is None or code_version.group(1)!=version:
        raise ValueError('Code and metadata versions differ')
    if len(metadata['versions'])!=1 or any(key.startswith('download_') for key in metadata['versions'][0]):
        raise ValueError('Archive metadata requires one version without download fields')
    data={f'plugins/{name}':(source/name).read_bytes() for name in FILES}
    data['metadata.json']=(json.dumps(metadata,ensure_ascii=False,indent=2)+'\n').encode()
    data['resources/icon.png']=(source/'pcm-icon.png').read_bytes()
    output=Path(output or root/'dist');output.mkdir(parents=True,exist_ok=True)
    path=output/f'Library_Importer-{version}-pcm.zip'
    with zipfile.ZipFile(path,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
        for name,value in sorted(data.items()):
            info=zipfile.ZipInfo(name,(2026,1,1,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED
            info.create_system=3;info.external_attr=0o100644<<16
            archive.writestr(info,value)
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    (output/'SHA256SUMS.txt').write_text(digest+'  '+path.name+'\n',encoding='utf-8')
    homepage=metadata['resources']['homepage']
    metadata['versions'][0].update(
        download_url=f'{homepage}/releases/download/v{version}/{path.name}',
        download_sha256=digest, download_size=path.stat().st_size,
        install_size=sum(len(value) for value in data.values()))
    submission=output/'submission'/'packages'/metadata['identifier']
    submission.mkdir(parents=True,exist_ok=True)
    (submission/'metadata.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (submission/'icon.png').write_bytes(data['resources/icon.png'])
    print(path)
    print(digest)
    return path


if __name__=='__main__':build()
