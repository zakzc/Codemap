# Progress — Spec 2 `codemap_notes.py`

M0 — Setup

* [x] `progress.md`, `python/` folder
* [x] Open questions resolved with the spec's proposals (stdlib allowed, declared libs, no devDependencies, regex endpoints for FastAPI/Flask only, `--merge` supported)

M1 — Files and languages

* [x] `list_files` (git + `os.walk` fallback, skip rules)
* [x] `display_lang`, `count_loc`
* [x] `scan_sources` (generated files excluded)

M2 — Packages and manifests

* [x] `find_packages`, `package_of`
* [x] `parse_package_json`, `parse_requirements`, `parse_pyproject`, `parse_cargo` (`tomllib` + regex fallback)
* [x] `load_manifest` fail-soft with warnings

M3 — Frameworks, roles, libraries, platforms

* [x] `detect_frameworks`, `detect_signals`, `role_of`
* [x] `libraries_of`, `platforms_of`

M4 — `build_notes` and output

* [x] `build_notes` assembly, deterministic ordering
* [x] Output has no absolute paths, arrays present when empty

M5 — CLI and `--merge`

* [x] `main` args, exit codes, `--out` never inside repo
* [x] `--merge` with `format` check, key position, input untouched

M6 — Robustness and compatibility

* [x] Empty repo, unreadable/binary/non-UTF-8, symlinks
* [x] Fixtures shaped like `ts-react-redux` / `python-fastapi`
* [x] Milestone review (tests + security): see summary

M7 — Full `codemap/1` document for codemap-viewer

* [x] `build_map`: project, tools by category, package/dir/file/external nodes, `uses` edges, git metadata
* [x] `dump_document`: one compact entry per line for `nodes`, `edges`, `tools`
* [x] CLI: map is the default output, `--notes-only` keeps the old shape (`map-<project>.json`)
* [x] Loaded with the viewer's own `parseDocument`: 0 skipped entries

M8 — C#, C, C++ and import edges

* [x] `.cs`, `.c`/`.h`, C++ extensions; `.h` follows the C++ files of its package
* [x] `parse_csproj`, `parse_cmake`, `parse_vcpkg`, `parse_conan`; ASP.NET Core, WPF, Windows Forms, MAUI, Avalonia, Qt
* [x] Roles: ASP.NET endpoints give `api`; desktop frameworks give `desktop`; platforms `.NET` and `Native`
* [x] `imports` edges for Python, C/C++ and C# with `fanIn`/`fanOut` (tests only for C#/C++: no real repo checked)
