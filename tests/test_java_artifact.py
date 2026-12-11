"""Release integrity and build isolation without starting or stopping services."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from java_artifact import ArtifactError, JavaArtifacts


class JavaArtifactTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = JavaArtifacts(Path(self.directory.name) / 'project')
        self.store.build.parent.mkdir(parents=True)
        self.store.build.write_bytes(b'first-build')

    def test_rebuild_cannot_replace_the_running_release_and_reuses_identical_artifacts(self):
        first = self.store.stage()
        inode = first.stat().st_ino
        self.assertEqual(self.store.stage(), first)
        self.assertEqual(first.stat().st_ino, inode)
        self.store.build.write_bytes(b'new-build')
        second = self.store.stage()
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_bytes(), b'first-build')
        self.assertEqual(first.stat().st_mode & 0o777, 0o400)
        self.assertEqual(list(self.store.releases.glob('.stage-*')), [])

    def test_last_successful_selection_survives_new_and_failed_builds(self):
        first = self.store.stage()
        self.store.remember(first)
        self.store.build.write_bytes(b'candidate')
        candidate = self.store.stage()
        self.assertEqual(self.store.selected(), first)
        self.store.remember(candidate)
        self.assertEqual(self.store.selected(), candidate)
        self.assertEqual(self.store.selection.stat().st_mode & 0o777, 0o600)

    def test_corruption_and_foreign_artifacts_are_rejected(self):
        artifact = self.store.stage()
        artifact.chmod(0o600)
        artifact.write_bytes(b'corrupted')
        with self.assertRaises(ArtifactError):
            self.store.validate(artifact)
        with self.assertRaises(ArtifactError):
            self.store.stage()
        with self.assertRaises(ArtifactError):
            self.store.validate(self.store.build)

    def test_release_and_selection_symlinks_are_rejected(self):
        artifact = self.store.stage()
        artifact.unlink()
        artifact.symlink_to(self.store.build)
        self.assertFalse(self.store.is_release(artifact))
        with self.assertRaises(ArtifactError):
            self.store.stage()
        self.store.selection.symlink_to(self.store.build)
        with self.assertRaises(ArtifactError):
            self.store.selected()

    def test_release_directory_symlink_is_rejected_before_writing(self):
        self.store.runtime.mkdir()
        outside = Path(self.directory.name) / 'outside'
        outside.mkdir()
        self.store.releases.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ArtifactError):
            self.store.stage()
        self.assertEqual(list(outside.iterdir()), [])

    def test_build_guard_protects_a_direct_jar_but_allows_immutable_releases(self):
        proc = Path(self.directory.name) / 'proc'
        process = proc / '123'
        process.mkdir(parents=True)
        (process / 'cwd').symlink_to(self.store.root, target_is_directory=True)
        (process / 'cmdline').write_bytes(os.fsencode('/jdk/bin/java\0-jar\0' + str(self.store.build) + '\0'))
        with self.assertRaisesRegex(ArtifactError, 'restart-backend'):
            self.store.check_build_safety(proc)
        artifact = self.store.stage()
        (process / 'cmdline').write_bytes(os.fsencode('/jdk/bin/java\0-jar\0' + str(artifact) + '\0'))
        self.store.check_build_safety(proc)


if __name__ == '__main__':
    unittest.main()
