import codecs
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "plugins/compass/skills/compass-setup/scripts/setup.py"
PACKAGE = ROOT / "scripts/package_compass.py"
FRAMEWORK = SETUP.parents[1] / "assets/compass"


def common_files(directory, *, ignore_source_cache=False):
    files = {}
    for path in directory.rglob("*"):
        if path.is_file():
            if ignore_source_cache and ("__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}):
                continue
            data = path.read_bytes()
            if path.suffix.lower() in {".md", ".py", ".json", ".yaml", ".yml"}:
                data = data.replace(b"\r\n", b"\n")
            files[path.relative_to(directory).as_posix()] = data
    return files


class PluginSetupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name) / "テスト project"
        self.project.mkdir()

    def run_setup(self, *args, success=True):
        result = subprocess.run(
            [sys.executable, str(SETUP), "--project", str(self.project), *args],
            capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr)
        return result

    def test_upgrade_retires_only_the_distributed_blank_defect_template(self):
        self.run_setup()
        compass = self.project / ".compass"
        old = compass / "documents/templates/defect-log.md"
        template = old.with_name("unit-testing-defect-log.md").read_text(encoding="utf-8")
        legacy = "\n".join(line for line in template.splitlines()
                           if not line.startswith(("| 対象工程 |", "| 日時表記 |"))) + "\n"
        legacy = legacy.replace("# 単体試験不具合管理表", "# 不具合管理表").replace("日時 |", "日時（UTC） |")
        old.write_bytes(legacy.replace("\n", "\r\n").encode("utf-8"))
        saved = compass / "records/defect-log.md"
        saved.write_bytes(b"project observations")
        self.run_setup("--update")
        self.assertFalse(old.exists())
        self.assertEqual(saved.read_bytes(), b"project observations")
        old.write_bytes(b"edited local template")
        self.run_setup("--update")
        self.assertEqual(old.read_bytes(), b"edited local template")

    def test_fresh_install_matches_package_and_has_no_project_records(self):
        self.run_setup()
        actual = common_files(self.project / ".compass")
        self.assertEqual(actual, common_files(SETUP.parents[1] / "assets/compass", ignore_source_cache=True))
        subprocess.run([sys.executable, str(PACKAGE), "--check"], cwd=ROOT, check=True, capture_output=True)
        self.assertIn("guide/python/README.md", actual)
        self.assertIn("workflow/phase/investigation/references/cost-estimate.md", actual)
        self.assertNotIn("workflow/phase/investigation/references/cost-estimate.xlsx", actual)
        self.assertNotIn("documents/scripts/export_excel.py", actual)
        self.assertNotIn("documents/excel-export.md", actual)
        self.assertEqual({p for p in actual if p.startswith("records/")}, {"records/README.md"})
        self.assertTrue((self.project / "AGENTS.md").is_file())
        self.assertFalse((self.project / "CLAUDE.md").exists())
        self.assertFalse((self.project / ".claude").exists())
        self.assertIn("今回の変更 0 件", self.run_setup().stdout)

    def test_principles_and_conditional_rules_are_reachable_after_install(self):
        self.run_setup()
        compass = self.project / ".compass"
        setup_skill = SETUP.parents[1] / "SKILL.md"
        bundled = setup_skill.parent / "assets/compass"
        routes = {
            setup_skill: [bundled / "principles/README.md"],
            self.project / "AGENTS.md": [compass / "README.md"],
            compass / "README.md": [
                compass / "principles/README.md",
                compass / "workflow/README.md",
                compass / "workflow/clarify-purpose/SKILL.md",
                compass / "workflow/change-control/SKILL.md",
                compass / "documents/article-standards.md",
            ],
            compass / "principles/README.md": [compass / "principles/do-not-lie.md"],
            compass / "workflow/README.md": [compass / "workflow/clarify-purpose/SKILL.md",
                                              compass / "workflow/change-control/SKILL.md"],
            compass / "workflow/preflight/SKILL.md": [compass / "workflow/clarify-purpose/SKILL.md",
                                                       compass / "workflow/change-control/SKILL.md"],
            compass / "workflow/clarify-purpose/SKILL.md": [compass / "workflow/issue-tracking/SKILL.md"],
            compass / "documents/README.md": [compass / "documents/article-standards.md"],
        }
        requirements = compass / "workflow/phase/requirements-definition"
        prototype = requirements / "screen-prototype/SKILL.md"
        changes = compass / "workflow/change-control/SKILL.md"
        routes[changes] = [changes.parent / "references/change-impact-template.md", compass / "documents/phase-gates.md"]
        routes[compass / "workflow/phase/release/SKILL.md"] = [changes]
        routes[requirements / "SKILL.md"] = [prototype]
        routes[prototype] = [
            compass / "workflow/issue-tracking/SKILL.md",
            requirements / "screen-prototype/references/review-example.md",
        ]
        for source, targets in routes.items():
            links = re.findall(r"\[[^\]]*\]\(([^)]+)\)", source.read_text(encoding="utf-8-sig"))
            local_paths = {(source.parent / link).resolve() for link in links if "://" not in link}
            for target in targets:
                with self.subTest(source=source.name, target=target):
                    self.assertIn(target, local_paths)
                    self.assertTrue(target.is_file())

    def test_update_preserves_records_and_existing_project_instructions(self):
        records = self.project / ".compass/records"
        records.mkdir(parents=True)
        for name in ("issue-log.md", "phase-gates.sqlite3"):
            (records / name).write_bytes(b"existing project record")
        agents = self.project / "AGENTS.md"
        agents.write_bytes(codecs.BOM_UTF8 + b"# Team rules\r\n")
        claude = self.project / ".claude/CLAUDE.md"
        claude.parent.mkdir()
        example = b"Keep this example:\r\n```text\r\n@../AGENTS.md\r\n```\r\n"
        claude.write_bytes(example)
        self.run_setup()
        self.assertTrue(agents.read_bytes().startswith(codecs.BOM_UTF8 + b"# Team rules\r\n"))
        self.assertEqual(claude.read_bytes(), example + b"\r\n@../AGENTS.md\r\n")
        guide = self.project / ".compass/guide/python/README.md"
        guide.write_bytes(b"Local guide")
        self.assertIn("guide", self.run_setup(success=False).stderr)
        self.assertEqual(guide.read_bytes(), b"Local guide")
        self.run_setup("--update")
        self.assertIn("Python", guide.read_text(encoding="utf-8"))
        self.assertIn("今回の変更 0 件", self.run_setup().stdout)
        for name in ("issue-log.md", "phase-gates.sqlite3"):
            self.assertEqual((records / name).read_bytes(), b"existing project record")

    def test_setup_can_report_success_with_cp932_output(self):
        target = self.project / "備品🧭"
        target.mkdir()
        result = subprocess.run(
            [sys.executable, str(SETUP), "--project", str(target)],
            env={**os.environ, "PYTHONIOENCODING": "cp932:strict"},
            capture_output=True, encoding="cp932",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("今回の変更", result.stdout)
        self.assertTrue((target / ".compass/README.md").is_file())


class PackagingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        for name in ("scripts/package_compass.py", ".gitignore", "README.md",
                     ".agents/plugins/marketplace.json", ".claude-plugin/marketplace.json"):
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        shutil.copytree(ROOT / "plugins", self.repo / "plugins",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        self.framework = self.repo / FRAMEWORK.relative_to(ROOT)

    def package(self, *args, success=True):
        result = subprocess.run(
            [sys.executable, "scripts/package_compass.py", *args], cwd=self.repo,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            capture_output=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0 if success else 1, result.stdout + result.stderr)
        return result

    def test_package_rejects_a_missing_codex_stop_hook(self):
        manifest_path = self.repo / "plugins/compass/plugin.json"
        manifest = json.loads(manifest_path.read_bytes())
        manifest["extensions"]["com.openai"]["hooks"] = "./hooks/missing.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        result = self.package("--check", success=False)
        self.assertIn("hook", result.stderr)

    def test_package_uses_canonical_assets_without_a_root_installation(self):
        asset = self.framework / "guide/new-tool/example.bin"
        asset.parent.mkdir()
        asset.write_bytes(b"binary fixture")
        member = asset.relative_to(self.repo).as_posix()
        subprocess.run(["git", "add", "--", member], cwd=self.repo, check=True)
        cache = self.framework / "documents/scripts/__pycache__/local.pyc"
        cache.parent.mkdir(exist_ok=True)
        cache.write_bytes(b"local cache")
        self.package("--check")
        self.package("--dist")
        self.package("--dist", "--check")
        archive, = (self.repo / "dist").glob("*.zip")
        with ZipFile(archive) as z:
            self.assertEqual(z.read(member), b"binary fixture")
            self.assertFalse(any(name.startswith(".compass/") for name in z.namelist()))
            self.assertNotIn(cache.relative_to(self.repo).as_posix(), z.namelist())
        target = self.repo / "consumer"
        target.mkdir()
        subprocess.run([sys.executable, str(self.repo / SETUP.relative_to(ROOT)), "--project", str(target)],
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"}, check=True, capture_output=True)
        self.assertEqual((target / ".compass" / asset.relative_to(self.framework)).read_bytes(), b"binary fixture")
        self.assertFalse((target / ".compass" / cache.relative_to(self.framework)).exists())
        asset.unlink()
        asset.parent.rmdir()
        asset.parent.write_bytes(b"replacement")
        self.package("--dist", "--check", success=False)
        self.package("--dist")
        with ZipFile(archive) as z:
            self.assertNotIn(member, z.namelist())
            self.assertEqual(z.read(asset.parent.relative_to(self.repo).as_posix()), b"replacement")
        self.assertFalse((self.repo / ".compass").exists())

    def test_root_copy_and_its_records_never_feed_back_into_the_plugin(self):
        original = common_files(self.framework)
        local = self.repo / ".compass"
        (local / "records").mkdir(parents=True)
        (local / "README.md").write_text("Local version", encoding="utf-8")
        (local / "records/issue-log.md").write_text("Private decision", encoding="utf-8")
        subprocess.run(["git", "check-ignore", "-q", ".compass/README.md"], cwd=self.repo, check=True)
        subprocess.run(["git", "add", "-f", ".compass/records/issue-log.md"], cwd=self.repo, check=True)
        self.package()
        self.package("--dist")
        self.assertEqual(common_files(self.framework), original)
        archive, = (self.repo / "dist").glob("*.zip")
        with ZipFile(archive) as z:
            self.assertFalse(any(name.endswith("records/issue-log.md") for name in z.namelist()))
        self.assertEqual((local / "README.md").read_text(encoding="utf-8"), "Local version")

    def test_invalid_canonical_records_are_reported_and_preserved(self):
        record = self.framework / "records/issue-log.md"
        record.write_bytes(b"private")
        self.assertIn("records/issue-log.md", self.package("--check", success=False).stderr)
        self.assertEqual(record.read_bytes(), b"private")


if __name__ == "__main__":
    unittest.main()
