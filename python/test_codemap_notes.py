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
        self.assertTrue(os.path.isfile(os.path.join(self.out_dir, "map-repo.json")))

    def test_bad_input_exit_1(self):
        self.assertEqual(run_main([os.path.join(self.out_dir, "nope"), "--out", self.out])[0], 1)
        inside = os.path.join(self.root, "notes.json")
        code, err = run_main([self.root, "--out", inside])
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(inside))

    def test_unexpected_error_exit_2(self):
        real = cn.build_map
        self.addCleanup(setattr, cn, "build_map", real)

        def boom(_root):
            raise RuntimeError("boom")

        cn.build_map = boom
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


def node_map(doc):
    return {n["id"]: n for n in doc["nodes"]}


class BuildMapTest(unittest.TestCase):
    def test_shape_and_integrity(self):
        root = make_repo(self, {**TS_REACT, "web/package.json": '{"dependencies": {"vue": "3"}}',
                                "web/ui/a.ts": "x\n", "tool/x.py": "x\n"})
        with capture_stderr():
            doc = cn.build_map(root)
        self.assertEqual(list(doc), ["format", "generator", "project", "notes", "tools", "nodes", "edges"])
        self.assertEqual(doc["format"], "codemap/1")
        self.assertEqual(doc["generator"]["name"], "codemap-notes")
        self.assertRegex(doc["generator"]["generatedAt"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d")
        ids = [n["id"] for n in doc["nodes"]]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(ids), len(set(ids)))
        by_id = node_map(doc)
        for node in doc["nodes"]:
            if node["parent"] is not None:
                self.assertIn(node["parent"], by_id, node["id"])
        for edge in doc["edges"]:
            self.assertIn(edge["from"], by_id)
            self.assertIn(edge["to"], by_id)
        for part in doc["notes"]["parts"]:
            for pkg in part["packages"]:
                self.assertEqual(by_id[pkg]["kind"], "package")
        for tool in doc["tools"]:
            for node_id in tool["nodes"]:
                self.assertEqual(by_id[node_id]["kind"], "external")

    def test_project_and_tree(self):
        root = make_repo(self, {**TS_REACT, "web/package.json": "{}", "web/ui/package.json": "{}",
                                "web/ui/a.ts": "x\n", "web/b/c.ts": "x\n"})
        with capture_stderr():
            doc = cn.build_map(root)
        self.assertEqual(doc["project"]["name"], "repo")
        self.assertEqual(doc["project"]["root"], ".")
        self.assertIsNone(doc["project"]["commit"])
        self.assertEqual(doc["project"]["languages"], ["typescript"])
        by_id = node_map(doc)
        self.assertEqual(by_id["project:"]["parent"], None)
        self.assertEqual(by_id["pkg:."]["parent"], "project:")
        self.assertEqual(by_id["dir:src"]["parent"], "pkg:.")
        app = by_id["file:src/App.tsx"]
        self.assertEqual((app["kind"], app["lang"], app["parent"], app["metrics"]["loc"]),
                         ("file", "typescript", "dir:src", 3))
        self.assertEqual(by_id["file:package.json"]["kind"], "asset")
        self.assertNotIn("file:README.md", by_id)
        # a package dir is a package node, never a dir node; files belong to the deepest package
        self.assertNotIn("dir:web", by_id)
        self.assertNotIn("dir:web/ui", by_id)
        self.assertEqual(by_id["file:web/ui/a.ts"]["parent"], "pkg:web/ui")
        self.assertEqual(by_id["pkg:web/ui"]["parent"], "project:")
        self.assertEqual(by_id["dir:web/b"]["parent"], "pkg:web")
        self.assertEqual(by_id["pkg:web"]["parent"], "project:")
        self.assertEqual(by_id["dir:src"]["metrics"]["children"], 2)

    def test_externals_tools_edges_and_dev_dependencies(self):
        files = dict(TS_REACT)
        files["package.json"] = (
            '{"name": "web", "dependencies": {"react": "1", "lodash": "1", "axios": "1", "@reduxjs/toolkit": "1"},'
            ' "devDependencies": {"vitest": "1"}}'
        )
        files["requirements.txt"] = "fastapi\n"
        with capture_stderr():
            doc = cn.build_map(make_repo(self, files))
        by_id = node_map(doc)
        react = by_id["ext:npm:react"]
        self.assertEqual((react["kind"], react["parent"], react["meta"]["ecosystem"], react["meta"]["category"]),
                         ("external", "project:", "npm", "ui"))
        self.assertEqual(by_id["ext:pip:fastapi"]["meta"]["category"], "http-server")
        self.assertEqual(by_id["ext:npm:vitest"]["meta"]["category"], "testing")
        self.assertEqual(by_id["ext:npm:axios"]["meta"]["category"], "data-fetching")
        self.assertEqual(by_id["ext:npm:lodash"]["meta"]["category"], "other")
        tools = {t["category"]: t["nodes"] for t in doc["tools"]}
        self.assertEqual(tools["ui"], ["ext:npm:react"])
        self.assertEqual(tools["state"], ["ext:npm:@reduxjs/toolkit"])
        self.assertEqual([t["category"] for t in doc["tools"]], sorted(tools))
        self.assertIn({"from": "pkg:.", "to": "ext:npm:react", "kind": "uses"}, doc["edges"])
        # devDependencies stay out of the notes overview
        self.assertNotIn("vitest", doc["notes"]["parts"][0]["libraries"])

    def test_entrypoints_are_tagged(self):
        root = make_repo(self, {"a/package.json": '{"main": "index.js"}', "a/index.js": "x\n", "a/b.js": "x\n",
                                "c/package.json": '{"main": "missing.js"}'})
        with capture_stderr():
            doc = cn.build_map(root)
        by_id = node_map(doc)
        self.assertEqual(by_id["file:a/index.js"]["tags"], ["entry"])
        self.assertNotIn("tags", by_id["file:a/b.js"])
        self.assertEqual(doc["project"]["entrypoints"], ["file:a/index.js"])

    def test_deterministic_and_no_absolute_paths(self):
        root = make_repo(self, TS_REACT)
        with capture_stderr():
            first = cn.dump_document(cn.build_map(root))
            second = cn.dump_document(cn.build_map(root))
        self.assertEqual(first, second)
        self.assertNotIn(root, first)
        self.assertIn("1970-01-01T00:00:00Z", first)  # no git: fixed timestamp keeps output reproducible

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_git_metadata_without_credentials(self):
        root = make_repo(self, {"a.py": "x\n"})
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@t", "GIT_COMMITTER_DATE": "2026-01-02T03:04:05+00:00"}
        for cmd in (["init", "-q"], ["add", "a.py"], ["commit", "-q", "-m", "m"],
                    ["remote", "add", "origin", "https://user:secret@github.com/o/r.git"]):
            subprocess.run(["git"] + cmd, cwd=root, check=True, env=env)
        head = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], cwd=root, check=True,
                              capture_output=True, text=True).stdout.strip()
        doc = cn.build_map(root)
        self.assertEqual(doc["project"]["commit"], head)
        self.assertEqual(doc["project"]["remote"], "https://github.com/o/r.git")
        self.assertTrue(doc["generator"]["generatedAt"].startswith("2026-01-02T03:04:05"))
        self.assertNotIn("secret", cn.dump_document(doc))


class DumpTest(unittest.TestCase):
    def test_one_entry_per_line_and_round_trip(self):
        doc = {"format": "codemap/1", "tools": [{"category": "ui", "nodes": ["a"]}], "nodes": [], "edges": [{"from": "a"}],
               "notes": {"languages": [], "parts": []}}
        text = cn.dump_document(doc)
        self.assertEqual(json.loads(text), doc)
        self.assertTrue(text.endswith("}\n"))
        self.assertIn('    {"category":"ui","nodes":["a"]}\n', text)
        self.assertIn('"nodes": []', text)

    def test_plain_documents_use_indent_two(self):
        doc = {"languages": [], "parts": [{"id": "x"}]}
        self.assertEqual(cn.dump_document(doc), json.dumps(doc, indent=2) + "\n")


class MapCliTest(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, TS_REACT)
        self.out = os.path.join(os.path.dirname(self.root), "out.json")

    def test_default_is_a_codemap_document(self):
        self.assertEqual(run_main([self.root, "--out", self.out])[0], 0)
        doc = json.loads(read(self.out))
        self.assertEqual(doc["format"], "codemap/1")
        self.assertIn("nodes", doc)

    def test_notes_only_flag(self):
        self.assertEqual(run_main([self.root, "--notes-only", "--out", self.out])[0], 0)
        self.assertEqual(list(json.loads(read(self.out))), ["languages", "parts"])

    def test_notes_only_default_name(self):
        code, _ = run_main([self.root, "--notes-only"], cwd=os.path.dirname(self.root))
        self.assertEqual(code, 0)
        self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(self.root), "notes-repo.json")))


DOTNET = {
    "Api/Api.csproj": (
        '<Project Sdk="Microsoft.NET.Sdk.Web">\n<PropertyGroup><AssemblyName>Shop.Api</AssemblyName>'
        '<OutputType>Exe</OutputType></PropertyGroup>\n<ItemGroup>\n'
        '<PackageReference Include="Newtonsoft.Json" Version="13.0.1" />\n'
        '<PackageReference Version="1.0" Include="Serilog" />\n</ItemGroup></Project>'
    ),
    "Api/Program.cs": "using Shop.Core;\nusing Newtonsoft.Json;\nusing System;\nvar app = x;\napp.MapGet(\"/a\", () => 1);\n",
    "Api/Controllers/OrdersController.cs": "namespace Shop.Api;\n[HttpGet]\nclass C {}\n",
    "Core/Core.csproj": '<Project Sdk="Microsoft.NET.Sdk"></Project>',
    "Core/Order.cs": "namespace Shop.Core\n{\n class Order {}\n}\n",
}
CPP = {
    "CMakeLists.txt": (
        "# find_package(Nope)\ncmake_minimum_required(VERSION 3.20)\nproject(viewer)\n"
        "find_package(Qt6 REQUIRED COMPONENTS Widgets)\nfind_package(Boost)\nadd_executable(viewer src/main.cpp)\n"
    ),
    "src/main.cpp": '#include "util.h"\n#include <boost/asio.hpp>\n#include <vector>\n#include "core/engine.hpp"\nint main(){}\n',
    "src/util.h": "#pragma once\n",
    "include/core/engine.hpp": "#pragma once\n",
}
PYAPP = {
    "requirements.txt": "PyYAML\nrequests\n",
    "app/__init__.py": "",
    "app/main.py": "import yaml\nfrom app import util\nfrom .models import User\nfrom . import helpers\n"
                   "import os, requests\nfrom app.util import f\nimport app.util\n",
    "app/util.py": "x = 1\n",
    "app/models.py": "",
    "app/helpers.py": "",
}


def edge(doc, src, dst):
    found = [e for e in doc["edges"] if e["from"] == src and e["to"] == dst]
    return found[0] if found else None


class MoreLanguagesTest(unittest.TestCase):
    def test_display_lang_and_ids(self):
        self.assertEqual(cn.display_lang("a/B.cs"), "C#")
        self.assertEqual(cn.display_lang("a.c"), "C")
        self.assertEqual(cn.display_lang("a.h"), "C")
        for ext in ("cpp", "cc", "cxx", "hpp", "hh"):
            self.assertEqual(cn.display_lang(f"a.{ext}"), "C++")
        self.assertEqual([cn.lang_id(x) for x in ("C#", "C", "C++", "TypeScript")], ["csharp", "c", "cpp", "typescript"])

    def test_generated_csharp_and_obj_dir_are_skipped(self):
        root = make_repo(self, {"a.cs": "x\n", "Form.Designer.cs": "// <auto-generated>\nx\n", "obj/b.cs": "x\n"})
        with capture_stderr():
            files = cn.list_files(root)
        self.assertEqual(files, ["Form.Designer.cs", "a.cs"])
        got = [s["path"] for s in cn.scan_sources(root, files)]
        self.assertEqual(got, ["a.cs"])

    def test_header_follows_the_languages_of_its_package(self):
        with capture_stderr():
            cpp = cn.build_notes(make_repo(self, CPP))
            c = cn.build_notes(make_repo(self, {"main.c": '#include "a.h"\n', "a.h": "x\n"}))
        self.assertEqual([l["language"] for l in cpp["languages"]], ["C++"])
        self.assertEqual(cpp["languages"][0]["files"], 3)
        self.assertEqual([l["language"] for l in c["languages"]], ["C"])
        self.assertEqual(c["languages"][0]["files"], 2)


class MoreManifestsTest(unittest.TestCase):
    def test_find_packages(self):
        got = cn.find_packages(["a/X.csproj", "CMakeLists.txt", "vcpkg.json", "conanfile.txt", "Makefile", "x.sln"])
        self.assertEqual(got, {"a": ["X.csproj"], ".": ["CMakeLists.txt", "conanfile.txt", "vcpkg.json"]})

    def test_csproj(self):
        m = cn.parse_csproj(DOTNET["Api/Api.csproj"])
        self.assertEqual(m["name"], "Shop.Api")
        self.assertEqual(sorted(m["deps"]), ["Microsoft.NET.Sdk.Web", "Newtonsoft.Json", "Serilog"])
        self.assertTrue(m["scripts"])
        m = cn.parse_csproj('<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><UseWPF>true</UseWPF></PropertyGroup>'
                            '<PackageReference Update="x" /></Project>')
        self.assertEqual(m["deps"], ["Microsoft.WindowsDesktop.App.WPF"])
        self.assertFalse(m["scripts"])
        self.assertEqual(cn.parse_csproj("")["deps"], [])

    def test_cmake(self):
        m = cn.parse_cmake(CPP["CMakeLists.txt"] + "FetchContent_Declare(fmt GIT_REPOSITORY x)\n")
        self.assertEqual(m["name"], "viewer")
        self.assertEqual(sorted(m["deps"]), ["Boost", "Qt6", "fmt"])
        self.assertTrue(m["scripts"])
        self.assertFalse(cn.parse_cmake("add_library(a b.c)\n")["scripts"])

    def test_vcpkg_and_conan(self):
        m = cn.parse_vcpkg('{"name": "app", "dependencies": ["fmt", {"name": "boost-asio"}, 3, null]}')
        self.assertEqual((m["name"], m["deps"]), ("app", ["fmt", "boost-asio"]))
        self.assertEqual(cn.parse_vcpkg('{"dependencies": null}')["deps"], [])
        m = cn.parse_conan("[requires]\nfmt/10.1.1\nboost/1.83.0@user/chan\n# c\n[generators]\nCMakeDeps\n")
        self.assertEqual(m["deps"], ["fmt", "boost"])

    def test_externals_carry_their_ecosystem(self):
        root = make_repo(self, {**DOTNET, "vcpkg.json": '{"dependencies": ["fmt"]}'})
        with capture_stderr():
            m = cn.load_manifest(root, "Api", ["Api.csproj"])
            v = cn.load_manifest(root, ".", ["vcpkg.json"])
        self.assertIn(("nuget", "Serilog", False), m["externals"])
        self.assertEqual(v["externals"], [("vcpkg", "fmt", False)])


class MoreRolesTest(unittest.TestCase):
    def test_frameworks_roles_platforms(self):
        self.assertEqual(cn.detect_frameworks(["Microsoft.NET.Sdk.Web", "Qt6", "Microsoft.WindowsDesktop.App.WPF"]),
                         ["ASP.NET Core", "Qt", "WPF"])
        self.assertEqual(cn.role_of(sig(["ASP.NET Core"])), "backend")
        self.assertEqual(cn.role_of(sig(["ASP.NET Core"], endpoints=1)), "api")
        for fw in ("WPF", "Windows Forms", "MAUI", "Qt"):
            self.assertEqual(cn.role_of(sig([fw])), "desktop")
        self.assertEqual(cn.platforms_of("backend", ["C#"]), [".NET"])
        self.assertEqual(cn.platforms_of("other", ["C", "C++"]), ["Native"])

    def test_dotnet_part(self):
        with capture_stderr():
            notes = cn.build_notes(make_repo(self, DOTNET))
        by_id = {p["id"]: p for p in notes["parts"]}
        api = by_id["part:Api"]
        self.assertEqual((api["name"], api["role"], api["frameworks"], api["platforms"]),
                         ("Shop.Api", "api", ["ASP.NET Core"], [".NET"]))
        self.assertEqual(api["libraries"], ["Newtonsoft.Json", "Serilog"])
        self.assertEqual(by_id["part:Core"]["role"], "other")

    def test_cpp_part(self):
        with capture_stderr():
            notes = cn.build_notes(make_repo(self, CPP))
        part = notes["parts"][0]
        self.assertEqual((part["name"], part["role"], part["frameworks"], part["libraries"], part["languages"]),
                         ("viewer", "desktop", ["Qt"], ["Boost"], ["C++"]))
        self.assertEqual(part["platforms"], ["Desktop", "Native"])


class ImportEdgesTest(unittest.TestCase):
    def test_python(self):
        with capture_stderr():
            doc = cn.build_map(make_repo(self, PYAPP))
        e = edge(doc, "file:app/main.py", "file:app/util.py")
        self.assertEqual((e["kind"], e["count"], e["at"]), ("imports", 3, [{"path": "app/main.py", "line": 2}]))
        self.assertEqual(edge(doc, "file:app/main.py", "file:app/models.py")["at"][0]["line"], 3)
        self.assertEqual(edge(doc, "file:app/main.py", "file:app/helpers.py")["at"][0]["line"], 4)
        self.assertEqual(edge(doc, "file:app/main.py", "ext:pip:requests")["at"][0]["line"], 5)
        self.assertIsNotNone(edge(doc, "file:app/main.py", "ext:pip:pyyaml"))  # yaml -> PyYAML
        self.assertIsNone(edge(doc, "file:app/main.py", "file:app/__init__.py"))
        targets = {e["to"] for e in doc["edges"] if e["from"] == "file:app/main.py" and e["kind"] == "imports"}
        self.assertEqual(len(targets), 5)  # os is dropped
        by_id = node_map(doc)
        self.assertEqual(by_id["file:app/main.py"]["metrics"]["fanOut"], 5)
        self.assertEqual(by_id["file:app/util.py"]["metrics"]["fanIn"], 1)

    def test_python_closest_module_wins_and_bad_relative_is_dropped(self):
        files = {"a/x/main.py": "import util\nfrom ... import nothing\n", "a/x/util.py": "", "b/y/util.py": ""}
        with capture_stderr():
            doc = cn.build_map(make_repo(self, files))
        self.assertIsNotNone(edge(doc, "file:a/x/main.py", "file:a/x/util.py"))
        self.assertIsNone(edge(doc, "file:a/x/main.py", "file:b/y/util.py"))

    def test_c_and_cpp_includes(self):
        with capture_stderr():
            doc = cn.build_map(make_repo(self, CPP))
        self.assertEqual(edge(doc, "file:src/main.cpp", "file:src/util.h")["at"][0]["line"], 1)
        self.assertEqual(edge(doc, "file:src/main.cpp", "file:include/core/engine.hpp")["at"][0]["line"], 4)
        self.assertEqual(edge(doc, "file:src/main.cpp", "ext:cmake:Boost")["at"][0]["line"], 2)
        self.assertEqual(len([e for e in doc["edges"] if e["from"] == "file:src/main.cpp"]), 3)  # <vector> dropped

    def test_csharp_usings(self):
        with capture_stderr():
            doc = cn.build_map(make_repo(self, DOTNET))
        self.assertEqual(edge(doc, "file:Api/Program.cs", "file:Core/Order.cs")["at"][0]["line"], 1)
        self.assertEqual(edge(doc, "file:Api/Program.cs", "ext:nuget:Newtonsoft.Json")["at"][0]["line"], 2)
        self.assertEqual(len([e for e in doc["edges"] if e["from"] == "file:Api/Program.cs"]), 2)  # System dropped

    def test_csharp_namespace_with_many_files_is_capped(self):
        files = {"Lib/L.csproj": "<Project/>", "App/A.csproj": "<Project/>", "App/Main.cs": "using Lib;\n"}
        files.update({f"Lib/C{i:02d}.cs": "namespace Lib;\n" for i in range(15)})
        with capture_stderr():
            doc = cn.build_map(make_repo(self, files))
        self.assertEqual(len([e for e in doc["edges"] if e["from"] == "file:App/Main.cs"]), cn.MAX_NAMESPACE_LINKS)

    def test_edges_always_point_at_existing_nodes(self):
        files = {**PYAPP, **{"cpp/" + k: v for k, v in CPP.items()}, **{"net/" + k: v for k, v in DOTNET.items()}}
        with capture_stderr():
            doc = cn.build_map(make_repo(self, files))
        ids = set(node_map(doc))
        self.assertTrue(all(e["from"] in ids and e["to"] in ids for e in doc["edges"]))


class LooseRootFilesTest(unittest.TestCase):
    def test_non_source_files_outside_every_package(self):
        # README and solution file sit at the root, every source file lives in a package
        files = {"README.md": "x\n", "App.sln": "x\n", "Api/Api.csproj": "<Project/>", "Api/P.cs": "x\n"}
        with capture_stderr():
            notes = cn.build_notes(make_repo(self, files))
            doc = cn.build_map(make_repo(self, files))
        self.assertEqual([p["id"] for p in notes["parts"]], ["part:Api"])
        self.assertEqual(doc["project"]["name"], "repo")


if __name__ == "__main__":
    unittest.main()
