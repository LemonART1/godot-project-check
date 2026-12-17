# Godot Check DONE

## What was built

A read only Godot 4 project scanner (Python, Pillow for image dimensions only, local web UI in Edge via the ui-kit shell). The interface is English by default with an `EN / RU` switcher above the promo plate, all strings in `web/strings.js`.

Screens: recent projects and the open project button in the sidebar, stats on top (errors, warnings, hints, files checked, total size), filters by check kind and severity plus a search box, a findings table with severity badge, check code, file, line, a "what to do" explanation, and Copy path / Show in folder actions per row, size by type and largest files summaries, scan settings (skip addons, image side limit, WAV length limit), and Save report (Markdown or JSON) as the main bottom button. The first run shows an `.empty` state. Scans run in a background thread with a progress bar.

Checks implemented: broken `res://` and `uid://` links from scenes, resources, scripts, `project.godot` and export presets; case mismatches reported as warnings with the Linux and web explanation; unused asset files with main scene, autoloads, icon, export preset references, `class_name` scripts and scene attached scripts counted as used, and files under a dynamic load prefix reported as possibly used instead; heavy images over the side limit, non power of two textures, WAV files over the length limit, the 20 largest files and size by type; duplicate files by content hash; orphan `.import` and `.uid` files and importable sources without an `.import` once the editor was used; portability hints for spaces, uppercase, non ASCII, paths over 200 characters and a missing `.godot/` gitignore line. Godot 3 (`config_version` other than 5) stops with `unsupported_project` and checks nothing else.

## Commands run and their output

Tests (synthetic projects in temporary folders built by the tests):

```
$env:PYTHONPATH="src"
python -m unittest discover -s tests -v
...
Ran 24 tests in 10.030s
OK
```

The 24 tests cover: a broken link by path and by uid, a case mismatch as warning without a broken link, an unused file next to referenced files, main scene, autoload and icon counting as used, a dynamic load prefix giving the possibly used status instead of unused, `addons/` skipped by default and included when the setting is off, a heavy image flagged with its dimensions, an unreadable image producing a hint instead of a crash, a 35 second WAV flagged over the limit, duplicates found by hash, orphan `.import` and `.uid` files, a missing import once the editor was used, Godot 3 returning `unsupported_project` with zero files checked, the whole project tree unchanged byte for byte after a scan (hashes of every file compared before and after), drive root and home folder rejected as scan roots, a path with `..` reported as unsafe and not followed, Cyrillic and space paths resolving without a broken link while still earning their portability hints, a Windows junction not being traversed, gitignore variants, a generated project of over 3000 files scanning within the time budget, report markdown in both languages, saving a report inside the project being refused, `en` and `ru` string parity, and the server answering 403 without a token.

Build and exe verification:

```
powershell -ExecutionPolicy Bypass -File scripts\build.ps1
...
Built G:\Projects\GitHub\godot-project-check\dist\GodotCheck and G:\Projects\GitHub\godot-project-check\dist\GodotCheck-v1.0-win64.zip
BUILD_EXIT=0

.\dist\GodotCheck\GodotCheck.exe --serve-only --demo
page_status=200
```

The archive is 20537373 bytes.

Screenshots were taken with the hidden headless Edge (`--serve-only --demo`) at 1200x780 in English and Russian. What I saw and fixed:

- A false broken uid for the demo scene's own header uid. A `gd_scene` header declares its own uid, so the scanner now registers header uids as definitions; the demo went from 3 errors to the 2 real ones (one broken path, one broken uid).
- The findings table columns were squeezed: the file column wrapped mid word and the explanation column was narrow. The table now has fixed column widths, and the file column still wraps gracefully for long paths.
- The autoload detection initially missed `Boot="*res://..."` because the regex required the quote directly before `res://`. Entrypoint extraction now searches for `res://` anywhere on the line; a test caught this (the autoload script was reported unused before the fix).
- A Windows junction was walked through because `Path.is_symlink()` returns false for junctions in this Python. The scanner now also checks the reparse point file attribute, and the junction test passes.
- Russian labels fit their controls, and the horizontal scroll check stayed clean.

## Decisions made along the way

- Severities: broken links, broken uids, unsafe paths and unsupported projects are errors; case mismatches, unused files, heavy images and WAVs, and orphan sidecars are warnings; possibly used files, non power of two textures, duplicates, missing imports, unreadable images, binary resources and all portability items are hints. The mapping lives in one table in `core.py` and is documented in both READMEs.
- The non power of two check applies to every raster image as a hint, because the scanner cannot tell a 3D texture from a 2D sprite by extension alone. The README says textures in general and DONE records the simplification here.
- References into `.godot/` (the editor import cache) and into a skipped `addons/` are not reported broken: the first is generated content, the second is outside the scanned set by the user's own setting.
- A uid declared in a scene or resource header (`[gd_scene ... uid="uid://..."]`) is registered as defined by that file, so self references are not broken links. Uids from `.uid` sidecars and from `.import` remap lines resolve the same way.
- Dynamic prefixes are detected from a quoted `res://` string immediately followed by `+`, or from a trailing slash path. Files under such a prefix get the possibly used hint.
- The report is written only outside the scanned project (enforced in the save handler, with a dedicated error code and a test), atomically through a temporary file plus replace, and existing report files get a `_2` suffix. Recent projects and settings live in `%LOCALAPPDATA%\godot-check\config.json`.
- Broad roots are refused before scanning: a drive root, the Windows and Program Files folders, and the home folder itself. The project folder itself (with `project.godot`) is expected to sit deeper.
- `TASK.md` is gitignored: it is the work order for this build, not part of the product.

## What did not get verified

- The real window mode was not opened on screen, per the no-window rule. The folder dialog, the Explorer "show in folder" action and clipboard copying were not clicked through in a live window; the path validation behind them is tested, and the page was verified headless from source and from the built exe.
- No real Godot project of the owner's was scanned. All findings come from synthetic projects built by the tests and the demo generator. Real world false positive rates (editor generated files, plugin layouts, unusual `load` patterns) remain unknown until the reviewer runs it on a real project.
- Very large real projects (tens of thousands of files with big binaries) were not timed. The synthetic 3000 file test finishes in this suite's overall 10 seconds including generation, and hashing runs in the background thread, but a 2 GB asset folder will take proportionally longer.

## Known limitations

- Dynamic paths are only detected as prefixes, binary (`RSRC`) resources are skipped and reported as such, Godot 3 stops with `unsupported_project`, and the scanner is not a GDScript parser. Both READMEs state all of this in a "What it cannot do" section.
- It does not replace opening the project in the Godot editor.
- One unreadable image or one huge text file never aborts the scan: oversized texts are skipped silently above 5 MB and unreadable images become a hint.
