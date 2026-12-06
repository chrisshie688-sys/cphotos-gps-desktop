"""Regenerate checked-in icons from brand.svg; requires rsvg-convert and Pillow."""
from pathlib import Path
import subprocess
from PIL import Image

root=Path(__file__).resolve().parents[1]
assets=root/'assets'
subprocess.run(['rsvg-convert','-w','1024','-h','1024',str(root/'cphotos_gps/workbench/static/brand.svg'),'-o',str(assets/'app-icon.png')],check=True)
with Image.open(assets/'app-icon.png') as source:
    image=source.convert('RGBA')
    image.save(assets/'app-icon.icns')
    image.save(assets/'app-icon.ico',sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])
