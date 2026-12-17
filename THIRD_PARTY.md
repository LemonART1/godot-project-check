# Third party components

Godot Check uses Pillow at runtime to read image dimensions only. Build
tools are listed as well because their license texts ship inside the release
archive.

| Component | Version | License |
|---|---|---|
| Pillow | 13.0.0 | MIT (HPND since Pillow 9.2) |
| PyInstaller | 6.22.3 | GPL-2.0-or-later with the PyInstaller license exception |
| pyinstaller-hooks-contrib | see `licenses` folder in the archive | MIT / Apache-2.0 |
| Python | the interpreter used for the build, see `licenses/Python-LICENSE.txt` | PSF License |

Exact versions installed for a build are fixed by `requirements.txt` at the
time of building.
