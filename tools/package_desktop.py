"""Produce exactly one portable download per supported OS."""
import hashlib
import platform
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from cphotos_gps import __version__

# Shipped next to the app in every ZIP. The MIT license requires its notice in every copy.
EXTRAS = {'LICENSE.txt': root / 'LICENSE', 'INSTALL.md': root / 'docs' / 'INSTALL.md'}


def mac_suffix(machine):
    names = {'arm64': 'Mac', 'x86_64': 'Mac-Intel'}
    if machine not in names:
        raise SystemExit(f'Unsupported Mac architecture: {machine}')
    return names[machine]


output = root / 'dist' / 'downloads'
output.mkdir(parents=True, exist_ok=True)
if sys.platform == 'darwin':
    archive = output / f'CPhotos-GPS-v{__version__}-{mac_suffix(platform.machine())}.zip'
    archive.unlink(missing_ok=True)
    # ditto keeps the bundle's symlinks, extended attributes and code signature.
    subprocess.run(['ditto', '-c', '-k', '--sequesterRsrc', '--keepParent',
                    str(root / 'dist' / 'CPhotos GPS.app'), str(archive)], check=True)
elif sys.platform == 'win32':
    assert platform.machine().lower() in ('amd64', 'x86_64')
    archive = output / f'CPhotos-GPS-v{__version__}-PC.zip'
    shutil.make_archive(str(archive.with_suffix('')), 'zip', root / 'dist', 'CPhotos GPS')
else:
    raise SystemExit('Unsupported desktop platform')
with zipfile.ZipFile(archive, 'a', zipfile.ZIP_DEFLATED) as bundle:
    for name, source in EXTRAS.items():
        if source.is_file():
            bundle.write(source, name)
        else:
            print(f'warning: {source.relative_to(root)} not found; {name} is not in the ZIP')
with zipfile.ZipFile(archive) as bundle:
    assert bundle.testzip() is None
    names = bundle.namelist()
    assert not any(n.endswith(('.sqlite3', '.env')) or '/thumbnail-cache/' in n for n in names)
    print('ZIP top level:', ', '.join(sorted({n.split('/')[0] for n in names if not n.startswith('__MACOSX')})))
checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
archive.with_suffix('.sha256').write_text(f'{checksum}  {archive.name}\n', encoding='utf-8')
print(archive.name, checksum)
