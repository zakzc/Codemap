# codemapPy

A standalone Python script that scans a repository and writes its `notes` overview (languages, and main parts with their role, frameworks, libraries and platforms) as JSON. It uses only the Python standard library: no `pip`, no `npm`, no AI.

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
python3 codemap_notes.py <repo> [--out <file>] [--merge <map.json>]
```

Example: write the overview of a repo to `notes-<repo-folder>.json` in the current folder:

```sh
python3 codemap_notes.py ~/src/my-project
```

### Options

| Option | Description |
|---|---|
| `<repo>` | (required) Folder to scan. The script never executes code from it and never writes inside it. |
| `--out <file>` | Output file. Default: `notes-<project>.json` in the current folder, where `<project>` is the repo folder name. The file must not be inside `<repo>`. |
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
- Libraries are the declared dependencies from manifests, not imported modules (see `spec.md`).
