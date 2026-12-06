"""Build on each target OS from the same source; never downloads tools implicitly."""
import argparse
from pathlib import Path
import plistlib
import subprocess
import sys

parser=argparse.ArgumentParser()
parser.add_argument('--exiftool-dir',type=Path,required=True,help='Folder containing ExifTool and its runtime/lib files')
args=parser.parse_args()
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
from cphotos_gps import __version__

exiftool=args.exiftool_dir.resolve(strict=True)
if not any((exiftool/name).is_file() for name in ('exiftool','exiftool.exe')):
    parser.error('ExifTool executable not found')
icon=root/'assets'/('app-icon.icns' if sys.platform=='darwin' else 'app-icon.ico')
command=[sys.executable,'-m','PyInstaller','--noconfirm','--windowed','--onedir',
         '--name','CPhotos GPS','--paths',str(root),'--collect-all','webview',
         '--collect-all','keyring','--collect-all','tzdata',
         '--collect-data','certifi',
         '--collect-data','geonamescache','--collect-data','opencc',
         '--hidden-import','PIL.Image','--hidden-import','PIL.JpegImagePlugin',
         '--add-data',f'{root / "cphotos_gps/workbench/static"}:cphotos_gps/workbench/static']
if sys.platform in ('darwin','win32'):
    command.extend(['--icon',str(icon)])
# Preserve the existing macOS application identity and Keychain access.
if sys.platform=='win32':
    numbers=tuple(int(n) for n in __version__.split('.'))+(0,)
    version_file=root/'build'/'windows-version.txt'
    version_file.parent.mkdir(exist_ok=True)
    version_file.write_text(f'''VSVersionInfo(
      ffi=FixedFileInfo(filevers={numbers!r},prodvers={numbers!r},mask=0x3f,flags=0x0,OS=0x40004,fileType=0x1,subtype=0x0,date=(0,0)),
      kids=[StringFileInfo([StringTable('040904B0',[
        StringStruct('FileDescription','CPhotos GPS'),StringStruct('FileVersion','{__version__}'),
        StringStruct('ProductName','CPhotos GPS'),StringStruct('ProductVersion','{__version__}')])]),
        VarFileInfo([VarStruct('Translation',[1033,1200])])])''',encoding='utf-8')
    command.extend(['--version-file',str(version_file)])
# Include runtime files, never the upstream test images or development tools.
for name in ('exiftool','exiftool.exe','lib','exiftool_files','LICENSE'):
    item=exiftool/name
    if item.exists():
        destination=f'exiftool/{name}' if item.is_dir() else 'exiftool'
        command.extend(['--add-data',f'{item}:{destination}'])
command.append(str(root/'tools/desktop_entry.py'))
subprocess.run(command,cwd=root,check=True)
if sys.platform=='darwin':
    bundle=root/'dist'/'CPhotos GPS.app'
    plist_path=bundle/'Contents'/'Info.plist'
    with plist_path.open('rb') as handle:
        info=plistlib.load(handle)
    info.update(CFBundleShortVersionString=__version__,CFBundleVersion=__version__,CFBundleDisplayName='CPhotos GPS')
    with plist_path.open('wb') as handle:
        plistlib.dump(info,handle)
    # Updating bundle metadata invalidates the build's ad-hoc signature.
    subprocess.run(['codesign','--force','--deep','--sign','-',str(bundle)],check=True)
    subprocess.run(['codesign','--verify','--deep','--strict',str(bundle)],check=True)
