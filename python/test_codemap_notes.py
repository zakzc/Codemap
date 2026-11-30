import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest

import codemap_notes as cn


def make_repo(test, files):
    """Write {relative path: str|bytes} into a temp folder and return its path."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    root = os.path.join(tmp.name, "repo")
    os.makedirs(root)
    for rel, content in files.items():
        path = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        mode = "wb" if isinstance(content, bytes) else "w"
        kwargs = {} if mode == "wb" else {"encoding": "utf-8"}
        with open(path, mode, **kwargs) as fh:
            fh.write(content)
    return root


def capture_stderr():
    return contextlib.redirect_stderr(io.StringIO())


class ListFilesTest(unittest.TestCase):
    def test_walk_fallback_sorted_posix_and_warns(self):
        root = make_repo(self, {"b/x.ts": "1", "a.py": "1", "b/c/y.py": "1"})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            files = cn.list_files(root)
        self.assertEqual(files, ["a.py", "b/c/y.py", "b/x.ts"])
        self.assertIn("untracked", err.getvalue())

    def test_skips_dirs_binary_big_and_symlinks(self):
        root = make_repo(
            self,
            {
                "ok.py": "x\n",
                "node_modules/m/i.js": "x",
                "src/target/t.rs": "x",
                "bin.dat": b"ab\x00cd",
                "big.py": "a" * (1024 * 1024 + 1),
            },
        )
        os.symlink(os.path.join(root, "ok.py"), os.path.join(root, "link.py"))
        with capture_stderr():
            files = cn.list_files(root)
        self.assertEqual(files, ["ok.py"])

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_git_lists_only_tracked(self):
        root = make_repo(self, {"a.py": "1", "b.py": "2", "node_modules/z.js": "3"})
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "a.py", "node_modules/z.js"], cwd=root, check=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            files = cn.list_files(root)
        self.assertEqual(files, ["a.py"])
        self.assertEqual(err.getvalue(), "")


class LanguageTest(unittest.TestCase):
    def test_display_lang(self):
        self.assertEqual(cn.display_lang("a/b.ts"), "TypeScript")
        self.assertEqual(cn.display_lang("a/b.tsx"), "TypeScript")
        self.assertEqual(cn.display_lang("a/b.js"), "JavaScript")
        self.assertEqual(cn.display_lang("a/b.jsx"), "JavaScript")
        self.assertEqual(cn.display_lang("a/b.py"), "Python")
        self.assertEqual(cn.display_lang("a/b.rs"), "Rust")
        self.assertIsNone(cn.display_lang("README.md"))

    def test_count_loc(self):
        root = make_repo(self, {"a": "x\ny\n", "b": "x\ny", "c": "", "d": "\n"})
        self.assertEqual(cn.count_loc(os.path.join(root, "a")), 2)
        self.assertEqual(cn.count_loc(os.path.join(root, "b")), 2)
        self.assertEqual(cn.count_loc(os.path.join(root, "c")), 0)
        self.assertEqual(cn.count_loc(os.path.join(root, "d")), 1)
        self.assertEqual(cn.count_loc(os.path.join(root, "missing")), 0)

    def test_scan_sources_excludes_generated_and_non_source(self):
        root = make_repo(
            self,
            {
                "a.ts": "1\n2\n",
                "gen.ts": "// @generated\nx\n",
                "gen2.py": "# DO NOT EDIT\nx\n",
                "late.py": "x\n" * 600 + "# DO NOT EDIT\n",
                "notes.md": "hi\n",
            },
        )
        files = ["a.ts", "gen.ts", "gen2.py", "late.py", "notes.md"]
        got = {s["path"]: (s["language"], s["loc"]) for s in cn.scan_sources(root, files)}
        self.assertEqual(got, {"a.ts": ("TypeScript", 2), "late.py": ("Python", 601)})


class PackageTest(unittest.TestCase):
    def test_one_package_per_manifest_folder_and_merge(self):
        files = [
            "package.json", "requirements.txt", "requirements-dev.txt",
            "api/pyproject.toml", "api/setup.py", "api/setup.cfg",
            "crate/Cargo.toml", "README.md", "src/a.ts",
        ]
        got = cn.find_packages(files)
        self.assertEqual(
            got,
            {
                ".": ["package.json", "requirements-dev.txt", "requirements.txt"],
                "api": ["pyproject.toml", "setup.cfg", "setup.py"],
                "crate": ["Cargo.toml"],
            },
        )

    def test_package_of_deepest_wins_and_fallback_root(self):
        dirs = ["web", "web/ui", "api"]
        self.assertEqual(cn.package_of("web/ui/a.tsx", dirs), "web/ui")
        self.assertEqual(cn.package_of("web/b.ts", dirs), "web")
        self.assertEqual(cn.package_of("webx/b.ts", dirs), ".")
        self.assertEqual(cn.package_of("tools/x.py", dirs), ".")
        self.assertEqual(cn.package_of("a.py", ["."]), ".")
        self.assertEqual(cn.package_of("web/a.py", [".", "web"]), "web")


class ManifestTest(unittest.TestCase):
    def test_package_json_deps_and_peer_not_dev(self):
        m = cn.parse_package_json(
            '{"name": "web", "dependencies": {"react": "^18", "zod": 1},'
            ' "peerDependencies": {"react-dom": "*"}, "devDependencies": {"vite": "1"},'
            ' "main": "./dist/index.js", "bin": {"x": "cli.js"}}'
        )
        self.assertEqual(m["name"], "web")
        self.assertEqual(sorted(m["deps"]), ["react", "react-dom", "zod"])
        self.assertIn("dist/index.js", m["entries"])
        self.assertIn("cli.js", m["entries"])

    def test_package_json_bin_string_and_bad_shapes(self):
        m = cn.parse_package_json('{"name": 3, "dependencies": null, "peerDependencies": [1], "bin": "a.js"}')
        self.assertIsNone(m["name"])
        self.assertEqual(m["deps"], [])
        self.assertEqual(m["entries"], ["a.js"])
        self.assertEqual(cn.parse_package_json("[1]")["deps"], [])

    def test_requirements(self):
        m = cn.parse_requirements(
            "# c\n-r base.txt\nFastAPI==0.1\nrequests>=2 ; python_version>'3'\n\nPyYAML[extra]\n--index-url x\n"
        )
        self.assertEqual(m["deps"], ["fastapi", "requests", "pyyaml"])

    PYPROJECT = (
        '[project]\nname = "svc"\ndependencies = [\n  "fastapi>=0.1",\n  \'uvicorn[standard]\',\n]\n'
        '[project.scripts]\nsvc = "svc.main:run"\n'
        '[tool.poetry.dependencies]\npython = "^3.9"\nhttpx = "^0.2"\n'
    )

    def test_pyproject_tomllib(self):
        m = cn.parse_pyproject(self.PYPROJECT)
        self.assertEqual(m["name"], "svc")
        self.assertEqual(sorted(m["deps"]), ["fastapi", "httpx", "uvicorn"])
        self.assertTrue(m["scripts"])

    def test_pyproject_regex_fallback(self):
        saved = cn.tomllib
        cn.tomllib = None
        self.addCleanup(setattr, cn, "tomllib", saved)
        m = cn.parse_pyproject(self.PYPROJECT)
        self.assertEqual(m["name"], "svc")
        self.assertEqual(sorted(m["deps"]), ["fastapi", "httpx", "uvicorn"])
        self.assertTrue(m["scripts"])

    CARGO = (
        '[package]\nname = "app"\n\n[dependencies]\naxum = "0.7"\n'
        'tokio = { version = "1", features = ["full"] }\n\n[dev-dependencies]\ninsta = "1"\n'
    )

    def test_cargo_both_paths(self):
        m = cn.parse_cargo(self.CARGO)
        self.assertEqual(m["name"], "app")
        self.assertEqual(sorted(m["deps"]), ["axum", "tokio"])
        self.assertEqual(m["entries"], ["src/main.rs"])
        saved = cn.tomllib
        cn.tomllib = None
        self.addCleanup(setattr, cn, "tomllib", saved)
        m = cn.parse_cargo(self.CARGO)
        self.assertEqual(m["name"], "app")
        self.assertEqual(sorted(m["deps"]), ["axum", "tokio"])

    def test_regex_fallback_rejects_malformed_toml_and_accepts_valid(self):
        saved = cn.tomllib
        cn.tomllib = None
        self.addCleanup(setattr, cn, "tomllib", saved)
        for bad in ("[[[", "name = ", "x = [1,\n", "just words"):
            with self.assertRaises(ValueError, msg=bad):
                cn.parse_pyproject(bad) if bad != "name = " else cn.parse_cargo("[package]\nname = [")
        m = cn.parse_cargo(self.CARGO + '[features]\ndefault = [\n  "a", # c\n]\ndoc = """\nx\n"""\n')
        self.assertEqual(sorted(m["deps"]), ["axum", "tokio"])

    def test_load_manifest_fail_soft(self):
        root = make_repo(
            self,
            {"p/package.json": "{bad", "p/pyproject.toml": "[[[", "p/requirements.txt": "flask\n"},
        )
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            m = cn.load_manifest(root, "p", ["package.json", "pyproject.toml", "requirements.txt"])
        self.assertEqual(m["deps"], ["flask"])
        self.assertIn("package.json", err.getvalue())
        self.assertIn("pyproject.toml", err.getvalue())

    def test_load_manifest_unreadable_and_name_order(self):
        root = make_repo(
            self,
            {"pyproject.toml": '[project]\nname = "py"\n', "package.json": '{"name": "js"}'},
        )
        with capture_stderr():
            m = cn.load_manifest(root, ".", ["package.json", "pyproject.toml", "Cargo.toml"])
        self.assertEqual(m["name"], "js")


def sig(frameworks=(), endpoints=0, component=False, entry=False):
    return {"frameworks": list(frameworks), "endpoints": endpoints, "component": component, "entry": entry}


class RoleTest(unittest.TestCase):
    def test_detect_frameworks(self):
        got = cn.detect_frameworks(["react", "@reduxjs/toolkit", "zod", "fastapi", "react"])
        self.assertEqual(got, ["FastAPI", "React", "Redux Toolkit"])
        self.assertEqual(cn.detect_frameworks(["@tauri-apps/api"]), ["Tauri"])
        self.assertEqual(cn.detect_frameworks([]), [])

    def test_role_per_case(self):
        self.assertEqual(cn.role_of(sig(["FastAPI"], endpoints=2)), "api")
        self.assertEqual(cn.role_of(sig(["Express"])), "backend")
        self.assertEqual(cn.role_of(sig(["FastAPI"])), "backend")
        self.assertEqual(cn.role_of(sig(["Tauri", "React"], component=True)), "desktop")
        self.assertEqual(cn.role_of(sig(["React"], component=True)), "frontend")
        self.assertEqual(cn.role_of(sig(component=True)), "frontend")
        self.assertEqual(cn.role_of(sig(entry=True)), "library")
        self.assertEqual(cn.role_of(sig()), "other")

    def test_role_order(self):
        self.assertEqual(cn.role_of(sig(["Flask", "React"], endpoints=1, component=True, entry=True)), "api")
        self.assertEqual(cn.role_of(sig(["Express", "Tauri"], component=True, entry=True)), "backend")
        self.assertEqual(cn.role_of(sig(["React"], component=True, entry=True)), "frontend")

    def test_detect_signals_endpoints_only_for_fastapi_flask(self):
        root = make_repo(
            self,
            {
                "a/app.py": "@app.get('/x')\ndef x(): ...\n  @router.post(\"/y\")\n@bp.route('/z')\n# @app.get('/c')\n",
                "a/Comp.tsx": "x",
            },
        )
        got = cn.detect_signals(root, ["a/app.py", "a/Comp.tsx"], ["Flask"], False)
        self.assertEqual(got["endpoints"], 3)
        self.assertTrue(got["component"])
        got = cn.detect_signals(root, ["a/app.py"], ["Express"], False)
        self.assertEqual(got["endpoints"], 0)
        self.assertFalse(got["component"])
        got = cn.detect_signals(root, ["a/app.py"], ["Vue"], True)
        self.assertTrue(got["component"])
        self.assertTrue(got["entry"])

    def test_libraries_exclude_frameworks_sorted_capped(self):
        deps = ["react", "zod", "axios", "zod"] + [f"lib{i:02d}" for i in range(20)]
        libs = cn.libraries_of(deps)
        self.assertNotIn("react", libs)
        self.assertEqual(libs, sorted(set(libs)))
        self.assertEqual(len(libs), 12)
        self.assertEqual(libs[0], "axios")

    def test_platforms(self):
        self.assertEqual(cn.platforms_of("frontend", ["TypeScript"]), ["Browser"])
        self.assertEqual(cn.platforms_of("backend", ["TypeScript"]), ["Node"])
        self.assertEqual(cn.platforms_of("api", ["Python"]), ["Python"])
        self.assertEqual(cn.platforms_of("desktop", ["Rust", "TypeScript"]), ["Desktop", "Node", "Rust"])
        self.assertEqual(cn.platforms_of("other", []), [])


TS_REACT = {
    "package.json": '{"name": "web", "dependencies": {"react": "1", "react-dom": "1", "@reduxjs/toolkit": "1", "axios": "1"}}',
    "src/App.tsx": "a\nb\nc\n",
    "src/store.ts": "a\nb\n",
    "README.md": "x\n",
}
PY_FASTAPI = {
    "requirements.txt": "fastapi\nuvicorn\npydantic\n",
    "app/main.py": "@app.get('/a')\ndef a(): ...\n@app.post('/b')\ndef b(): ...\n",
}


def build(root):
    with capture_stderr():
        return cn.build_notes(root)


class BuildNotesTest(unittest.TestCase):
    def test_empty_repo(self):
        root = make_repo(self, {})
        self.assertEqual(build(root), {"languages": [], "parts": []})

    def test_ts_react_redux_fixture(self):
        notes = build(make_repo(self, TS_REACT))
        self.assertEqual(notes["languages"], [{"language": "TypeScript", "files": 2, "loc": 5}])
        self.assertEqual(
            notes["parts"],
            [
                {
                    "id": "part:.",
                    "name": "web",
                    "role": "frontend",
                    "packages": ["pkg:."],
                    "languages": ["TypeScript"],
                    "frameworks": ["React", "Redux Toolkit"],
                    "libraries": ["axios", "react-dom"],
                    "platforms": ["Browser"],
                }
            ],
        )

    def test_python_fastapi_fixture(self):
        root = make_repo(self, PY_FASTAPI)
        part = build(root)["parts"][0]
        self.assertEqual(part["role"], "api")
        self.assertEqual(part["name"], "repo")  # repo folder name for "."
        self.assertEqual(part["frameworks"], ["FastAPI"])
        # documented difference: declared libraries, not imported ones
        self.assertEqual(part["libraries"], ["pydantic", "uvicorn"])
        self.assertEqual(part["platforms"], ["Python"])

    def test_multi_package_sorted_and_synthetic_root(self):
        root = make_repo(
            self,
            {
                "web/package.json": '{"dependencies": {"vue": "3"}}',
                "web/a.ts": "x\n",
                "api/pyproject.toml": '[project]\nname = "svc"\ndependencies = ["flask"]\n',
                "api/app.py": "@bp.route('/')\ndef f(): ...\n",
                "tool/x.py": "x\n",
                "crate/Cargo.toml": '[package]\nname = "c"\n[dependencies]\naxum = "1"\n',
                "crate/src/main.rs": "fn main() {}\n",
            },
        )
        parts = build(root)["parts"]
        self.assertEqual([p["id"] for p in parts], ["part:.", "part:api", "part:crate", "part:web"])
        by_id = {p["id"]: p for p in parts}
        self.assertEqual(by_id["part:."]["role"], "other")
        self.assertEqual(by_id["part:."]["packages"], ["pkg:."])
        self.assertEqual(by_id["part:api"]["role"], "api")
        self.assertEqual(by_id["part:api"]["name"], "svc")
        self.assertEqual(by_id["part:crate"]["role"], "backend")
        self.assertEqual(by_id["part:web"]["name"], "web")
        self.assertEqual(by_id["part:web"]["role"], "frontend")

    def test_library_role_needs_existing_entrypoint(self):
        root = make_repo(self, {"a/package.json": '{"main": "index.js"}', "a/index.js": "x\n",
                                "b/package.json": '{"main": "missing.js"}', "b/x.js": "x\n"})
        by_id = {p["id"]: p for p in build(root)["parts"]}
        self.assertEqual(by_id["part:a"]["role"], "library")
        self.assertEqual(by_id["part:b"]["role"], "other")

    def test_languages_sorted_by_loc_then_name(self):
        root = make_repo(self, {"a.py": "1\n2\n", "b.rs": "1\n2\n", "c.js": "1\n2\n3\n"})
        langs = [l["language"] for l in build(root)["languages"]]
        self.assertEqual(langs, ["JavaScript", "Python", "Rust"])

    def test_shuffled_file_order_same_result(self):
        root = make_repo(self, {**TS_REACT, **{"api/requirements.txt": "flask\n", "api/a.py": "x\n"}})
        first = build(root)
        real = cn.list_files
        self.addCleanup(setattr, cn, "list_files", real)
        cn.list_files = lambda r: list(reversed(real(r)))
        self.assertEqual(build(root), first)


def run_main(args, cwd=None):
    old = os.getcwd()
    if cwd:
        os.chdir(cwd)
    try:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cn.main(args)
        return code, err.getvalue()
    finally:
        os.chdir(old)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class CliTest(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, TS_REACT)
        self.out_dir = os.path.dirname(self.root)
        self.out = os.path.join(self.out_dir, "out.json")

    def test_writes_output_deterministically_without_abs_paths(self):
        self.assertEqual(run_main([self.root, "--out", self.out])[0], 0)
        first = read(self.out)
        self.assertTrue(first.endswith("}\n"))
        self.assertNotIn(self.root, first)
        self.assertNotIn(self.out_dir, first)
        self.assertIn('    "TypeScript"', first)  # one array entry per line
        os.remove(self.out)
        run_main([self.root, "--out", self.out])
        self.assertEqual(read(self.out), first)

    def test_default_out_in_cwd(self):
        code, _ = run_main([self.root], cwd=self.out_dir)
        self.assertEqual(code, 0)
        self.assertTrue(os.path.isfile(os.path.join(self.out_dir, "notes-repo.json")))

    def test_bad_input_exit_1(self):
        self.assertEqual(run_main([os.path.join(self.out_dir, "nope"), "--out", self.out])[0], 1)
        inside = os.path.join(self.root, "notes.json")
        code, err = run_main([self.root, "--out", inside])
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(inside))

    def test_unexpected_error_exit_2(self):
        real = cn.build_notes
        self.addCleanup(setattr, cn, "build_notes", real)

        def boom(_root):
            raise RuntimeError("boom")

        cn.build_notes = boom
        self.assertEqual(run_main([self.root, "--out", self.out])[0], 2)


class MergeTest(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, TS_REACT)
        self.dir = os.path.dirname(self.root)
        self.out = os.path.join(self.dir, "merged.json")

    def write_map(self, data, name="map.json"):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return path

    def test_notes_inserted_after_tools_only_notes_changes(self):
        src = {"format": "codemap/1", "project": {"n": 1}, "tools": [], "nodes": [1], "edges": []}
        path = self.write_map(src)
        before = read(path)
        self.assertEqual(run_main([self.root, "--merge", path, "--out", self.out])[0], 0)
        merged = json.loads(read(self.out))
        self.assertEqual(list(merged), ["format", "project", "tools", "notes", "nodes", "edges"])
        self.assertEqual({k: v for k, v in merged.items() if k != "notes"}, src)
        self.assertEqual(merged["notes"], build(self.root))
        self.assertEqual(read(path), before)

    def test_notes_after_project_without_tools_and_replace_in_place(self):
        path = self.write_map({"format": "codemap/1", "project": {}, "nodes": []})
        run_main([self.root, "--merge", path, "--out", self.out])
        self.assertEqual(list(json.loads(read(self.out))), ["format", "project", "notes", "nodes"])
        path = self.write_map({"format": "codemap/1", "notes": {"old": 1}, "project": {}}, "m2.json")
        run_main([self.root, "--merge", path, "--out", self.out])
        merged = json.loads(read(self.out))
        self.assertEqual(list(merged), ["format", "notes", "project"])
        self.assertIn("parts", merged["notes"])

    def test_refusals_exit_1(self):
        bad = self.write_map({"format": "codemap/2", "project": {}})
        self.assertEqual(run_main([self.root, "--merge", bad, "--out", self.out])[0], 1)
        self.assertFalse(os.path.exists(self.out))
        self.assertEqual(run_main([self.root, "--merge", os.path.join(self.dir, "x.json"), "--out", self.out])[0], 1)
        good = self.write_map({"format": "codemap/1", "project": {}})
        self.assertEqual(run_main([self.root, "--merge", good, "--out", good])[0], 1)
        with open(os.path.join(self.dir, "broken.json"), "w") as fh:
            fh.write("{")
        self.assertEqual(run_main([self.root, "--merge", os.path.join(self.dir, "broken.json"), "--out", self.out])[0], 1)


class RobustnessTest(unittest.TestCase):
    def test_unreadable_binary_and_non_utf8(self):
        root = make_repo(
            self,
            {"ok.py": b"x = '\xff\xfe'\n", "bin.py": b"a\x00b", "secret.py": "x\n"},
        )
        os.chmod(os.path.join(root, "secret.py"), 0)
        self.addCleanup(os.chmod, os.path.join(root, "secret.py"), 0o600)
        notes = build(root)
        self.assertEqual(notes["languages"], [{"language": "Python", "files": 1, "loc": 1}])

    def test_bad_manifest_keeps_package(self):
        root = make_repo(self, {"package.json": "{bad", "a.ts": "x\n"})
        part = build(root)["parts"][0]
        self.assertEqual(part["libraries"], [])
        self.assertEqual(part["name"], "repo")


if __name__ == "__main__":
    unittest.main()
