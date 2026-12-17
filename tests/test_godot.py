import hashlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PIL import Image

from godotcheck.core import ScanError, report_markdown, scan_project

PROJECT_GODOT = """config_version=5

[application]

config/name="Testy"
run/main_scene="res://scenes/main.tscn"
config/icon="res://icon.png"

[autoload]

Boot="*res://scripts/boot.gd"
"""

MAIN_TSCN = """[gd_scene format=3]

[ext_resource type="Texture2D" path="res://art/hero.png" id="1"]
[ext_resource type="Script" path="res://scripts/player.gd" id="2"]

[node]
name = "Main"
"""


def write(root: Path, rel: str, text: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def png(root: Path, rel: str, size=(64, 64), color=(200, 80, 80, 255)) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", size, color).save(target)
    return target


def wav(root: Path, rel: str, seconds: int) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(1)
        handle.setframerate(8000)
        handle.writeframes(bytes([128]) * 8000 * seconds)
    return target


def base_project(root: Path) -> Path:
    write(root, "project.godot", PROJECT_GODOT)
    write(root, "scenes/main.tscn", MAIN_TSCN)
    write(root, "scripts/player.gd", "extends Node2D\n")
    write(root, "scripts/boot.gd", "extends Node\n")
    write(root, "scripts/player.gd.uid", "uid://aaaaplayer001\n")
    png(root, "icon.png", (128, 128))
    png(root, "art/hero.png", (512, 256))
    write(root, "art/hero.png.import", '[remap]\nuid="uid://aaaahero00001"\npath="res://.godot/imported/hero.ctex"\n')
    return root


def codes(result, code):
    return [f for f in result["findings"] if f["code"] == code]


def tree_hashes(root: Path):
    out = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            out[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        base_project(self.root)

    def test_broken_link_by_path_and_uid(self):
        write(
            self.root,
            "scenes/main.tscn",
            MAIN_TSCN
            + '\n[ext_resource type="Texture2D" path="res://art/missing.png" id="9"]\n'
            + '[ext_resource type="Script" uid="uid://nonexistent99" path="res://scripts/player.gd" id="10"]\n',
        )
        result = scan_project(self.root)
        broken = codes(result, "broken_link")
        self.assertEqual(len(broken), 1)
        self.assertEqual(broken[0]["params"]["ref"], "res://art/missing.png")
        self.assertEqual(len(codes(result, "broken_uid")), 1)

    def test_case_mismatch_is_warning_not_broken(self):
        write(
            self.root,
            "scenes/level.tscn",
            '[gd_scene format=3]\n[ext_resource type="Texture2D" path="res://ART/Hero.PNG" id="1"]\n',
        )
        result = scan_project(self.root)
        mismatches = codes(result, "case_mismatch")
        self.assertEqual(len(mismatches), 1)
        self.assertEqual(mismatches[0]["severity"], "warning")
        self.assertEqual(mismatches[0]["params"]["actual"], "art/hero.png")
        self.assertFalse(codes(result, "broken_link"))

    def test_unused_and_referenced_files(self):
        png(self.root, "art/unused_banner.png", (128, 64))
        result = scan_project(self.root)
        unused = {f["file"] for f in codes(result, "unused_file")}
        self.assertIn("art/unused_banner.png", unused)
        self.assertNotIn("art/hero.png", unused)
        self.assertNotIn("scripts/player.gd", unused)

    def test_entrypoints_count_as_used(self):
        result = scan_project(self.root)
        unused = {f["file"] for f in codes(result, "unused_file")}
        self.assertNotIn("scenes/main.tscn", unused)  # main scene
        self.assertNotIn("scripts/boot.gd", unused)  # autoload
        self.assertNotIn("icon.png", unused)  # application icon

    def test_dynamic_prefix_maybe_used(self):
        png(self.root, "art/generated/enemy_01.png", (64, 64))
        write(
            self.root,
            "scripts/spawner.gd",
            "extends Node\nfunc spawn(n):\n\treturn load(\"res://art/generated/\" + n)\n",
        )
        result = scan_project(self.root)
        maybe = {f["file"] for f in codes(result, "maybe_used_dynamic")}
        unused = {f["file"] for f in codes(result, "unused_file")}
        self.assertIn("art/generated/enemy_01.png", maybe)
        self.assertNotIn("art/generated/enemy_01.png", unused)

    def test_addons_skipped_unless_enabled(self):
        png(self.root, "addons/cool/tool.png", (64, 64))
        skipped = scan_project(self.root, {"skip_addons": True})
        self.assertNotIn("addons/cool/tool.png", {f["file"] for f in codes(skipped, "unused_file")})
        included = scan_project(self.root, {"skip_addons": False})
        self.assertIn("addons/cool/tool.png", {f["file"] for f in codes(included, "unused_file")})

    def test_heavy_and_non_pow2_images(self):
        png(self.root, "art/huge.png", (3000, 1000))
        write(self.root, "scenes/main.tscn", MAIN_TSCN + '[ext_resource type="Texture2D" path="res://art/huge.png" id="7"]\n')
        result = scan_project(self.root)
        heavy = codes(result, "heavy_image")
        self.assertEqual(len(heavy), 1)
        self.assertEqual(heavy[0]["params"]["width"], 3000)
        self.assertTrue(codes(result, "non_pow2_texture"))

    def test_unreadable_image_does_not_crash(self):
        broken = self.root / "art" / "broken.png"
        broken.write_bytes(b"definitely not a png")
        result = scan_project(self.root)
        self.assertTrue(any(f["file"] == "art/broken.png" for f in codes(result, "unreadable_image")))

    def test_heavy_wav(self):
        wav(self.root, "audio/ambience.wav", 35)
        write(self.root, "scenes/main.tscn", MAIN_TSCN + '[ext_resource type="AudioStream" path="res://audio/ambience.wav" id="8"]\n')
        result = scan_project(self.root)
        heavy = codes(result, "heavy_wav")
        self.assertEqual(len(heavy), 1)
        self.assertGreater(heavy[0]["params"]["seconds"], 30)

    def test_duplicates_by_hash(self):
        (self.root / "art" / "hero_copy.png").write_bytes((self.root / "art" / "hero.png").read_bytes())
        result = scan_project(self.root)
        duplicates = codes(result, "duplicate_files")
        self.assertEqual(len(duplicates), 1)
        self.assertIn("hero_copy.png", duplicates[0]["params"]["others"] + duplicates[0]["file"])

    def test_import_orphans(self):
        write(self.root, "art/ghost.png.import", '[remap]\npath="res://.godot/imported/ghost.ctex"\n')
        write(self.root, "scripts/ghost.gd.uid", "uid://aaaaghost0001\n")
        result = scan_project(self.root)
        self.assertTrue(codes(result, "orphan_import"))
        self.assertTrue(codes(result, "orphan_uid"))

    def test_missing_import_when_editor_used(self):
        png(self.root, "art/noimport.png", (64, 64))
        result = scan_project(self.root)
        missing = {f["file"] for f in codes(result, "missing_import")}
        self.assertIn("art/noimport.png", missing)
        self.assertNotIn("art/hero.png", missing)

    def test_godot3_unsupported(self):
        write(self.root, "project.godot", "config_version=4\n")
        result = scan_project(self.root)
        self.assertTrue(result["unsupported"])
        self.assertEqual(result["findings"][0]["code"], "unsupported_project")
        self.assertEqual(result["stats"]["files_checked"], 0)

    def test_project_unchanged_byte_for_byte(self):
        before = tree_hashes(self.root)
        scan_project(self.root)
        after = tree_hashes(self.root)
        self.assertEqual(before, after)

    def test_forbidden_roots_rejected(self):
        from godotcheck.core import check_root

        with self.assertRaises(ScanError):
            check_root(Path.home())
        with self.assertRaises(ScanError):
            check_root(Path(Path.home().anchor))

    def test_unsafe_parent_path(self):
        write(
            self.root,
            "scenes/evil.tscn",
            '[gd_scene format=3]\n[ext_resource type="Texture2D" path="res://../outside.png" id="1"]\n',
        )
        result = scan_project(self.root)
        self.assertTrue(codes(result, "unsafe_path"))
        self.assertFalse(any(f["params"].get("ref") == "res://../outside.png" for f in codes(result, "broken_link")))

    def test_cyrillic_and_space_paths(self):
        target = png(self.root, "арт/мой файл.png", (64, 64))
        write(
            self.root,
            "scenes/main.tscn",
            MAIN_TSCN + '[ext_resource type="Texture2D" path="res://арт/мой файл.png" id="11"]\n',
        )
        result = scan_project(self.root)
        self.assertFalse(any(f["params"].get("ref") == "res://арт/мой файл.png" for f in codes(result, "broken_link")))
        files = {f["file"] for f in codes(result, "path_space")}
        self.assertIn("арт/мой файл.png", files)
        self.assertIn("арт/мой файл.png", {f["file"] for f in codes(result, "path_non_ascii")})

    def test_junction_not_followed(self):
        outside = Path(tempfile.mkdtemp())
        write(outside, "secret.tscn", '[gd_scene format=3]\n[ext_resource type="Texture2D" path="res://art/nowhere.png" id="1"]\n')
        link = self.root / "linked"
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
            capture_output=True,
            text=True,
        )
        if created.returncode != 0 or not link.exists():
            self.skipTest("junction creation not available here")
        result = scan_project(self.root)
        self.assertFalse(any("linked" in f["file"] for f in result["findings"]))
        self.assertFalse(any("nowhere.png" in str(f["params"]) for f in codes(result, "broken_link")))

    def test_gitignore_without_godot_folder(self):
        result = scan_project(self.root)
        self.assertTrue(any(f["code"] == "gitignore_missing" for f in result["findings"]))
        write(self.root, ".gitignore", "*.tmp\n")
        result2 = scan_project(self.root)
        self.assertTrue(any(f["code"] == "gitignore_godot_missing" for f in result2["findings"]))
        write(self.root, ".gitignore", ".godot/\n")
        result3 = scan_project(self.root)
        self.assertFalse(any(f["code"].startswith("gitignore") for f in result3["findings"]))

    def test_big_project_scans_fast(self):
        root = Path(tempfile.mkdtemp())
        base_project(root)
        for index in range(3000):
            write(root, f"gen/shader_{index}.gdshader", "shader_type spatial;\nvoid fragment() {}\n")
        started = time.time()
        result = scan_project(root)
        elapsed = time.time() - started
        self.assertLess(elapsed, 15)
        self.assertGreaterEqual(result["stats"]["files_checked"], 3000)

    def test_report_markdown_both_languages(self):
        result = scan_project(self.root)
        english = report_markdown(result, "Demo", "2026-12-17 12:00:00", "en")
        russian = report_markdown(result, "Demo", "2026-12-17 12:00:00", "ru")
        self.assertIn("Godot Check report", english)
        self.assertIn("read only scanning", english)
        self.assertIn("только чтением", russian)

    def test_report_inside_project_rejected(self):
        from godotcheck.app import AppState, build_handlers

        state = AppState(data_dir=Path(tempfile.mkdtemp()))
        state.current_path = self.root
        state.result = scan_project(self.root)
        handlers = build_handlers(state)
        with self.assertRaises(ValueError) as caught:
            handlers["save_report"]({"path": str(self.root / "reports"), "format": "md", "lang": "en"})
        self.assertEqual(str(caught.exception), "folder_not_found")  # reports subfolder does not exist yet
        (self.root / "reports").mkdir(exist_ok=True)
        with self.assertRaises(ValueError) as caught2:
            handlers["save_report"]({"path": str(self.root / "reports"), "format": "md", "lang": "en"})
        self.assertEqual(str(caught2.exception), "report_inside_project")


class UiTests(unittest.TestCase):
    def test_strings_parity(self):
        import re

        text = (Path(__file__).resolve().parents[1] / "src" / "godotcheck" / "web" / "strings.js").read_text(encoding="utf-8")
        en_block = text.split("en: {", 1)[1].split("\n  },", 1)[0]
        ru_block = text.split("ru: {", 1)[1].split("\n  },", 1)[0]
        keys = lambda block: re.findall(r"^\s{4}(\w+):", block, re.M)
        values = lambda block: re.findall(r'^\s{4}\w+: "(.*)",?$', block, re.M)
        self.assertEqual(sorted(keys(en_block)), sorted(keys(ru_block)))
        self.assertGreater(len(keys(en_block)), 50)
        for value in values(en_block) + values(ru_block):
            self.assertTrue(value.strip())

    def test_server_without_token_is_403(self):
        from godotcheck import shell

        web = Path(__file__).resolve().parents[1] / "src" / "godotcheck" / "web"
        server = shell.make_server(web, {}, "tok")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/api/view",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=5)
            self.assertEqual(caught.exception.code, 403)
        finally:
            server.shutdown()


if __name__ == "__main__":
    unittest.main()
