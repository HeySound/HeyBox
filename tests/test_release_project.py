"""Release assembly tests with a tiny, isolated fnpack tree."""
from hashlib import sha256
import os
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import release_project as project


class ProjectTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.package = self.root / "dist/package"
        self.title = "HeyBox-1.0.0-x86_64-fnpack-project"
        self.target = self.root / "dist" / (self.title + ".tar.gz")
        self.readme = self.root / "docs/local-build.md"
        self.put(self.readme, b"Build locally\n")
        self.source("docs/dependencies.md", "app/DEPENDENCIES.md", b"Dependencies\n")
        for prefix, (folder, names) in project.FILES.items():
            for name in names.split():
                data = b"appname=heybox\nversion=1.0.0\nplatform=x86\n" if name == "manifest" else b"x"
                self.source(Path(folder) / name, Path(prefix) / name, data)
        pins = {}
        for key in project.PINS:
            name = key + "/example"
            self.put(self.package / name, b"demo")
            row = f"{sha256(b'demo').hexdigest()}  {name}\n"
            pins[key] = sha256(row.encode()).hexdigest()
        self.enterContext(patch.object(project, "PINS", pins))
        helpers = {"app/bin/heybox-music", "app/notices/heybox-music-source.zip",
                   "app/bin/heybox-mili", "app/notices/heybox-mili-source.zip"}
        for name in helpers:
            self.put(self.package / name, b"helper")
        self.enterContext(patch.object(project, "helper_digests", side_effect=lambda root:
                                       {name: sha256(b"helper").hexdigest() for name in helpers}))

    def test_rejects_changed_music_helper_and_missing_source(self):
        binary = self.package / "app/bin/heybox-music"
        binary.write_bytes(b"other")
        with self.assertRaises(ValueError):
            project.release(self.root)
        binary.write_bytes(b"helper")
        (self.package / "app/notices/heybox-music-source.zip").unlink()
        with self.assertRaises(ValueError):
            project.release(self.root)

    def test_rejects_replaced_voice_helper_or_missing_source(self):
        binary = self.package / "app/bin/heybox-mili"
        binary.write_bytes(b"other")
        with self.assertRaises(ValueError):
            project.release(self.root)
        binary.write_bytes(b"helper")
        (self.package / "app/notices/heybox-mili-source.zip").unlink()
        with self.assertRaises(ValueError):
            project.release(self.root)

    @staticmethod
    def put(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def source(self, src, destination, content):
        self.put(self.root / src, content)
        self.put(self.package / destination, content)

    def test_reproducible_contents_permissions_and_checksums(self):
        self.assertEqual(project.release(self.root), self.target)
        first = self.target.read_bytes()
        os.utime(self.readme, (946684800, 946684800))
        (self.package / "cmd/main").chmod(0o755)
        (self.package / "app/heybox/app.js").chmod(0o777)
        self.assertEqual(project.release(self.root).read_bytes(), first)
        with tarfile.open(self.target) as archive:
            contents = {}
            for info in archive:
                self.assertTrue(info.name == self.title or info.name.startswith(self.title + "/"))
                self.assertEqual((info.uid, info.gid, info.uname, info.gname, info.mtime), (0, 0, "", "", 0))
                self.assertFalse(info.pax_headers)
                self.assertTrue(info.isdir() or info.isfile())
                name = info.name.removeprefix(self.title + "/")
                executable = info.isdir() or name.startswith(("heybox/cmd/", "heybox/app/bin/"))
                self.assertEqual(info.mode, 0o755 if executable else 0o644)
                if info.isfile():
                    self.assertNotIn(name, contents)
                    contents[name] = archive.extractfile(info).read()
        sums = contents.pop("SHA256SUMS")
        expected = {"README.md": self.readme.read_bytes()}
        for path in self.package.rglob("*"):
            if path.is_file():
                expected["heybox/" + path.relative_to(self.package).as_posix()] = path.read_bytes()
        self.assertEqual(contents, expected)
        rows = "".join(f"{sha256(data).hexdigest()}  {name}\n" for name, data in sorted(expected.items()))
        self.assertEqual(sums, rows.encode())

    def test_rejects_extras_even_in_dependency_directories(self):
        for name in ("._ICON.PNG", "heybox.fpk", "app/.DS_Store", "app/heybox/private.py",
                     "cmd/key.pem", "app/models/recording.wav", "app/vendor/unrelated.py"):
            with self.subTest(name=name):
                extra = self.package / name
                self.put(extra, b"unrelated")
                with self.assertRaises(ValueError):
                    project.release(self.root)
                self.assertFalse(self.target.exists())
                extra.unlink()

    def test_rejects_stale_or_missing_files_without_replacing_last_release(self):
        self.target.write_bytes(b"previous")
        changed = self.package / "app/heybox/assistant.py"
        changed.write_bytes(b"another revision")
        with self.assertRaises(ValueError):
            project.release(self.root)
        changed.unlink()
        with self.assertRaises(ValueError):
            project.release(self.root)
        self.assertEqual(self.target.read_bytes(), b"previous")

    def test_rejects_changed_pinned_content(self):
        (self.package / "app/models/example").write_bytes(b"replaced")
        with self.assertRaises(ValueError):
            project.release(self.root)

    def test_rejects_links_to_files_or_directories(self):
        self.target.symlink_to(self.readme)
        with self.assertRaises(ValueError):
            project.release(self.root)
        self.target.unlink()
        main = self.package / "cmd/main"
        main.unlink()
        main.symlink_to(self.root / "fnos/cmd/main")
        with self.assertRaises(ValueError):
            project.release(self.root)
        main.unlink()
        main.write_bytes(b"x")
        (self.package / "link").symlink_to(self.root / "docs", target_is_directory=True)
        with self.assertRaises(ValueError):
            project.release(self.root)

    def test_rejects_local_paths_and_private_material(self):
        for value in (b"/Users/example/folder", b"-----BEGIN PRIVATE KEY-----"):
            self.readme.write_bytes(value)
            with self.assertRaises(ValueError):
                project.release(self.root)
        self.readme.write_bytes(b"Build locally")
        self.source("heybox/agent.py", "app/heybox/agent.py", b"api_key = 'example_value'")
        with self.assertRaises(ValueError):
            project.release(self.root)

    def test_checks_manifest_before_choosing_output(self):
        for value in (b"version=../../test", b"version=1.0.0\nversion=2.0.0", b"version=1.0.0\nplatform=arm"):
            self.source("fnos/manifest", "manifest", b"appname=heybox\nplatform=x86\n" + value)
            with self.assertRaises(ValueError):
                project.release(self.root)
