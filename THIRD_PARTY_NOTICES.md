# Third-party software

Postround's own code, pictures and icon are under the MIT license (see `LICENSE`). The map
pictures and the logo are drawn by our own scripts (`scripts/make_map_art.py`); no game art is
included.

It uses these projects, each under its own license:

| Project | Used for | License |
| --- | --- | --- |
| [demoparser2](https://github.com/LaihoE/demoparser) | reading CS2 `.dem` files | MIT |
| [PySide6 / Qt for Python](https://www.qt.io/qt-for-python) | the windows | LGPL-3.0 |
| [pandas](https://pandas.pydata.org/), [NumPy](https://numpy.org/), [Polars](https://pola.rs/), [PyArrow](https://arrow.apache.org/) | number crunching | BSD-3-Clause / MIT / Apache-2.0 |
| [Pillow](https://python-pillow.org/) | pictures | MIT-CMU (HPND) |
| [zstandard](https://github.com/indygreg/python-zstandard) | unpacking downloaded demos | BSD-3-Clause |
| [PyInstaller](https://pyinstaller.org/) | building the `.exe` (not shipped as a library) | GPL-2.0 with bootloader exception |

**boiler-writter** ([akiver/boiler-writter](https://github.com/akiver/boiler-writter), MIT) is
not included. Match import downloads it from its GitHub releases the first time it is used.

The installer bundles PySide6/Qt as separate, replaceable DLL files, as the LGPL allows. Qt's
source code is available from https://download.qt.io/.

Counter-Strike, CS2 and Steam are trademarks of Valve Corporation. Postround is not affiliated
with or endorsed by Valve.
