# Spec 2 — `notes` overview as a single-file Python app

# Feature

A standalone Python script that scans a repo folder and writes the project overview (`notes`: languages + main parts with roles, frameworks, libraries, platforms) as JSON, in the same shape as `spec.md`.

## The goal

Produce the `notes` overview on a machine where only a stock Python is available: one file, no `pip`, no `npm`, no AI. Output is compatible with the frontend's `notes` contract.

## Scope

* One file: `python/codemap_notes.py`.
* Reads the repo (git-tracked files when possible), never executes repo code, never writes inside the repo.
* Output: `notes` object identical in shape to `spec.md` (`languages`, `parts`); file format fixed in Spec 1 §4.9.2.
* Optional merge of `notes` into an existing codemap JSON (Q2).

## Non-goals

* No graph: no nodes, edges, features, rollups, history, sharding, tree-sitter parsing, import resolution.
* No changes to the Node/TS generator, schema or existing specs.
* No third-party packages. No config file in v1.

# Implementation

## CLI

```
python codemap_notes.py <repo> [--out notes-<project>.json] [--merge map.json]
```

* `--out`: default `notes-<project>.json` in the current folder (`<project>` = repo folder name). Never inside `<repo>`.
* `--merge`: read an existing codemap JSON, set its top-level `notes`, write the result to `--out` (never overwrite the input). Valid only if the file has `"format": "codemap/1"`.
* Exit codes: 0 ok, 1 bad input (missing repo, unreadable `--merge`), 2 unexpected error. Warnings (bad manifest, unreadable file) go to stderr and never stop the run.

## Structure of the file (functions, no classes)

| Function | Responsibility |
|---|---|
| `list_files(root)` | `git ls-files --cached` via `subprocess` when `root` is a git repo; fallback `os.walk`. Skip dirs: `node_modules target dist build .git .venv venv __pycache__ vendor`; skip symlinks, files over 1 MB, binary files (NUL in first 8 KB) |
| `display_lang(path)` | extension → `TypeScript` / `JavaScript` / `Python` / `Rust` (same table as `DISPLAY_LANG` in `discover/files.ts`); anything else → `None` |
| `count_loc(path)` | number of lines, `0` on any read error |
| `find_packages(files)` | one package per manifest folder: `package.json`, `Cargo.toml`, `pyproject.toml`, `requirements*.txt`, `setup.cfg`, `setup.py`; same merge rule as `findPackages` |
| `package_of(path, dirs)` | deepest package dir containing the file; synthetic root `"."` when files fall outside every package |
| `parse_*` manifest readers | dependencies per ecosystem; see Manifest parsing |
| `detect_frameworks(names)` | dependency name → framework label (same `FRAMEWORKS` table as `notes.ts`) |
| `detect_signals(pkg_files)` | endpoint/component hints from file contents; see Role signals |
| `role_of(signals)` | ordered `if` chain with early returns |
| `platforms_of(...)` | as in `notes.ts` |
| `build_notes(root)` | assembles the `notes` dict, sorted deterministically |
| `main()` | argparse, write with `json.dump(..., indent=2, sort_keys=False)` and a trailing newline |

## Types (shape, as `TypedDict` or plain dicts)

```python
NotesLanguage = {"language": str, "files": int, "loc": int}
NotesPart = {
    "id": str,          # "part:<pkg dir>"
    "name": str,
    "role": str,        # frontend | backend | api | desktop | library | other
    "packages": list,   # ["pkg:<dir>"]
    "languages": list, "frameworks": list, "libraries": list, "platforms": list,
}
Notes = {"languages": list, "parts": list}
```

Ids stay `pkg:<dir>` / `part:<dir>` so the output matches the TS generator and a later `--merge` stays valid against `check-codemap.mjs` (every `parts[].packages` must be a `package` node in the merged map).

## Manifest parsing (stdlib only)

| File | How |
|---|---|
| `package.json` | `json`; `dependencies`, `peerDependencies` (not `devDependencies`, see Q4); `name` |
| `requirements*.txt` | line regex `^[A-Za-z0-9][A-Za-z0-9._-]*`, lowercased; skip lines starting `-` or `#` |
| `pyproject.toml` | `tomllib` if importable (Python ≥ 3.11), else a small regex fallback for `[project] name`, `dependencies = [...]`, `[tool.poetry.dependencies]` keys |
| `Cargo.toml` | same: `tomllib` if available, else regex over `[package] name` and `[dependencies]` keys |
| `setup.cfg`, `setup.py` | package marker only; never executed |

Any parse failure → warning on stderr, package kept with empty deps.

## Role signals (no AST, so cheaper than `spec.md`)

* **Frameworks**: from declared dependency names (table of `notes.ts`: React, Vue, Svelte, Angular, Next.js, Redux Toolkit, Express, Fastify, Koa, Hono, NestJS, FastAPI, Flask, Django, axum, Actix, Tauri…).
* **Endpoints** (`api`): only read `.py` files of packages whose frameworks include FastAPI/Flask; regex `^\s*@\w+\.(get|post|put|delete|patch|route|websocket)\(`. Count > 0 → `api`. For Express/Fastify/Koa/Hono packages, role stays `backend` (no route scan).
* **Components** (`frontend`): any `.tsx`/`.jsx` file in the package, or a UI framework dependency.
* **`library`**: package has an entrypoint (`main`/`module`/`bin` in `package.json`, `src/main.rs`, `[project.scripts]`) and no earlier match. Entrypoints must exist among the listed files.
* Order: `api` → `backend` → `desktop` (Tauri) → `frontend` → `library` → `other`.

## Libraries

Declared non-framework dependencies of the package (all ecosystems), sorted alphabetically, capped at 12. **Differs from `spec.md`**, which used imported externals ranked by import count; without a resolver, "declared" is the only reliable source (Q4).

## Languages and platforms

* `languages`: per language `files` and `loc` over source files only; generated files excluded (first 1 KB contains `@generated` or `DO NOT EDIT`); sorted by `loc` desc then name. Per part: languages sorted by loc desc.
* `platforms`: Browser (frontend), Node (TS/JS, non-frontend), Python, Rust, Desktop (Tauri); sorted.

## Determinism

Sort files, parts (by `id`), string arrays. No timestamps, no absolute paths in output, no dict ordering dependence. Same repo state → byte-identical output.

# Assumptions & Decisions

| Tag | Statement |
|---|---|
| **EXPLICIT** | Single Python app, single codebase, "no imports", replacing the Node approach, to produce the `notes` overview of `spec.md`. |
| **OBSERVED** | The TS generator needs `npm install` (`web-tree-sitter`, `@vscode/tree-sitter-wasm`, `smol-toml`, `ajv`) and Node 26 running `.ts` directly (`packages/generator/package.json`). |
| **OBSERVED** | `buildNotes` only uses file paths, `loc`, package manifests, external names and `endpoint`/`component` counts. All are recoverable without a parser, with less accuracy. |

* **INFERRED** — "No imports" = no third-party dependencies; Python standard library imports (`os`, `json`, `re`, `subprocess`, `argparse`) are allowed.
  Assumption → Evidence: Python cannot read a directory or parse JSON without importing stdlib modules; the stated goal is "single codebase" and a machine that failed to install dependencies → Risk: if a locked-down machine also forbids `subprocess`, the git listing falls back to `os.walk` (included).
* **INFERRED** — Output is a standalone `notes` document, with optional merge into an existing map.
  Assumption → Evidence: the Python app has no graph to produce, and the frontend reads `notes` from the codemap → Risk: if the frontend only loads the full map, `--merge` becomes the main path (Q2).
* **INFERRED** — Python ≥ 3.8 is available.
  Assumption → Evidence: none about the work machine → Risk: `tomllib` (3.11) missing → regex fallback must be good enough (Q1).
* **INFERRED** — Regex-level detection is acceptable accuracy for roles.
  Assumption → Evidence: `spec.md` already derived role mostly from dependency names → Risk: Express/Fastify APIs show as `backend` not `api`; a React app without `react` in its manifest shows as `frontend` only via `.tsx` files.

# Pitfalls

* **Regex TOML fallback**: multi-line arrays, inline tables, comments and quoted keys break naive regexes. Prefer `tomllib`; on fallback, fail soft (empty deps + warning), never crash.
* **Encoding**: open files with `encoding="utf-8", errors="replace"`; a bad byte must not stop the scan.
* **Windows**: normalise paths to `/` (`PurePosixPath`/`replace(os.sep, "/")`) so ids match the TS output; `git ls-files` output is already `/`. Use `subprocess.run([...], capture_output=True, text=True)` with a list, never `shell=True`; handle `git` not installed (`FileNotFoundError`) by falling back to `os.walk`.
* **Untracked vs tracked**: `git ls-files --cached` only, as in Spec 1 v0.3 decision, so output matches the TS generator. The `os.walk` fallback includes untracked files; print one warning.
* **Python 3.8 compat**: no `match`, no `X | Y` type unions, no `list[str]` generics at runtime.
* **Large repos**: read each file once; only read contents for LOC and, when needed, endpoint regex (`.py` files of FastAPI/Flask packages). Skip files over 1 MB.
* **Key clash**: output key `notes` is the generated overview, not the config `notes` map (node id → text). Do not read any config here.
* **`--merge`**: refuse a map whose `format` is not `codemap/1`; never drop other keys; preserve key order, insert `notes` after `tools` if present, else after `project`. Output differs from the input only in `notes`.
* **Part ids** must match `pkg:<dir>` ids of the TS map or `check-codemap.mjs` will report a non-package reference after merging. Package name fallback: folder name, or repo folder name for `.`.
* **Missing/invalid values**: every dict access via `.get` with defaults; manifests may hold non-string versions, non-dict dependency blocks, or `null`.

# Tests

Stdlib `unittest` only, one file `python/test_codemap_notes.py`, run with `python -m unittest discover python`. No `pytest`. Fixtures are built in a temporary folder per test (`tempfile.TemporaryDirectory`, files written by the test); no committed fixture repos, no network, no dependency on `git` being installed except where stated.

| Area | Cases |
|---|---|
| Languages | TS vs JS split by extension; `loc` = line count; generated file (`@generated` / `DO NOT EDIT` in first 1 KB) excluded; non-source files ignored; sorted by `loc` desc then name |
| Packages | One package per manifest folder; deepest package wins; files outside every manifest go to synthetic `pkg:.`; several manifests in one folder merge into one package |
| Manifests | `package.json` (deps + peer, not dev), `requirements.txt` (comments, `-r` lines, version pins), `pyproject.toml`, `Cargo.toml`; malformed JSON/TOML → warning, package kept with empty deps, no exception; non-dict or `null` dependency blocks |
| Roles | One case per role: FastAPI with decorator route → `api`; Express dep → `backend`; Tauri dep → `desktop` (even with React); `.tsx` file or React dep → `frontend`; entrypoint only → `library`; nothing → `other`; the order in `role_of` is respected when several match |
| Libraries / platforms | Frameworks excluded from `libraries`; cap of 12; sorted, no duplicates; platforms per role/language |
| Output | Byte-identical across two runs and across shuffled file order; no absolute paths; arrays present when empty; part ids `part:<dir>`, packages `pkg:<dir>`; written file matches Spec 1 §4.9.2 (keys, one entry per line, trailing newline) |
| `--merge` | Only `notes` changes; position after `tools`, else after `project`; refuses `format` other than `codemap/1`; input file not modified; output not written inside the repo |
| Robustness | Empty repo → `{"languages": [], "parts": []}`; unreadable or binary file skipped; non-UTF-8 bytes do not raise; symlink not followed; repo without git → `os.walk` fallback (with a warning) |
| Compatibility | Output of a fixture shaped like `ts-react-redux` / `python-fastapi` has the same `languages`, `roles`, `frameworks` as the Node generator; documented differences (declared vs imported libraries) are asserted, not hidden |

# Do NOT

* Make ternaries on ternaries (role selection is an `if` chain in `role_of`).
* Add any third-party dependency or a `requirements.txt` (tests included: no `pytest`).
* Modify the Node/TS generator, schemas or `spec.md`.

# Open Questions

1. **Python version** on the work machine. Minimum assumed 3.8; with ≥ 3.11 `tomllib` gives exact TOML parsing. Which version?
2. **Output.** Standalone `notes.json` only, or is `--merge` into the existing `map-<project>.json` required (the frontend loads that file)? The standalone file cannot replace the map, because the graph still needs the Node generator. Is the Node generator still to be used for other machines, or fully replaced? If fully replaced, the frontend loses nodes/edges, which is outside this spec.
3. **"No imports".** Confirm the interpretation: stdlib allowed, third-party forbidden. If literally zero `import` statements are required, `json`/`os`/`re` are unavailable and the script cannot be written reasonably.
4. **Libraries.** Declared dependencies (proposed) instead of imported ones; should `devDependencies` be included (adds `typescript`, `eslint`, `vite`…), or listed separately?
5. **Role accuracy.** Is regex endpoint detection for FastAPI/Flask only enough, or should Express/Fastify routes also give `api`?
