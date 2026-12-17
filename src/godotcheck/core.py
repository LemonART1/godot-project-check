# -*- coding: utf-8 -*-
"""Read only Godot 4 project scanner. Pure logic, no UI, never writes to the project."""
from __future__ import annotations

import hashlib
import os
import re
import wave
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

TEXT_EXTENSIONS = {
    ".tscn", ".tres", ".gd", ".gdshader", ".shader", ".cfg", ".import",
    ".godot", ".uid", ".gdignore", ".txt", ".md", ".json", ".csv", ".toml",
}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".svg", ".tga", ".hdr", ".exr"}
AUDIO_EXTENSIONS = {".wav", ".ogg", ".mp3"}
MODEL_EXTENSIONS = {".glb", ".gltf", ".obj", ".fbx", ".dae", ".blend", ".mesh", ".res", ".scn"}
SCENE_EXTENSIONS = {".tscn", ".scn"}
FONT_EXTENSIONS = {".ttf", ".otf", ".woff", ".woff2", ".fnt"}
SHADER_EXTENSIONS = {".gdshader", ".shader", ".gdshaderinc"}
SCRIPT_EXTENSIONS = {".gd", ".cs"}
RESOURCE_EXTENSIONS = {".tres", ".material", ".theme"}
ASSET_EXTENSIONS = (
    IMAGE_EXTENSIONS | AUDIO_EXTENSIONS | MODEL_EXTENSIONS | SCENE_EXTENSIONS
    | FONT_EXTENSIONS | SHADER_EXTENSIONS | SCRIPT_EXTENSIONS | RESOURCE_EXTENSIONS
)
IMPORTABLE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".svg", ".wav", ".ogg", ".mp3", ".ttf", ".otf", ".glb", ".gltf", ".obj"}
SKIP_DIRS_ALWAYS = {".godot", ".git"}
MAX_TEXT_BYTES = 5 * 1024 * 1024
MAX_PATH_LENGTH = 200

SEVERITY_BY_CODE = {
    "unsupported_project": "error",
    "broken_link": "error",
    "broken_uid": "error",
    "unsafe_path": "error",
    "case_mismatch": "warning",
    "unused_file": "warning",
    "heavy_image": "warning",
    "heavy_wav": "warning",
    "orphan_import": "warning",
    "orphan_uid": "warning",
    "maybe_used_dynamic": "hint",
    "non_pow2_texture": "hint",
    "duplicate_files": "hint",
    "missing_import": "hint",
    "unreadable_image": "hint",
    "binary_resource": "hint",
    "path_space": "hint",
    "path_uppercase": "hint",
    "path_non_ascii": "hint",
    "path_too_long": "hint",
    "gitignore_godot_missing": "hint",
    "gitignore_missing": "hint",
}
KIND_BY_CODE = {
    "unsupported_project": "other",
    "broken_link": "links",
    "broken_uid": "links",
    "unsafe_path": "links",
    "case_mismatch": "links",
    "unused_file": "unused",
    "maybe_used_dynamic": "unused",
    "heavy_image": "heavy",
    "heavy_wav": "heavy",
    "non_pow2_texture": "heavy",
    "duplicate_files": "duplicates",
    "orphan_import": "orphans",
    "orphan_uid": "orphans",
    "missing_import": "orphans",
    "unreadable_image": "heavy",
    "binary_resource": "other",
    "path_space": "portability",
    "path_uppercase": "portability",
    "path_non_ascii": "portability",
    "path_too_long": "portability",
    "gitignore_godot_missing": "portability",
    "gitignore_missing": "portability",
}

_QUOTED_RES_RE = re.compile(r'"res://([^"\n\r]*)"(\s*\+)?')
_UID_RE = re.compile(r"uid://([a-z0-9]+)")
_CLASS_NAME_RE = re.compile(r"^\s*class_name\s+([A-Za-z_][A-Za-z0-9_]*)", re.M)


class ScanError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class Finding:
    code: str
    file: str
    line: int = 0
    params: dict = field(default_factory=dict)

    @property
    def severity(self) -> str:
        return SEVERITY_BY_CODE.get(self.code, "hint")

    @property
    def kind(self) -> str:
        return KIND_BY_CODE.get(self.code, "other")

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "kind": self.kind,
            "file": self.file,
            "line": self.line,
            "params": self.params,
        }


def _category(extension: str) -> str:
    if extension in IMAGE_EXTENSIONS:
        return "images"
    if extension in AUDIO_EXTENSIONS:
        return "audio"
    if extension in SCENE_EXTENSIONS:
        return "scenes"
    if extension in SCRIPT_EXTENSIONS:
        return "scripts"
    return "other"


def _is_reparse(path: Path) -> bool:
    """True for symlinks and Windows junctions (is_symlink misses junctions)."""
    try:
        attributes = path.lstat().st_file_attributes  # type: ignore[attr-defined]
        return bool(attributes & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except (OSError, AttributeError):
        return path.is_symlink()


def _is_pow2(value: int) -> bool:
    return value > 0 and (value & (value - 1)) == 0


def _forbidden_roots() -> set[Path]:
    roots = {Path.home().resolve(), Path(Path.home().anchor).resolve()}
    for env_name in ("WINDIR", "ProgramFiles", "ProgramFiles(x86)"):
        value = os.environ.get(env_name)
        if value:
            roots.add(Path(value).resolve())
    return roots


def check_root(root: Path) -> Path:
    resolved = root.resolve()
    if resolved in _forbidden_roots() or resolved.parent == resolved:
        raise ScanError("folder_forbidden")
    if not (resolved / "project.godot").is_file():
        raise ScanError("not_a_project")
    return resolved


@dataclass
class _Ref:
    kind: str  # res or uid
    value: str
    file: str
    line: int
    dynamic_prefix: bool = False


def _extract_refs(rel: str, text: str) -> list[_Ref]:
    refs: list[_Ref] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for match in _QUOTED_RES_RE.finditer(line):
            refs.append(_Ref("res", match.group(1), rel, lineno, dynamic_prefix=bool(match.group(2))))
        for match in _UID_RE.finditer(line):
            refs.append(_Ref("uid", match.group(1), rel, lineno))
    return refs


def _read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_TEXT_BYTES:
            return None
        with path.open("rb") as handle:
            magic = handle.read(4)
            if magic == b"RSRC":
                return None
            handle.seek(0)
            return handle.read(MAX_TEXT_BYTES).decode("utf-8", "replace")
    except OSError:
        return None


def _project_version(project_file: Path) -> int | None:
    text = _read_text(project_file)
    if text is None:
        return None
    match = re.search(r"^\s*config_version\s*=\s*(\d+)", text, re.M)
    return int(match.group(1)) if match else None


def _entrypoint_refs(project_text: str) -> list[str]:
    """res paths that count as used even without a scene referencing them."""
    entries: list[str] = []
    section = ""
    for raw_line in project_text.splitlines():
        line = raw_line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line.strip("[]")
            continue
        if section == "autoload":
            match = re.search(r'res://([^"]+)', line)
            if match:
                entries.append(match.group(1))
        if section == "application":
            for key in ("run/main_scene", "config/icon"):
                if line.startswith(key + "="):
                    match = re.search(r'res://([^"]+)', line)
                    if match:
                        entries.append(match.group(1))
    return entries


def _wav_seconds(path: Path) -> float | None:
    try:
        with wave.open(str(path), "rb") as handle:
            rate = handle.getframerate()
            if not rate:
                return None
            return handle.getnframes() / rate
    except (wave.Error, OSError, EOFError):
        return None


def _image_size(path: Path) -> tuple[int, int] | None:
    from PIL import Image

    try:
        with Image.open(path) as image:
            return image.size
    except Exception:
        return None


def _hash_file(path: Path) -> str | None:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def scan_project(root: Path, settings: dict | None = None, progress=None) -> dict:
    """Scan a Godot 4 project folder. Read only: nothing in root is written."""
    settings = settings or {}
    skip_addons = bool(settings.get("skip_addons", True))
    max_image_side = int(settings.get("max_image_side") or 2048)
    wav_max_seconds = float(settings.get("wav_max_seconds") or 30)
    root = check_root(root)

    def report(done: int, total: int) -> None:
        if progress is not None:
            progress(done, total)

    version = _project_version(root / "project.godot")
    if version != 5:
        finding = Finding("unsupported_project", "project.godot", params={"version": str(version or 0)})
        return {
            "unsupported": True,
            "findings": [finding.to_dict()],
            "stats": {"files_checked": 0, "total_bytes": 0, "errors": 1, "entrypoints": 0},
            "by_type": {},
            "top_files": [],
        }

    # ---- walk -----------------------------------------------------------------
    files: list[tuple[str, Path, int]] = []  # rel posix, path, size
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        kept = []
        for dirname in sorted(dirnames):
            if dirname in SKIP_DIRS_ALWAYS:
                continue
            if skip_addons and dirname == "addons" and base == root:
                continue
            candidate = base / dirname
            if _is_reparse(candidate):
                continue
            kept.append(dirname)
        dirnames[:] = kept
        for filename in sorted(filenames):
            path = base / filename
            if _is_reparse(path):
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            files.append((path.relative_to(root).as_posix(), path, size))
    files.sort(key=lambda item: item[0])
    total = max(1, len(files))
    exact_paths = {rel for rel, _p, _s in files}
    lower_map: dict[str, str] = {}
    for rel, _p, _s in files:
        lower_map.setdefault(rel.lower(), rel)

    # ---- read texts, collect refs, uid map, class names -------------------------
    refs: list[_Ref] = []
    uid_to_file: dict[str, str] = {}
    class_scripts: set[str] = set()
    binary_skipped: list[str] = []
    project_text = ""
    texts: dict[str, str] = {}
    for index, (rel, path, _size) in enumerate(files):
        extension = path.suffix.lower()
        is_text_name = extension in TEXT_EXTENSIONS or path.name == "project.godot"
        if is_text_name and path.stat().st_size <= MAX_TEXT_BYTES:
            try:
                with path.open("rb") as handle:
                    head = handle.read(4)
            except OSError:
                head = b""
            if head == b"RSRC":
                binary_skipped.append(rel)
            else:
                text = _read_text(path)
                if text is not None:
                    texts[rel] = text
                    refs.extend(_extract_refs(rel, text))
                    # A scene or resource header declares its own uid, that is a definition not a reference target to resolve elsewhere.
                    header = "\n".join(text.splitlines()[:3])
                    header_match = re.search(r'\[gd_(?:scene|resource)[^\]]*uid="uid://([a-z0-9]+)"', header)
                    if header_match:
                        uid_to_file[header_match.group(1)] = rel
                    if extension == ".uid":
                        match = _UID_RE.search(text)
                        if match:
                            uid_to_file[match.group(1)] = rel[: -len(".uid")]
                    if extension == ".import":
                        match = re.search(r'uid="uid://([a-z0-9]+)"', text)
                        if match:
                            uid_to_file[match.group(1)] = rel[: -len(".import")]
                    if extension == ".gd" and _CLASS_NAME_RE.search(text):
                        class_scripts.add(rel)
                    if path.name == "project.godot":
                        project_text = text
        report(index + 1, total)

    findings: list[Finding] = []
    for rel in binary_skipped:
        findings.append(Finding("binary_resource", rel))

    used: set[str] = set()
    dynamic_prefixes: list[str] = []

    def mark_used(rel_path: str) -> None:
        if rel_path in exact_paths:
            used.add(rel_path)
            return
        actual = lower_map.get(rel_path.lower())
        if actual:
            used.add(actual)

    for entry in _entrypoint_refs(project_text):
        mark_used(unquote(entry))
    for rel in class_scripts:
        used.add(rel)

    def skipped_area(rel_path: str) -> bool:
        if rel_path.startswith(".godot/"):
            return True
        if skip_addons and (rel_path.startswith("addons/") or rel_path == "addons"):
            return True
        return False

    for ref in refs:
        if ref.file == ref.file and ref.kind == "res" and ref.dynamic_prefix:
            dynamic_prefixes.append(unquote(ref.value))
        if ref.kind == "uid":
            target = uid_to_file.get(ref.value)
            if target is None:
                findings.append(Finding("broken_uid", ref.file, ref.line, {"uid": f"uid://{ref.value}"}))
            else:
                mark_used(target)
            continue
        rel_path = unquote(ref.value)
        if ".." in Path(rel_path).parts or rel_path.startswith("/"):
            findings.append(Finding("unsafe_path", ref.file, ref.line, {"ref": f"res://{rel_path}"}))
            continue
        if skipped_area(rel_path):
            continue
        if ref.dynamic_prefix:
            continue
        if rel_path in exact_paths:
            used.add(rel_path)
        elif rel_path.lower() in lower_map:
            actual = lower_map[rel_path.lower()]
            used.add(actual)
            findings.append(
                Finding(
                    "case_mismatch",
                    ref.file,
                    ref.line,
                    {"ref": f"res://{rel_path}", "actual": actual},
                )
            )
        elif rel_path == "" or rel_path.endswith("/"):
            dynamic_prefixes.append(rel_path)
        else:
            findings.append(
                Finding("broken_link", ref.file, ref.line, {"ref": f"res://{rel_path}"})
            )

    # ---- maybe used through dynamic prefixes --------------------------------------
    prefixes = [p.rstrip("/") for p in dynamic_prefixes if p]
    maybe_used: set[str] = set()
    for rel, _p, _s in files:
        for prefix in prefixes:
            if rel == prefix or rel.startswith(prefix + "/"):
                maybe_used.add(rel)
                break

    # ---- unused assets -------------------------------------------------------------
    for rel, path, _size in files:
        if path.suffix.lower() not in ASSET_EXTENSIONS:
            continue
        if rel in used:
            continue
        if rel in maybe_used:
            findings.append(Finding("maybe_used_dynamic", rel))
        else:
            findings.append(Finding("unused_file", rel))

    # ---- heavy files ----------------------------------------------------------------
    by_type: dict[str, dict] = {}
    total_bytes = 0
    top: list[tuple[int, str]] = []
    for rel, path, size in files:
        total_bytes += size
        category = _category(path.suffix.lower())
        bucket = by_type.setdefault(category, {"bytes": 0, "count": 0})
        bucket["bytes"] += size
        bucket["count"] += 1
        top.append((size, rel))
    top.sort(reverse=True)

    for index, (rel, path, _size) in enumerate(files):
        extension = path.suffix.lower()
        if extension in IMAGE_EXTENSIONS and extension not in (".svg", ".hdr", ".exr"):
            size = _image_size(path)
            if size is None:
                findings.append(Finding("unreadable_image", rel))
            else:
                width, height = size
                if max(width, height) > max_image_side:
                    findings.append(
                        Finding("heavy_image", rel, params={"width": width, "height": height, "limit": max_image_side})
                    )
                if not (_is_pow2(width) and _is_pow2(height)):
                    findings.append(
                        Finding("non_pow2_texture", rel, params={"width": width, "height": height})
                    )
        elif extension == ".wav":
            seconds = _wav_seconds(path)
            if seconds is not None and seconds > wav_max_seconds:
                findings.append(
                    Finding("heavy_wav", rel, params={"seconds": round(seconds, 1), "limit": wav_max_seconds})
                )
        report(index + 1, total)

    # ---- duplicates -------------------------------------------------------------------
    by_hash: dict[str, list[str]] = {}
    for rel, path, size in files:
        if size == 0:
            continue
        digest = _hash_file(path)
        if digest:
            by_hash.setdefault(digest, []).append(rel)
    for digest, group in sorted(by_hash.items(), key=lambda item: item[1][0]):
        if len(group) > 1:
            ordered = sorted(group)
            findings.append(
                Finding(
                    "duplicate_files",
                    ordered[0],
                    params={"count": len(ordered), "others": ", ".join(ordered[1:])},
                )
            )

    # ---- orphans -------------------------------------------------------------------------
    has_imports = any(rel.endswith(".import") for rel, _p, _s in files)
    for rel, path, _size in files:
        if rel.endswith(".import"):
            source = rel[: -len(".import")]
            if source not in exact_paths:
                findings.append(Finding("orphan_import", rel, params={"source": source}))
        elif rel.endswith(".uid"):
            script = rel[: -len(".uid")]
            if script not in exact_paths:
                findings.append(Finding("orphan_uid", rel, params={"script": script}))
        elif has_imports and path.suffix.lower() in IMPORTABLE_EXTENSIONS:
            if f"{rel}.import" not in exact_paths:
                findings.append(Finding("missing_import", rel))

    # ---- portability ------------------------------------------------------------------------
    for rel, _path, _size in files:
        if " " in rel:
            findings.append(Finding("path_space", rel))
        if any(char.isupper() for char in rel):
            findings.append(Finding("path_uppercase", rel))
        if any(ord(char) > 127 for char in rel):
            findings.append(Finding("path_non_ascii", rel))
        if len(rel) > MAX_PATH_LENGTH:
            findings.append(Finding("path_too_long", rel, params={"length": len(rel)}))
    gitignore = root / ".gitignore"
    if gitignore.is_file():
        try:
            content = gitignore.read_text(encoding="utf-8", errors="replace")
        except OSError:
            content = ""
        lines = {line.strip() for line in content.splitlines()}
        if ".godot/" not in lines and ".godot" not in lines:
            findings.append(Finding("gitignore_godot_missing", ".gitignore"))
    else:
        findings.append(Finding("gitignore_missing", ".gitignore"))

    findings.sort(key=lambda f: (f.severity != "error", f.severity != "warning", f.file, f.line, f.code))
    severity_rank = {"error": 0, "warning": 1, "hint": 2}
    findings.sort(key=lambda f: (severity_rank[f.severity], f.file, f.line, f.code))

    errors = sum(1 for f in findings if f.severity == "error")
    return {
        "unsupported": False,
        "findings": [finding.to_dict() for finding in findings],
        "stats": {
            "files_checked": len(files),
            "total_bytes": total_bytes,
            "errors": errors,
            "warnings": sum(1 for f in findings if f.severity == "warning"),
            "hints": sum(1 for f in findings if f.severity == "hint"),
            "entrypoints": len(used),
            "maybe_used": len(maybe_used),
            "skip_addons": skip_addons,
        },
        "by_type": by_type,
        "top_files": [{"file": rel, "size": size} for size, rel in top[:20]],
    }


REPORT_STRINGS = {
    "en": {
        "title": "Godot Check report",
        "generated": "Generated: {when}",
        "read_only": "This report was produced by read only scanning. The project was not modified.",
        "summary": "Summary: {errors} errors, {warnings} warnings, {hints} hints, {files} files checked, total size {bytes} bytes.",
        "no_findings": "No findings.",
        "unsupported_project": "Unsupported project (Godot version marker {version}). Only Godot 4.x text projects are checked.",
        "broken_link": "Broken link: {ref} does not exist on disk.",
        "broken_uid": "Broken uid link: {uid} has no file in this project.",
        "unsafe_path": "Unsafe path {ref}: it leaves the project folder with .. and was not followed.",
        "case_mismatch": "Case mismatch: {ref} is stored as {actual}. This breaks on Linux and web exports.",
        "unused_file": "Nothing references this file by path or uid.",
        "maybe_used_dynamic": "Possibly used: a dynamic load prefix may reach this file.",
        "heavy_image": "Large image {width}x{height}, over the {limit} px side limit.",
        "non_pow2_texture": "Texture is not a power of two: {width}x{height}.",
        "heavy_wav": "Long WAV ({seconds} s over the {limit} s limit). Consider OGG.",
        "duplicate_files": "{count} files share the same content. Others: {others}.",
        "orphan_import": "Orphan import file: its source {source} is missing.",
        "orphan_uid": "Orphan uid file: its script {script} is missing.",
        "missing_import": "This importable file has no .import file, although the editor was opened on this project before.",
        "unreadable_image": "Image dimensions could not be read.",
        "binary_resource": "Binary resource, its references were not parsed.",
        "path_space": "Path contains a space.",
        "path_uppercase": "Path contains uppercase letters, risky for Linux and web exports.",
        "path_non_ascii": "Path contains non ASCII characters.",
        "path_too_long": "Path is {length} characters long, over the 200 limit.",
        "gitignore_godot_missing": ".gitignore does not list .godot/.",
        "gitignore_missing": "No .gitignore in the project root.",
    },
    "ru": {
        "title": "Отчёт Godot Check",
        "generated": "Создан: {when}",
        "read_only": "Этот отчёт получен только чтением проекта. Проект не изменялся.",
        "summary": "Итог: ошибок {errors}, предупреждений {warnings}, подсказок {hints}, проверено файлов {files}, общий размер {bytes} байт.",
        "no_findings": "Находок нет.",
        "unsupported_project": "Неподдерживаемый проект (метка версии Godot {version}). Проверяются только текстовые проекты Godot 4.x.",
        "broken_link": "Сломанная ссылка: {ref} нет на диске.",
        "broken_uid": "Сломанная uid-ссылка: {uid} нет такого файла в проекте.",
        "unsafe_path": "Небезопасный путь {ref}: он выходит за папку проекта через .. и не проверялся.",
        "case_mismatch": "Не совпадает регистр: {ref} на диске как {actual}. На Linux и в вебе экспорт сломается.",
        "unused_file": "На этот файл нет ни одной ссылки по пути или по uid.",
        "maybe_used_dynamic": "Возможно используется: сюда может вести динамический префикс загрузки.",
        "heavy_image": "Большая картинка {width}x{height}, больше предела стороны {limit} px.",
        "non_pow2_texture": "Текстура не степень двойки: {width}x{height}.",
        "heavy_wav": "Длинный WAV ({seconds} с при пределе {limit} с). Предложите OGG.",
        "duplicate_files": "Одинаковое содержимое у {count} файлов. Остальные: {others}.",
        "orphan_import": "Сирота импорта: исходника {source} нет.",
        "orphan_uid": "Сирота uid: скрипта {script} нет.",
        "missing_import": "У этого импортируемого файла нет .import, хотя проект уже открывали в редакторе.",
        "unreadable_image": "Не удалось прочитать размеры картинки.",
        "binary_resource": "Бинарный ресурс, его ссылки не разбирались.",
        "path_space": "В пути есть пробел.",
        "path_uppercase": "В пути есть заглавные буквы, на Linux и в вебе опасно.",
        "path_non_ascii": "В пути есть не-ASCII символы.",
        "path_too_long": "Путь длиной {length} символов, больше предела 200.",
        "gitignore_godot_missing": "В .gitignore нет строки .godot/.",
        "gitignore_missing": "В корне проекта нет .gitignore.",
    },
}


def _fill(template: str, params: dict) -> str:
    out = template
    for key, value in params.items():
        out = out.replace("{" + key + "}", str(value))
    return out


def report_markdown(result: dict, project_label: str, when_iso: str, lang: str) -> str:
    strings = REPORT_STRINGS.get(lang, REPORT_STRINGS["en"])
    stats = result.get("stats") or {}
    lines = [
        f"# {strings['title']}",
        "",
        f"Project: {project_label}",
        strings["generated"].format(when=when_iso),
        strings["read_only"],
        "",
        strings["summary"].format(
            errors=stats.get("errors", 0),
            warnings=stats.get("warnings", 0),
            hints=stats.get("hints", 0),
            files=stats.get("files_checked", 0),
            bytes=stats.get("total_bytes", 0),
        ),
        "",
    ]
    findings = result.get("findings") or []
    if not findings:
        lines.append(strings["no_findings"])
    for finding in findings:
        template = strings.get(finding["code"], finding["code"])
        text = _fill(template, finding.get("params") or {})
        location = finding["file"] + (f":{finding['line']}" if finding.get("line") else "")
        lines.append(f"- [{finding['severity']}] `{finding['code']}` {location}: {text}")
    return "\n".join(lines) + "\n"
