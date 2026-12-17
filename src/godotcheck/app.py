# -*- coding: utf-8 -*-
"""Godot Check server: background scans, recent projects, reports outside the project."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import tempfile
import threading
import time
import wave
from pathlib import Path

from . import shell
from .core import ScanError, check_root, report_markdown, scan_project

APP_TITLE = "Godot Check"
DEFAULT_SETTINGS = {"skip_addons": True, "max_image_side": 2048, "wav_max_seconds": 30}


def config_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) / "godot-check" if base else Path.home() / ".godot-check"
    root.mkdir(parents=True, exist_ok=True)
    return root


class AppState:
    def __init__(self, demo: bool = False, data_dir: Path | None = None, opener=None):
        self.demo = demo
        self.dir = Path(data_dir) if data_dir else config_dir()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.dir / "config.json"
        self.opener = opener or self._open_folder
        self.work_dir = Path(tempfile.mkdtemp(prefix="godot-check-"))
        self.settings = dict(DEFAULT_SETTINGS)
        self.recent: list[dict] = []
        if self.config_path.is_file():
            try:
                loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.recent = [r for r in loaded.get("recent") or [] if isinstance(r, dict)]
                    merged = dict(self.settings)
                    merged.update(loaded.get("settings") or {})
                    self.settings = merged
            except (ValueError, OSError):
                pass
        self.current_path: Path | None = None
        self.result: dict | None = None
        self.last_error = ""
        self.job = {"running": False, "progress": 0, "error_code": "", "done": True}
        self.lock = threading.Lock()
        if demo:
            self._install_demo()

    @staticmethod
    def _open_folder(path: Path) -> None:
        if os.name == "nt":
            os.startfile(str(path))  # noqa: S606 - path validated inside the scanned project
        else:
            import subprocess

            subprocess.Popen(["xdg-open", str(path)])

    def save_config(self) -> None:
        tmp = self.config_path.with_name(f".{self.config_path.name}.tmp-{secrets.token_hex(4)}")
        tmp.write_text(
            json.dumps({"recent": self.recent[:8], "settings": self.settings}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, self.config_path)

    def _remember(self, path: Path) -> None:
        entry = {"path": str(path), "label": path.name, "ts": int(time.time())}
        self.recent = [entry] + [r for r in self.recent if r.get("path") != str(path)]
        self.recent = self.recent[:8]
        self.save_config()

    # -- scanning ------------------------------------------------------------------
    def start_scan(self, path: Path, settings: dict | None = None) -> None:
        root = check_root(path)  # may raise ScanError synchronously for forbidden roots
        if settings:
            merged = dict(self.settings)
            merged.update(settings)
            self.settings = _clean_settings(merged)
            self.save_config()
        with self.lock:
            if self.job["running"]:
                raise ValueError("job_busy")
            self.job = {"running": True, "progress": 0, "error_code": "", "done": False}
            self.current_path = root
            self.last_error = ""
        self._remember(root)

        def progress(done: int, total: int) -> None:
            with self.lock:
                self.job["progress"] = int(100 * done / max(1, total))

        def target() -> None:
            try:
                result = scan_project(root, dict(self.settings), progress=progress)
                with self.lock:
                    self.result = result
                    self.job.update({"running": False, "done": True, "progress": 100})
            except ScanError as error:
                with self.lock:
                    self.job.update({"running": False, "done": True, "error_code": error.code})
                    self.last_error = error.code
            except Exception:
                with self.lock:
                    self.job.update({"running": False, "done": True, "error_code": "job_failed"})
                    self.last_error = "job_failed"

        threading.Thread(target=target, daemon=True).start()

    def view(self) -> dict:
        with self.lock:
            return {
                "recent": list(self.recent),
                "settings": dict(self.settings),
                "job": dict(self.job),
                "result": self.result,
                "project": (
                    {"label": self.current_path.name, "path": str(self.current_path)}
                    if self.current_path
                    else None
                ),
                "load_error": self.last_error,
                "is_demo": self.demo,
            }

    # -- demo ------------------------------------------------------------------------
    def _install_demo(self) -> None:
        project = make_demo_project(self.work_dir / "demo-project")
        self.current_path = project
        self.result = scan_project(project, dict(self.settings))
        self._remember(project)


def _clean_settings(raw: dict) -> dict:
    settings = dict(DEFAULT_SETTINGS)
    if "skip_addons" in raw:
        settings["skip_addons"] = bool(raw["skip_addons"])
    try:
        settings["max_image_side"] = max(64, min(16384, int(raw.get("max_image_side") or 2048)))
    except (TypeError, ValueError):
        pass
    try:
        settings["wav_max_seconds"] = max(1, min(600, int(float(raw.get("wav_max_seconds") or 30))))
    except (TypeError, ValueError):
        pass
    return settings


def build_handlers(state: AppState) -> dict:
    def get_view(body: dict) -> dict:
        return state.view()

    def pick_folder(body: dict) -> dict:
        return {"path": shell.pick_folder(str(body.get("title") or "Folder"))}

    def pick_project(body: dict) -> dict:
        path = shell.pick_folder(str(body.get("title") or "Project folder"))
        if not path:
            return {}
        state.start_scan(Path(path), body.get("settings") or None)
        return {}

    def open_path(body: dict) -> dict:
        raw = str(body.get("path") or "")
        if not raw:
            raise ValueError("folder_not_found")
        state.start_scan(Path(raw), body.get("settings") or None)
        return {}

    def rescan(body: dict) -> dict:
        if state.current_path is None:
            raise ValueError("no_project")
        state.start_scan(state.current_path, body.get("settings") or None)
        return {}

    def remove_recent(body: dict) -> dict:
        raw = str(body.get("path") or "")
        state.recent = [r for r in state.recent if r.get("path") != raw]
        state.save_config()
        return {}

    def save_report(body: dict) -> dict:
        fmt = str(body.get("format") or "md")
        if fmt not in ("md", "json"):
            raise ValueError("bad_format")
        out_dir = Path(str(body.get("path") or "")).resolve()
        if not out_dir.is_dir():
            raise ValueError("folder_not_found")
        if state.result is None or state.current_path is None:
            raise ValueError("no_scan")
        try:
            out_dir.relative_to(state.current_path.resolve())
            raise ValueError("report_inside_project")
        except ValueError as error:
            if str(error) == "report_inside_project":
                raise
        lang = str(body.get("lang") or "en")
        when = time.strftime("%Y-%m-%d %H:%M:%S")
        if fmt == "json":
            content = json.dumps(
                {"project": str(state.current_path), "generated": when, **state.result},
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8")
            logical = "godot-check-report.json"
        else:
            content = report_markdown(state.result, state.current_path.name, when, lang).encode("utf-8")
            logical = "godot-check-report.md"
        stem = Path(logical).stem
        suffix_number = 1
        while True:
            name = logical if suffix_number == 1 else f"{stem}_{suffix_number}{Path(logical).suffix}"
            target = out_dir / name
            if not target.exists():
                break
            suffix_number += 1
        tmp = out_dir / f".{name}.tmp-{secrets.token_hex(4)}"
        try:
            tmp.write_bytes(content)
            os.replace(tmp, target)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise ValueError("output_failed")
        return {"file": name}

    def show_in_folder(body: dict) -> dict:
        rel = str(body.get("file") or "")
        if state.current_path is None or ".." in Path(rel).parts or Path(rel).is_absolute():
            raise ValueError("bad_path")
        target = (state.current_path / rel).resolve()
        try:
            target.relative_to(state.current_path.resolve())
        except ValueError:
            raise ValueError("bad_path")
        if not target.exists():
            raise ValueError("folder_not_found")
        folder = target if target.is_dir() else target.parent
        state.opener(folder)
        return {"ok": True}

    return {
        "view": get_view,
        "pick_folder": pick_folder,
        "pick_project": pick_project,
        "open_path": open_path,
        "rescan": rescan,
        "remove_recent": remove_recent,
        "save_report": save_report,
        "show_in_folder": show_in_folder,
    }


def _solid_png(path: Path, size: tuple[int, int], color: tuple[int, int, int, int]) -> None:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", size, color).save(path)


def _wav(path: Path, seconds: int, rate: int = 8000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(1)
        handle.setframerate(rate)
        handle.writeframes(bytes([128]) * rate * seconds)


def make_demo_project(base: Path) -> Path:
    root = base
    (root / "scenes").mkdir(parents=True, exist_ok=True)
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    (root / "art" / "generated").mkdir(parents=True, exist_ok=True)
    (root / "audio").mkdir(parents=True, exist_ok=True)
    (root / "addons" / "cool_tool").mkdir(parents=True, exist_ok=True)

    def write(rel: str, text: str) -> Path:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    write(
        "project.godot",
        "; Engine configuration file.\n"
        "config_version=5\n\n"
        "[application]\n\n"
        'config/name="Demo Crossing"\n'
        'run/main_scene="res://scenes/main.tscn"\n'
        'config/features=PackedStringArray("4.3", "Forward Plus")\n'
        'config/icon="res://icon.png"\n\n'
        "[autoload]\n\n"
        'Boot="*res://scripts/boot.gd"\n',
    )
    write(
        "scenes/main.tscn",
        '[gd_scene load_steps=4 format=3 uid="uid://demomainscene1"]\n\n'
        '[ext_resource type="Texture2D" uid="uid://demohero00001" path="res://art/hero.png" id="1"]\n'
        '[ext_resource type="Script" path="res://scripts/player.gd" id="2"]\n'
        '[ext_resource type="Texture2D" path="res://art/MISSING.png" id="3"]\n\n'
        "[node]\n"
        'name = "Main"\n'
        "texture = ExtResource(\"1\")\n"
        "script = ExtResource(\"2\")\n",
    )
    write(
        "scenes/level_2.tscn",
        '[gd_scene format=3]\n\n'
        '[ext_resource type="Texture2D" path="res://ART/Hero.png" id="1"]\n\n'
        "[node]\n"
        'name = "Level2"\n'
        "texture = ExtResource(\"1\")\n",
    )
    write(
        "scripts/player.gd",
        "class_name Player\n"
        "extends Node2D\n\n"
        "func _ready() -> void:\n"
        '\tvar enemy = load("res://art/generated/" + enemy_name)\n',
    )
    write("scripts/player.gd.uid", "uid://demohero00002\n")
    write(
        "scripts/boot.gd",
        "extends Node\n\n"
        "func _ready() -> void:\n"
        '\tpreload("res://scenes/main.tscn")\n',
    )
    write(
        "scripts/unused_gadget.gd",
        "extends Node\n# Nobody references this script.\n",
    )
    write("scripts/ghost.gd.uid", "uid://demoghost0003\n")
    write(
        "export_presets.cfg",
        '[preset.0]\n\n'
        'name="Web"\n'
        'export_path="../build/web/index.html"\n'
        'icon="res://icon.png"\n',
    )
    write(".gitignore", "# Godot\n*.tmp\n")
    write("art/ghost.png.import", '[remap]\n\nimporter="texture"\npath="res://.godot/imported/ghost.png-abc.ctex"\n')
    write("art/hero.png.import", '[remap]\n\nimporter="texture"\nuid="uid://demohero00001"\npath="res://.godot/imported/hero.png-def.ctex"\n')
    write(
        "resources/refs.tres",
        '[gd_resource type="Resource" format=3]\n\n'
        "[resource]\n"
        'missing_uid = "uid://demomissing99"\n',
    )

    _solid_png(root / "icon.png", (128, 128), (240, 200, 80, 255))
    _solid_png(root / "art" / "hero.png", (512, 256), (90, 180, 255, 255))
    _solid_png(root / "art" / "HeroBig.png", (2600, 900), (255, 120, 90, 255))
    _solid_png(root / "art" / "odd.png", (300, 200), (120, 255, 140, 255))
    _solid_png(root / "art" / "unused_banner.png", (256, 128), (200, 200, 210, 255))
    _solid_png(root / "art" / "generated" / "enemy_01.png", (128, 128), (255, 90, 90, 255))
    _solid_png(root / "art" / "generated" / "enemy_02.png", (128, 128), (90, 255, 90, 255))
    _solid_png(root / "art" / "my texture.png", (128, 64), (255, 220, 120, 255))
    _solid_png(root / "art" / "noimport.png", (128, 64), (180, 180, 255, 255))
    (root / "art" / "hero_copy.png").write_bytes((root / "art" / "hero.png").read_bytes())
    (root / "art" / "broken.png").write_bytes(b"this is not really a png")
    _wav(root / "audio" / "click.wav", 1)
    _wav(root / "audio" / "ambience.wav", 35)
    (root / "audio" / "unused_jingle.ogg").write_bytes(b"OggS demo placeholder bytes")
    _solid_png(root / "addons" / "cool_tool" / "tool_icon.png", (64, 64), (160, 160, 160, 255))
    write("resources/refs.tres", '[gd_resource type="Resource" format=3]\n\n[resource]\nmissing_uid = "uid://demomissing99"\n')
    write(
        "scenes/level_2.tscn",
        '[gd_scene format=3]\n\n[ext_resource type="Texture2D" path="res://ART/Hero.png" id="1"]\n\n[node]\nname = "Level2"\ntexture = ExtResource("1")\n',
    )
    return root


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="godotcheck")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--serve-only", action="store_true")
    parser.add_argument("--data-dir", default="", help="override the config directory (used by tests)")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir) if args.data_dir else None
    state = AppState(demo=args.demo, data_dir=data_dir)
    handlers = build_handlers(state)
    web_dir = Path(__file__).resolve().parent / "web"

    if args.serve_only:
        settings_path = (data_dir or config_dir()) / "lang.txt"
        full_handlers = {"lang": shell.language_handler(settings_path), **handlers}
        token = secrets.token_urlsafe(24)
        server = shell.make_server(web_dir, full_handlers, token)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"http://127.0.0.1:{server.server_port}/?t={token}", flush=True)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
    else:
        shell.run(web_dir, handlers, title=APP_TITLE)


if __name__ == "__main__":
    main()
