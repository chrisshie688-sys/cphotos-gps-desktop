"""Explicit, checksum-pinned download for the desktop build workflow."""
import hashlib
import platform
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

VERSION = '13.59'
root = Path(__file__).resolve().parents[1]
directory = root / 'build' / 'exiftool'
directory.mkdir(parents=True, exist_ok=True)
if sys.platform == 'win32':
    assert platform.machine().lower() in ('amd64', 'x86_64')
    filename = f'exiftool-{VERSION}_64.zip'
    expected = '44b512b25af500724ba579d0a53c8fc5851628b692dd5e5d94ae4a15c2cba9ec'
elif sys.platform == 'darwin':
    # The Mac download is the Perl distribution: the same files run on Apple Silicon and Intel.
    filename = f'Image-ExifTool-{VERSION}.tar.gz'
    expected = '668ea3acececb7235fbd0f4900e72d5f12c9b07e5c778fd36cb1e9b5828fd65a'
else:
    raise SystemExit('Desktop packages are built only on macOS and Windows')
archive = root / 'build' / filename
subprocess.run(['curl', '--fail', '--location', '--retry', '3', '--output', str(archive),
                f'https://sourceforge.net/projects/exiftool/files/{filename}/download'], check=True)
assert hashlib.sha256(archive.read_bytes()).hexdigest() == expected, 'ExifTool checksum mismatch'
unpacked = root / 'build' / 'exiftool-unpacked'
unpacked.mkdir(exist_ok=True)
if sys.platform == 'win32':
    with zipfile.ZipFile(archive) as bundle:
        for name in bundle.namelist():
            assert (unpacked / name).resolve().is_relative_to(unpacked.resolve())
        bundle.extractall(unpacked)
    source = unpacked / f'exiftool-{VERSION}_64'
    shutil.copy2(source / 'exiftool(-k).exe', directory / 'exiftool.exe')
    shutil.copytree(source / 'exiftool_files', directory / 'exiftool_files', dirs_exist_ok=True)
    shutil.copy2(source / 'exiftool_files' / 'LICENSE', directory / 'LICENSE')
else:
    with tarfile.open(archive) as bundle:
        bundle.extractall(unpacked, filter='data')
    source = unpacked / f'Image-ExifTool-{VERSION}'
    shutil.copy2(source / 'exiftool', directory / 'exiftool')
    shutil.copytree(source / 'lib', directory / 'lib', dirs_exist_ok=True)
    shutil.copy2(source / 'README', directory / 'LICENSE')
    (directory / 'exiftool').chmod(0o755)
print('Verified ExifTool', VERSION, 'for', platform.machine())
