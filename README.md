[Русская версия](README.ru.md)

# Godot Check

Godot Check reads a Godot 4 project folder and reports broken links, wrong case paths, unused and heavy files, duplicates and import orphans. It only reads: nothing in the project is ever changed or deleted.

![Godot Check main window](docs/screenshot.png)

## Run

Download the archive from the releases page, unpack it and run `GodotCheck.exe`. The window opens in English, the `EN / RU` switcher in the sidebar switches immediately. Press "Open project", choose the folder with `project.godot` inside, and wait for the scan.

From source, with Python 3.11 or newer:

```powershell
$env:PYTHONPATH = "src"
python -m godotcheck
```

Pillow is needed for image dimensions, install it with `pip install Pillow` or `pip install -r requirements.txt`. Useful flags: `--demo` builds an invented mini project in a temporary folder and shows its report, `--serve-only` prints the local address and serves without a window.

## What it checks

- **Broken links**: `res://` and `uid://` references in scenes, resources, scripts, `project.godot` and export presets that do not exist on disk.
- **Case mismatches**: a path that only differs from the real file name by case. Fine on Windows, broken on Linux and web exports.
- **Unused files**: pictures, audio, models, scenes, fonts, shaders and scripts with no reference by path or uid. The main scene, autoloads, the icon, export presets, `class_name` scripts and scripts attached in scenes count as used. Files under a dynamic load prefix get a separate "possibly used" hint instead of an unused warning. The `addons/` folder is skipped by default (a setting), `.godot/` and `.git/` are never scanned.
- **Heavy files**: images over the side limit (default 2048 px, adjustable), non power of two texture sizes, WAV files over the length limit (default 30 seconds, OGG suggested), plus the 20 largest files and total size by type.
- **Duplicates**: files with identical content hashes.
- **Import orphans**: `.import` files without their source, `.uid` files without their script, and importable sources without an `.import` file once the project was opened in the editor.
- **Portability**: spaces, uppercase letters and non ASCII characters in paths, paths over 200 characters, and a `.gitignore` without `.godot/`.

Every finding has a severity (error, warning, hint), a check code, the file, the line where known, and a short explanation of what to do. Use the filters and the search box to narrow the table down. "Copy path" copies the project relative path, "Show in folder" opens Explorer at the file. "Save report" writes a Markdown or JSON report into a folder you pick; saving inside the scanned project is refused, so a scan can never dirty the project it checked.

Paths with `..` that escape the project are reported as unsafe and never followed. Symlinks and Windows junctions are not traversed, and text is only read from known text extensions up to 5 MB per file.

## What it cannot do

- Dynamically built paths are invisible: `"res://art/" + name` is reported only through the prefix status for files under that prefix, the individual files cannot be matched.
- Binary resources (`RSRC` scenes and resources) are not parsed. They are reported as skipped, not as checked.
- Godot 3 projects are not supported: the scan stops with an `unsupported_project` error instead of pretending to check them.
- It is not a GDScript parser: references are found by `res://` and `uid://` strings in text files, and code that loads resources in unusual ways may be missed or misread.
- It does not replace running the project in the Godot editor. Editor only problems (script errors, autoload order, export templates) are out of scope.

## Build

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1
```

The script creates a virtual environment, builds `dist\GodotCheck\GodotCheck.exe` with PyInstaller and packs `dist\GodotCheck-v1.0-win64.zip` with `LICENSE`, `THIRD_PARTY.md` and the license texts inside.

## Tests

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

Tests build synthetic projects in temporary folders. One test hashes the whole tree before and after a scan and requires byte for byte equality.
