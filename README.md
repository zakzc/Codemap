# codemapPy

A standalone Python script that scans a repository and writes a `codemap/1` map as JSON, readable by codemap-viewer: the folder/file tree with line counts, declared libraries grouped by category, and the `notes` overview (languages, and main parts with their role, frameworks, libraries and platforms). Languages: TypeScript, JavaScript, Python, Rust, C#, C and C++. Manifests: `package.json`, `pyproject.toml`, `requirements*.txt`, `Cargo.toml`, `*.csproj`, `CMakeLists.txt`, `vcpkg.json`, `conanfile.txt`. `edges` holds package → library `uses` links and, for Python, C, C++ and C#, file → file / file → library `imports` links. There are no symbols and no call graph. It uses only the Python standard library: no `pip`, no `npm`, no AI.

See `spec.md` for the full specification.

## Installation

### Prerequisites

| Requirement | Version | Notes |
|---|---|---|
| Python | 3.11 or newer recommended | Needs the standard library `tomllib` (3.11+) for exact TOML parsing. On older versions a regex fallback is used. The test suite passes on 3.9, 3.11 and 3.14. |
| Git | Any version | Optional. When the repo is a git repository, only git-tracked files are scanned. Without git the script falls back to a folder walk and prints a warning. |

No third-party packages are required. There is no `requirements.txt`.

Verify the Python version:

```sh
python3 --version
```

### Application

No installation step is needed. Clone or copy the repository, then run the script from the `python/` folder:

```sh
git clone <repo-url> codemapPy
cd codemapPy/python
```

The application is a single file, `python/codemap_notes.py`. It is executable (`./codemap_notes.py`) and also runs with `python3 codemap_notes.py`.

## Execution

### Usage

```sh
python3 codemap_notes.py <repo> [--out <file>] [--notes-only] [--merge <map.json>]
```

Example: write the map of a repo to `map-<repo-folder>.json` in the current folder, then open it in codemap-viewer:

```sh
python3 codemap_notes.py ~/src/my-project
```

### Options

| Option | Description |
|---|---|
| `<repo>` | (required) Folder to scan. The script never executes code from it and never writes inside it. |
| `--out <file>` | Output file. Default: `map-<project>.json` in the current folder (`notes-<project>.json` with `--notes-only`), where `<project>` is the repo folder name. The file must not be inside `<repo>`. |
| `--notes-only` | Write only the bare `{languages, parts}` notes object instead of a full map. |
| `--merge <map.json>` | Read an existing codemap JSON, set its top-level `notes` key, and write the result to `--out`. The input file is never overwritten. The file must have `"format": "codemap/1"`. |
| `-h`, `--help` | Show usage and exit. |

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Success. |
| `1` | Bad input: missing repo folder, unreadable or invalid `--merge` file, `--out` inside the repo, or `--out` equal to the `--merge` input. |
| `2` | Unexpected error. |

Warnings (for example an unparsable manifest, or a folder walk instead of git) are printed to stderr and do not stop the run.

### Tests

```sh
cd codemapPy
python3 -m unittest discover python
```

Tests use only `unittest` and build their fixtures in temporary folders.

## Known limitations

- Without `tomllib` (Python 3.10 and older), `pyproject.toml` and `Cargo.toml` are read with a regex fallback plus a cheap structural check. It warns on malformed files but is not a full TOML parser, so unusual valid TOML may be reported as malformed (the package is kept with empty dependencies).
- Imports are found by regex, not parsed. Python: absolute and relative imports resolve to the closest matching file; unresolved ones link to a declared library (a small alias table covers `yaml`, `PIL`, `cv2`...). C/C++: `#include "x"` resolves relative to the file, then by path suffix; `<x/y.h>` links to a declared CMake/vcpkg/Conan library when its first folder matches. C#: `using N;` links to the files that declare `namespace N` (at most 10, closest first) or to a NuGet package with that name prefix. TypeScript, JavaScript and Rust files have no import edges yet. File nodes carry line counts. `generator.generatedAt` is the HEAD commit date (`1970-01-01T00:00:00Z` without git) so the output stays reproducible. `devDependencies` appear as libraries in the map (`tools`) but not in the `notes` overview.
- Libraries are the declared dependencies from manifests, not imported modules (see `spec.md`).
