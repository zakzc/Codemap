#!/usr/bin/env python3
"""Scan a repo folder and write the `notes` overview (languages + parts) as JSON.

Standard library only. Never executes repo code, never writes inside the repo.
"""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import TypedDict

try:  # Python >= 3.11
    import tomllib
except ImportError:  # pragma: no cover - depends on the interpreter
    tomllib = None  # type: ignore[assignment]

SKIP_DIRS = {
    "node_modules", "target", "dist", "build", ".git", ".venv", "venv",
    "__pycache__", "vendor",
}
MAX_FILE_BYTES = 1024 * 1024
BINARY_PROBE_BYTES = 8 * 1024
GENERATED_PROBE_BYTES = 1024
# Split literals so this file is not flagged as generated when scanning itself.
GENERATED_MARKERS = (("@gener" "ated"), ("DO NOT " "EDIT"))

DISPLAY_LANG = {
    ".ts": "TypeScript", ".tsx": "TypeScript", ".mts": "TypeScript", ".cts": "TypeScript",
    ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".py": "Python",
    ".rs": "Rust",
}


def warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr)


# --- Files ------------------------------------------------------------------


def _is_listable(root: str, rel: str) -> bool:
    """Apply the skip rules: skip dirs, symlinks, big files, binary files."""
    if any(part in SKIP_DIRS for part in rel.split("/")[:-1]):
        return False
    full = os.path.join(root, *rel.split("/"))
    try:
        if os.path.islink(full) or not os.path.isfile(full):
            return False
        if os.path.getsize(full) > MAX_FILE_BYTES:
            return False
        with open(full, "rb") as fh:
            return b"\x00" not in fh.read(BINARY_PROBE_BYTES)
    except OSError:
        return False


def _git_files(root: str) -> list[str] | None:
    try:
        proc = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "ls-files", "--cached", "-z"],
            cwd=root, capture_output=True, check=False,
        )
    except (FileNotFoundError, OSError):
        return None
    if proc.returncode != 0:
        return None
    raw = proc.stdout.decode("utf-8", errors="replace")
    return [p for p in raw.split("\0") if p]


def _walk_files(root: str) -> list[str]:
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [
            d for d in dirnames
            if d not in SKIP_DIRS and not os.path.islink(os.path.join(dirpath, d))
        ]
        rel_dir = os.path.relpath(dirpath, root)
        for name in filenames:
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            found.append(rel.replace(os.sep, "/"))
    return found


def list_files(root: str) -> list[str]:
    """Sorted repo-relative posix paths: git-tracked when possible, else a walk."""
    candidates = _git_files(root)
    if candidates is None:
        warn("not a git repo (or git missing): scanning with os.walk, untracked files included")
        candidates = _walk_files(root)
    return sorted(p for p in set(candidates) if _is_listable(root, p))


# --- Languages ---------------------------------------------------------------


def display_lang(path: str) -> str | None:
    return DISPLAY_LANG.get(os.path.splitext(path)[1].lower())


def count_loc(path: str) -> int:
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return 0
    if not data:
        return 0
    return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)


def _is_generated(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            head = fh.read(GENERATED_PROBE_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return False
    return any(marker in head for marker in GENERATED_MARKERS)


def scan_sources(root: str, files: list[str]) -> list[dict[str, object]]:
    """Source files (known language, not generated) with their line counts."""
    out: list[dict[str, object]] = []
    for rel in files:
        language = display_lang(rel)
        if language is None:
            continue
        full = os.path.join(root, *rel.split("/"))
        if _is_generated(full):
            continue
        out.append({"path": rel, "language": language, "loc": count_loc(full)})
    return out


# --- Packages ----------------------------------------------------------------

MANIFEST_NAMES = {"package.json", "Cargo.toml", "pyproject.toml", "setup.cfg", "setup.py"}
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*")
KEY_VALUE_RE = re.compile(r"^\s*[A-Za-z0-9_.\"'-]+\s*=")


def _is_manifest(name: str) -> bool:
    return name in MANIFEST_NAMES or (name.startswith("requirements") and name.endswith(".txt"))


def find_packages(files: list[str]) -> dict[str, list[str]]:
    """One package per manifest folder: {dir: sorted manifest file names}."""
    found: dict[str, list[str]] = {}
    for rel in files:
        folder, _, name = rel.rpartition("/")
        if _is_manifest(name):
            found.setdefault(folder or ".", []).append(name)
    return {d: sorted(names) for d, names in found.items()}


def package_of(path: str, dirs: list[str]) -> str:
    """Deepest package dir containing `path`; "." when none does."""
    best = "."
    for d in dirs:
        if d != "." and path.startswith(d + "/") and (best == "." or len(d) > len(best)):
            best = d
    return best


# --- Manifests ---------------------------------------------------------------


class Manifest(TypedDict):
    name: str | None
    deps: list[str]
    entries: list[str]  # entrypoint paths relative to the package dir
    scripts: bool  # declares console scripts (pyproject)
    dev_deps: list[str]  # shown in the map's tools, never in the notes overview
    externals: list[tuple[str, str, bool]]  # (ecosystem, name, dev); filled by load_manifest


def _empty_manifest() -> Manifest:
    return {"name": None, "deps": [], "entries": [], "scripts": False, "dev_deps": [], "externals": []}


def _dict_keys(value: object) -> list[str]:
    return [k for k in value if isinstance(k, str)] if isinstance(value, dict) else []


def _req_name(spec: object) -> str | None:
    if not isinstance(spec, str):
        return None
    match = NAME_RE.match(spec.strip())
    return match.group(0).lower() if match else None


def parse_package_json(text: str) -> Manifest:
    data = json.loads(text)
    out = _empty_manifest()
    if not isinstance(data, dict):
        return out
    name = data.get("name")
    out["name"] = name if isinstance(name, str) and name else None
    out["deps"] = _dict_keys(data.get("dependencies")) + _dict_keys(data.get("peerDependencies"))
    out["dev_deps"] = _dict_keys(data.get("devDependencies"))
    entries: list[str] = []
    for key in ("main", "module"):
        if isinstance(data.get(key), str):
            entries.append(data[key])
    bin_ = data.get("bin")
    if isinstance(bin_, str):
        entries.append(bin_)
    elif isinstance(bin_, dict):
        entries.extend(v for v in bin_.values() if isinstance(v, str))
    out["entries"] = [posixpath.normpath(e) for e in entries if e]
    return out


def parse_requirements(text: str) -> Manifest:
    out = _empty_manifest()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("-", "#")):
            continue
        name = _req_name(line)
        if name:
            out["deps"].append(name)
    return out


def _section(line: str) -> str | None:
    match = re.match(r"^\s*\[+\s*([^\]]+?)\s*\]+\s*(#.*)?$", line)
    return match.group(1) if match else None


def _check_toml(text: str) -> None:
    """Cheap structural check for the regex fallback; raises ValueError when malformed."""
    depth = 0
    in_multiline_string = False
    for number, line in enumerate(text.splitlines(), 1):
        if line.count('"""') % 2 or line.count("'''") % 2:
            in_multiline_string = not in_multiline_string
            continue
        stripped = line.strip()
        if in_multiline_string or not stripped or stripped.startswith("#"):
            continue
        if depth == 0 and not (_section(line) is not None or KEY_VALUE_RE.match(line)):
            raise ValueError(f"invalid TOML at line {number}")
        code = re.sub(r"\"[^\"]*\"|'[^']*'|#.*", "", line)
        if depth > 0 or KEY_VALUE_RE.match(line):
            depth += sum(code.count(c) for c in "[{") - sum(code.count(c) for c in "]}")
        if depth < 0:
            raise ValueError(f"invalid TOML at line {number}")
    if depth or in_multiline_string:
        raise ValueError("invalid TOML: unterminated value")


def _pyproject_regex(text: str) -> Manifest:
    _check_toml(text)
    out = _empty_manifest()
    section: str | None = None
    collecting = False
    chunk = ""
    for line in text.splitlines():
        if collecting:
            chunk += "\n" + line
            if "]" in line:
                collecting = False
            continue
        header = _section(line)
        if header is not None:
            section = header
            continue
        if section == "project":
            match = re.match(r"^\s*name\s*=\s*[\"']([^\"']+)[\"']", line)
            if match:
                out["name"] = match.group(1)
            if re.match(r"^\s*dependencies\s*=\s*\[", line):
                chunk = line.split("[", 1)[1]
                collecting = "]" not in line
        elif section == "project.scripts" and re.match(r"^\s*[\w.-]+\s*=", line):
            out["scripts"] = True
        elif section == "tool.poetry.dependencies":
            match = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*=", line)
            if match and match.group(1).lower() != "python":
                out["deps"].append(match.group(1).lower())
    for spec in re.findall(r"[\"']([^\"']+)[\"']", re.sub(r"#.*", "", chunk)):
        name = _req_name(spec)
        if name:
            out["deps"].append(name)
    return out


def parse_pyproject(text: str) -> Manifest:
    if tomllib is None:
        return _pyproject_regex(text)
    data = tomllib.loads(text)
    out = _empty_manifest()
    project = data.get("project") if isinstance(data.get("project"), dict) else {}
    tool = data.get("tool") if isinstance(data.get("tool"), dict) else {}
    poetry = tool.get("poetry") if isinstance(tool.get("poetry"), dict) else {}
    name = project.get("name") or poetry.get("name")
    out["name"] = name if isinstance(name, str) and name else None
    specs = project.get("dependencies")
    for spec in specs if isinstance(specs, list) else []:
        dep = _req_name(spec)
        if dep:
            out["deps"].append(dep)
    out["deps"] += [
        k.lower() for k in _dict_keys(poetry.get("dependencies")) if k.lower() != "python"
    ]
    out["scripts"] = bool(project.get("scripts"))
    return out


def _cargo_regex(text: str) -> Manifest:
    _check_toml(text)
    out = _empty_manifest()
    section: str | None = None
    for line in text.splitlines():
        header = _section(line)
        if header is not None:
            section = header
            if header.startswith("dependencies."):
                out["deps"].append(header[len("dependencies."):])
            continue
        if section == "package":
            match = re.match(r"^\s*name\s*=\s*[\"']([^\"']+)[\"']", line)
            if match:
                out["name"] = match.group(1)
        elif section == "dependencies":
            match = re.match(r"^\s*([A-Za-z0-9_-]+)\s*=", line)
            if match:
                out["deps"].append(match.group(1))
    out["entries"] = ["src/main.rs"]
    return out


def parse_cargo(text: str) -> Manifest:
    if tomllib is None:
        return _cargo_regex(text)
    data = tomllib.loads(text)
    out = _empty_manifest()
    package = data.get("package") if isinstance(data.get("package"), dict) else {}
    name = package.get("name")
    out["name"] = name if isinstance(name, str) and name else None
    out["deps"] = _dict_keys(data.get("dependencies"))
    out["entries"] = ["src/main.rs"]
    return out


ECOSYSTEMS = {"package.json": "npm", "Cargo.toml": "cargo", "pyproject.toml": "pip"}
PARSERS = {
    "package.json": parse_package_json,
    "pyproject.toml": parse_pyproject,
    "Cargo.toml": parse_cargo,
}


def load_manifest(root: str, pkg_dir: str, names: list[str]) -> Manifest:
    """Merge every manifest of one package; unreadable or malformed ones only warn."""
    out = _empty_manifest()
    # Name precedence: package.json, pyproject.toml, Cargo.toml.
    ordered = [n for n in ("package.json", "pyproject.toml", "Cargo.toml") if n in names]
    ordered += [n for n in names if n not in PARSERS and n.startswith("requirements")]
    for name in ordered:
        rel = name if pkg_dir == "." else f"{pkg_dir}/{name}"
        parser = PARSERS.get(name, parse_requirements)
        try:
            with open(os.path.join(root, *rel.split("/")), encoding="utf-8", errors="replace") as fh:
                parsed = parser(fh.read())
        except (OSError, ValueError) as exc:
            warn(f"cannot parse {rel}: {exc}")
            continue
        out["name"] = out["name"] or parsed["name"]
        for dep in parsed["deps"]:
            if dep not in out["deps"]:
                out["deps"].append(dep)
        prefix = "" if pkg_dir == "." else pkg_dir + "/"
        out["entries"] += [prefix + e for e in parsed["entries"]]
        out["scripts"] = out["scripts"] or parsed["scripts"]
        ecosystem = ECOSYSTEMS.get(name, "pip")
        for dev, names_ in ((False, parsed["deps"]), (True, parsed["dev_deps"])):
            for dep in names_:
                if (ecosystem, dep, dev) not in out["externals"]:
                    out["externals"].append((ecosystem, dep, dev))
    return out


# --- Frameworks, roles, libraries, platforms ---------------------------------

FRAMEWORKS = {
    "react": "React", "vue": "Vue", "svelte": "Svelte", "@angular/core": "Angular",
    "next": "Next.js", "@reduxjs/toolkit": "Redux Toolkit",
    "express": "Express", "fastify": "Fastify", "koa": "Koa", "hono": "Hono",
    "@nestjs/core": "NestJS",
    "fastapi": "FastAPI", "flask": "Flask", "django": "Django",
    "axum": "axum", "actix-web": "Actix",
    "tauri": "Tauri", "@tauri-apps/api": "Tauri",
}
UI_FRAMEWORKS = {"React", "Vue", "Svelte", "Angular", "Next.js"}
SERVER_FRAMEWORKS = {
    "Express", "Fastify", "Koa", "Hono", "NestJS", "FastAPI", "Flask", "Django", "axum", "Actix",
}
ENDPOINT_FRAMEWORKS = {"FastAPI", "Flask"}
ENDPOINT_RE = re.compile(r"^\s*@\w+\.(get|post|put|delete|patch|route|websocket)\(", re.MULTILINE)
MAX_LIBRARIES = 12


class Signals(TypedDict):
    frameworks: list[str]
    endpoints: int
    component: bool
    entry: bool


def detect_frameworks(names: list[str]) -> list[str]:
    return sorted({FRAMEWORKS[n] for n in names if n in FRAMEWORKS})


def detect_signals(root: str, pkg_files: list[str], frameworks: list[str], entry: bool) -> Signals:
    endpoints = 0
    if ENDPOINT_FRAMEWORKS.intersection(frameworks):
        for rel in pkg_files:
            if not rel.endswith(".py"):
                continue
            try:
                with open(os.path.join(root, *rel.split("/")), encoding="utf-8", errors="replace") as fh:
                    endpoints += len(ENDPOINT_RE.findall(fh.read()))
            except OSError:
                continue
    component = bool(UI_FRAMEWORKS.intersection(frameworks)) or any(
        rel.endswith((".tsx", ".jsx")) for rel in pkg_files
    )
    return {"frameworks": list(frameworks), "endpoints": endpoints, "component": component, "entry": entry}


def role_of(signals: Signals) -> str:
    frameworks = set(signals["frameworks"])
    if ENDPOINT_FRAMEWORKS.intersection(frameworks) and signals["endpoints"] > 0:
        return "api"
    if SERVER_FRAMEWORKS.intersection(frameworks):
        return "backend"
    if "Tauri" in frameworks:
        return "desktop"
    if signals["component"]:
        return "frontend"
    if signals["entry"]:
        return "library"
    return "other"


def libraries_of(deps: list[str]) -> list[str]:
    return sorted({d for d in deps if d not in FRAMEWORKS})[:MAX_LIBRARIES]


def platforms_of(role: str, languages: list[str]) -> list[str]:
    out: set[str] = set()
    if role == "frontend":
        out.add("Browser")
    if role == "desktop":
        out.add("Desktop")
    if role != "frontend" and ("TypeScript" in languages or "JavaScript" in languages):
        out.add("Node")
    if "Python" in languages:
        out.add("Python")
    if "Rust" in languages:
        out.add("Rust")
    return sorted(out)


# --- Assembly ----------------------------------------------------------------


class NotesLanguage(TypedDict):
    language: str
    files: int
    loc: int


class NotesPart(TypedDict):
    id: str
    name: str
    role: str
    packages: list[str]
    languages: list[str]
    frameworks: list[str]
    libraries: list[str]
    platforms: list[str]


class Notes(TypedDict):
    languages: list[NotesLanguage]
    parts: list[NotesPart]


def _by_loc(totals: dict[str, list[int]]) -> list[str]:
    """Language names sorted by loc desc, then name."""
    return sorted(totals, key=lambda lang: (-totals[lang][1], lang))


def _totals(sources: list[dict[str, object]]) -> dict[str, list[int]]:
    totals: dict[str, list[int]] = {}
    for src in sources:
        entry = totals.setdefault(str(src["language"]), [0, 0])
        entry[0] += 1
        entry[1] += int(src["loc"])  # type: ignore[call-overload]
    return totals


@dataclass
class Analysis:
    root: str
    repo_name: str
    files: list[str]
    sources: list[dict[str, object]]
    packages: dict[str, list[str]]
    manifests: dict[str, Manifest]
    notes: Notes


def analyze(root: str) -> Analysis:
    files = sorted(list_files(root))
    sources = scan_sources(root, files)
    packages = find_packages(files)
    if any(package_of(str(src["path"]), list(packages)) == "." for src in sources):
        packages.setdefault(".", [])
    dirs = list(packages)
    file_set = set(files)
    repo_name = os.path.basename(os.path.abspath(root))

    files_by_pkg: dict[str, list[str]] = {d: [] for d in dirs}
    for rel in files:
        files_by_pkg[package_of(rel, dirs)].append(rel)
    sources_by_pkg: dict[str, list[dict[str, object]]] = {d: [] for d in dirs}
    for src in sources:
        sources_by_pkg[package_of(str(src["path"]), dirs)].append(src)

    parts: list[NotesPart] = []
    manifests: dict[str, Manifest] = {}
    for pkg_dir in sorted(dirs):
        manifest = load_manifest(root, pkg_dir, packages[pkg_dir])
        manifests[pkg_dir] = manifest
        frameworks = detect_frameworks(manifest["deps"])
        entry = manifest["scripts"] or any(e in file_set for e in manifest["entries"])
        role = role_of(detect_signals(root, files_by_pkg[pkg_dir], frameworks, entry))
        languages = _by_loc(_totals(sources_by_pkg[pkg_dir]))
        fallback = repo_name if pkg_dir == "." else posixpath.basename(pkg_dir)
        parts.append({
            "id": f"part:{pkg_dir}",
            "name": manifest["name"] or fallback,
            "role": role,
            "packages": [f"pkg:{pkg_dir}"],
            "languages": languages,
            "frameworks": frameworks,
            "libraries": libraries_of(manifest["deps"]),
            "platforms": platforms_of(role, languages),
        })
    totals = _totals(sources)
    notes: Notes = {
        "languages": [
            {"language": lang, "files": totals[lang][0], "loc": totals[lang][1]}
            for lang in _by_loc(totals)
        ],
        "parts": sorted(parts, key=lambda part: part["id"]),
    }
    return Analysis(root, repo_name, files, sources, packages, manifests, notes)


def build_notes(root: str) -> Notes:
    return analyze(root).notes


# --- Full codemap document ---------------------------------------------------

GENERATOR_NAME = "codemap-notes"
GENERATOR_VERSION = "0.1.0"
EPOCH = "1970-01-01T00:00:00Z"

TOOL_CATEGORIES = {
    "ui": ["react", "react-dom", "vue", "svelte", "@angular/core", "next"],
    "state": ["@reduxjs/toolkit", "redux", "react-redux", "zustand", "mobx", "pinia"],
    "routing": ["react-router", "react-router-dom", "vue-router", "@tanstack/react-router"],
    "data-fetching": ["@tanstack/react-query", "axios", "swr", "@apollo/client", "graphql-request", "requests", "httpx"],
    "http-server": ["express", "fastify", "koa", "hono", "@nestjs/core", "fastapi", "flask", "django",
                    "uvicorn", "starlette", "gunicorn", "axum", "actix-web"],
    "database": ["sqlalchemy", "prisma", "@prisma/client", "pg", "mongoose", "mysql2", "psycopg2", "sqlx", "diesel"],
    "ipc": ["tauri", "@tauri-apps/api"],
    "i18n": ["i18next", "react-i18next"],
    "testing": ["vitest", "jest", "mocha", "pytest", "cypress", "playwright"],
    "build": ["vite", "webpack", "esbuild", "rollup", "parcel", "typescript", "tsup"],
    "styling": ["tailwindcss", "styled-components", "sass", "postcss"],
    "validation": ["zod", "ajv", "yup", "pydantic", "joi"],
    "logging": ["winston", "pino", "loguru", "tracing"],
}
TOOL_BY_NAME = {name: cat for cat, names in TOOL_CATEGORIES.items() for name in names}
TOOL_PREFIXES = (
    ("@testing-library/", "testing"), ("@emotion/", "styling"), ("@vitejs/", "build"),
    ("@types/", "build"), ("@graphql-codegen/", "build"),
)


def category_of(name: str) -> str:
    if name in TOOL_BY_NAME:
        return TOOL_BY_NAME[name]
    return next((cat for prefix, cat in TOOL_PREFIXES if name.startswith(prefix)), "other")


def _git(root: str, *args: str) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", *args],
            cwd=root, capture_output=True, text=True, check=False,
        )
    except OSError:
        return None
    out = proc.stdout.strip()
    return out if proc.returncode == 0 and out else None


def _strip_credentials(url: str) -> str:
    return re.sub(r"^([A-Za-z][A-Za-z0-9+.-]*://)[^/@]*@", r"\1", url)


def build_map(root: str) -> dict[str, object]:
    """A `codemap/1` document without a graph: tree, declared libraries and the notes overview."""
    a = analyze(root)
    dirs = list(a.packages)
    parts = {part["packages"][0]: part for part in a.notes["parts"]}
    nodes: dict[str, dict[str, object]] = {
        "project:": {"id": "project:", "kind": "project", "name": a.repo_name, "parent": None},
    }
    for pkg_dir in dirs:
        nodes[f"pkg:{pkg_dir}"] = {
            "id": f"pkg:{pkg_dir}", "kind": "package", "name": parts[f"pkg:{pkg_dir}"]["name"],
            "parent": "project:", "path": pkg_dir,
        }

    def parent_of(directory: str, owner: str) -> str:
        """Id of the node a folder (or file) in `directory` hangs from, creating dir nodes on the way."""
        if directory in ("", owner) or (owner == "." and directory == ""):
            return f"pkg:{owner}"
        node_id = f"dir:{directory}"
        if node_id not in nodes:
            nodes[node_id] = {
                "id": node_id, "kind": "directory", "name": posixpath.basename(directory),
                "parent": parent_of(posixpath.dirname(directory), owner), "path": directory,
            }
        return node_id

    entries = {e for m in a.manifests.values() for e in m["entries"]}
    for pkg_dir, names in a.packages.items():
        for name in names:
            rel = name if pkg_dir == "." else f"{pkg_dir}/{name}"
            nodes[f"file:{rel}"] = {"id": f"file:{rel}", "kind": "asset", "name": name,
                                    "parent": f"pkg:{pkg_dir}", "path": rel}
    entrypoints: list[str] = []
    for src in a.sources:
        rel = str(src["path"])
        owner = package_of(rel, dirs)
        node: dict[str, object] = {
            "id": f"file:{rel}", "kind": "file", "name": posixpath.basename(rel),
            "parent": parent_of(posixpath.dirname(rel), owner), "path": rel,
            "lang": str(src["language"]).lower(), "metrics": {"loc": src["loc"]},
        }
        if rel in entries:
            node["tags"] = ["entry"]
            entrypoints.append(f"file:{rel}")
        nodes[f"file:{rel}"] = node

    edges: set[tuple[str, str, str]] = set()
    tools: dict[str, set[str]] = {}
    for pkg_dir, manifest in a.manifests.items():
        for ecosystem, name, _dev in manifest["externals"]:
            ext_id = f"ext:{ecosystem}:{name}"
            category = category_of(name)
            nodes[ext_id] = {"id": ext_id, "kind": "external", "name": name, "parent": "project:",
                             "meta": {"ecosystem": ecosystem, "category": category}}
            tools.setdefault(category, set()).add(ext_id)
            edges.add((f"pkg:{pkg_dir}", ext_id, "uses"))

    children: dict[str, int] = {}
    for node in nodes.values():
        if node["parent"] is not None:
            children[str(node["parent"])] = children.get(str(node["parent"]), 0) + 1
    for node in nodes.values():
        if node["kind"] in ("project", "package", "directory"):
            node["metrics"] = {"children": children.get(str(node["id"]), 0)}

    git_commit = _git(a.root, "rev-parse", "--short=7", "HEAD")
    remote = _git(a.root, "remote", "get-url", "origin")
    project: dict[str, object] = {"name": a.repo_name, "root": "."}
    if remote:
        project["remote"] = _strip_credentials(remote)
    project["commit"] = git_commit
    project["languages"] = [lang["language"].lower() for lang in a.notes["languages"]]
    project["entrypoints"] = sorted(entrypoints)
    return {
        "format": MAP_FORMAT,
        "generator": {"name": GENERATOR_NAME, "version": GENERATOR_VERSION,
                      "generatedAt": _git(a.root, "log", "-1", "--format=%cI") or EPOCH},
        "project": project,
        "notes": a.notes,
        "tools": [{"category": cat, "nodes": sorted(ids)} for cat, ids in sorted(tools.items())],
        "nodes": [nodes[key] for key in sorted(nodes)],
        "edges": [{"from": f, "to": t, "kind": k} for f, t, k in sorted(edges)],
    }


# --- CLI ---------------------------------------------------------------------

MAP_FORMAT = "codemap/1"


class InputError(Exception):
    """Bad user input: exit code 1."""


def merge_notes(data: dict[str, object], notes: Notes) -> dict[str, object]:
    """Copy of `data` with `notes` set; new key goes after `tools`, else `project`."""
    if "notes" in data:
        return {k: (notes if k == "notes" else v) for k, v in data.items()}
    anchor = "tools" if "tools" in data else "project" if "project" in data else None
    out: dict[str, object] = {}
    for key, value in data.items():
        out[key] = value
        if key == anchor:
            out["notes"] = notes
    out.setdefault("notes", notes)
    return out


ONE_PER_LINE = {"tools", "features", "nodes", "edges", "rollups", "shards", "diagnostics"}


def dump_document(doc: dict[str, object]) -> str:
    """JSON text; the big arrays of a codemap get one compact entry per line."""
    if not any(isinstance(v, list) and v and k in ONE_PER_LINE for k, v in doc.items()):
        return json.dumps(doc, indent=2) + "\n"
    lines = []
    for key, value in doc.items():
        if isinstance(value, list) and value and key in ONE_PER_LINE:
            body = ",\n".join("    " + json.dumps(item, separators=(",", ":")) for item in value)
            lines.append(f"  {json.dumps(key)}: [\n{body}\n  ]")
        else:
            lines.append(f"  {json.dumps(key)}: " + json.dumps(value, indent=2).replace("\n", "\n  "))
    return "{\n" + ",\n".join(lines) + "\n}\n"


def _load_map(path: str) -> dict[str, object]:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise InputError(f"cannot read --merge file {path}: {exc}")
    if not isinstance(data, dict) or data.get("format") != MAP_FORMAT:
        raise InputError(f'--merge file must have "format": "{MAP_FORMAT}"')
    return data


def _is_inside(path: str, folder: str) -> bool:
    path, folder = os.path.realpath(path), os.path.realpath(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def run(args: argparse.Namespace) -> None:
    repo = args.repo
    if not os.path.isdir(repo):
        raise InputError(f"repo folder not found: {repo}")
    prefix = "notes" if args.notes_only and not args.merge else "map"
    out = args.out or f"{prefix}-{os.path.basename(os.path.abspath(repo))}.json"
    if _is_inside(out, repo):
        raise InputError("--out must not be inside the repo")
    base: dict[str, object] | None = None
    if args.merge:
        if os.path.realpath(args.merge) == os.path.realpath(out):
            raise InputError("--out must not overwrite the --merge input")
        base = _load_map(args.merge)
    result: dict[str, object]
    if base is not None:
        result = merge_notes(base, build_notes(repo))  # type: ignore[arg-type]
    elif args.notes_only:
        result = build_notes(repo)  # type: ignore[assignment]
    else:
        result = build_map(repo)
    try:
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(dump_document(result))
    except OSError as exc:
        raise InputError(f"cannot write {out}: {exc}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write a codemap/1 map (tree, libraries, notes overview) of a repo.")
    parser.add_argument("repo", help="repo folder to scan")
    parser.add_argument("--out", help="output file (default: map-<project>.json, or notes-<project>.json with --notes-only, in the cwd)")
    parser.add_argument("--merge", help="existing codemap JSON to set `notes` on (instead of building a map)")
    parser.add_argument("--notes-only", action="store_true", help="write only the `notes` object, not a full map")
    args = parser.parse_args(argv)
    try:
        run(args)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - last-resort guard so the exit code is 2, not a traceback
        print(f"unexpected error: {exc!r}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
