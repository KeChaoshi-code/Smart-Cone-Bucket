"""Lifecycle guards: project ownership, PID reuse, port collisions and browser IPC."""
import os
from pathlib import Path
import signal
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import manage_project as lifecycle


def process(pid, ppid, cwd, *args, started='100'):
    return lifecycle.Process(pid, ppid, started, 'S', cwd, tuple(args))


class ProjectLifecycleTests(unittest.TestCase):
    def test_process_identification_requires_project_directory_and_command(self):
        own = process(10, 1, lifecycle.ROOT, 'python', '-m', 'uvicorn', 'app.main:app')
        self.assertTrue(lifecycle.matches_role(own, 'backend'))
        foreign = process(20, 1, Path('/tmp/another-project'), *own.args)
        self.assertFalse(lifecycle.matches_role(foreign, 'backend'))
        unrelated = process(30, 1, lifecycle.ROOT, 'python', 'another_program.py')
        self.assertFalse(lifecycle.matches_role(unrelated, 'backend'))
        other_script = process(31, 1, lifecycle.FRONTEND, 'npm run developer')
        self.assertFalse(lifecycle.matches_role(other_script, 'frontend'))

    def test_frontend_roots_exclude_vite_child_and_preserve_unrelated_processes(self):
        npm = process(10, 1, lifecycle.FRONTEND, 'npm run dev --port 8080')
        shell = process(11, 10, lifecycle.FRONTEND, 'sh', '-c', 'vite')
        vite = process(12, 11, lifecycle.FRONTEND, 'node', str(lifecycle.FRONTEND / 'node_modules/.bin/vite'))
        foreign = process(20, 1, Path('/tmp/another-project'), 'npm run dev')
        snapshot = {p.pid: p for p in (npm, shell, vite, foreign)}
        self.assertEqual(lifecycle.roots('frontend', snapshot), [npm])
        self.assertEqual({p.pid for p in lifecycle.descendants([npm], snapshot)}, {10, 11, 12})

    def test_java_identity_requires_the_exact_project_jar_and_excludes_cli_tools(self):
        jar = str(lifecycle.ROOT / 'backend-java/target/risk-platform-backend-1.0.0.jar')
        own = process(10, 1, lifecycle.ROOT, '/jdk/bin/java', '-Drisk.lifecycle=true', '-jar', jar)
        self.assertEqual(lifecycle.backend_kind(own), 'java')
        self.assertTrue(lifecycle.matches_role(own, 'backend'))
        for args in [('/jdk/bin/java', '-Drisk.lifecycle=true', '-jar', '/tmp/another.jar'),
                     ('/jdk/bin/java', '-jar', jar),
                     ('/jdk/bin/java', '-Drisk.lifecycle=true', '-jar', jar, '--migrate'),
                     ('/jdk/bin/java', '-Drisk.lifecycle=true', '-jar', jar, '--database-check'),
                     ('/jdk/bin/java', '-Drisk.lifecycle=true', '-jar', jar, '--version'),
                     ('echo', '-jar', jar)]:
            self.assertFalse(lifecycle.matches_role(process(11, 1, lifecycle.ROOT, *args), 'backend'))
        self.assertFalse(lifecycle.matches_role(process(12, 1, Path('/tmp'), *own.args), 'backend'))

    def test_start_cannot_silently_reuse_a_different_backend(self):
        own = process(10, 1, lifecycle.ROOT, 'python', '-m', 'uvicorn', 'app.main:app')
        with patch.object(lifecycle, 'processes', return_value={10: own}), patch.object(lifecycle.subprocess, 'Popen') as spawn:
            with self.assertRaises(lifecycle.LifecycleError):
                lifecycle.start_component('backend', [], 'java')
            spawn.assert_not_called()

    def test_private_release_identity_requires_the_project_marker_and_exact_directory(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            store = lifecycle.JavaArtifacts(project)
            store.build.parent.mkdir(parents=True)
            store.build.write_bytes(b'fixture')
            artifact = store.stage()
            with patch.object(lifecycle, 'ROOT', project), patch.object(lifecycle, 'JAVA_ARTIFACTS', store):
                own = process(10, 1, project, '/jdk/bin/java', '-Drisk.lifecycle=true', '-jar', str(artifact))
                self.assertEqual(lifecycle.backend_kind(own), 'java')
                self.assertIsNone(lifecycle.backend_kind(process(11, 1, project, '/jdk/bin/java', '-jar', str(artifact))))
                self.assertIsNone(lifecycle.backend_kind(process(12, 1, project, '/jdk/bin/java', '-Drisk.lifecycle=true', '-jar', str(project / artifact.name))))

    def test_failed_switch_restores_previous_backend_without_restarting_other_services(self):
        from types import SimpleNamespace
        own = process(10, 1, lifecycle.ROOT, 'python', '-m', 'uvicorn', 'app.main:app')
        calls = []
        def launch(role, created, backend='python', java_release=None):
            calls.append((role, backend))
            if backend == 'java':
                raise lifecycle.LifecycleError('fixture startup failure')
        with patch.object(lifecycle, 'processes', return_value={10: own}), \
             patch.object(lifecycle, 'check_backend_tools'), patch.object(lifecycle, 'check_database'), patch.object(lifecycle.JAVA_ARTIFACTS, 'stage', return_value=Path('/fixture/new.jar')), \
             patch.object(lifecycle, 'terminate') as terminate, patch.object(lifecycle, 'remember_backend'), patch.object(lifecycle, 'start_component', side_effect=launch):
            with self.assertRaisesRegex(lifecycle.LifecycleError, '已恢复'):
                lifecycle.switch_backend(SimpleNamespace(to='java'))
            terminate.assert_called_once_with([own])
        self.assertEqual(calls, [('backend', 'java'), ('backend', 'python')])

    def test_failed_java_restart_restores_the_exact_previous_release(self):
        previous, candidate = Path('/fixture/old.jar'), Path('/fixture/new.jar')
        own = process(10, 1, lifecycle.ROOT, '/jdk/bin/java', '-Drisk.lifecycle=true', '-jar', str(previous))
        calls = []
        def launch(role, created, backend='python', java_release=None):
            calls.append(java_release)
            if java_release == candidate:
                raise lifecycle.LifecycleError('fixture startup failure')
        with patch.object(lifecycle, 'processes', return_value={10: own}), \
             patch.object(lifecycle.JAVA_ARTIFACTS, 'is_release', return_value=True), \
             patch.object(lifecycle, 'java_release_for', return_value=previous), \
             patch.object(lifecycle.JAVA_ARTIFACTS, 'stage', return_value=candidate), \
             patch.object(lifecycle.JAVA_ARTIFACTS, 'remember') as remember, \
             patch.object(lifecycle, 'check_backend_tools'), patch.object(lifecycle, 'check_database'), \
             patch.object(lifecycle, 'terminate') as terminate, patch.object(lifecycle, 'remember_backend'), \
             patch.object(lifecycle, 'start_component', side_effect=launch):
            with self.assertRaisesRegex(lifecycle.LifecycleError, '已恢复'):
                lifecycle.restart_backend(None)
            terminate.assert_called_once_with([own])
            remember.assert_called_once_with(previous)
        self.assertEqual(calls, [candidate, previous])

    def test_release_preflight_failure_does_not_stop_the_running_backend(self):
        own = process(10, 1, lifecycle.ROOT, 'python', '-m', 'uvicorn', 'app.main:app')
        with patch.object(lifecycle, 'processes', return_value={10: own}), \
             patch.object(lifecycle.JAVA_ARTIFACTS, 'stage', return_value=Path('/fixture/new.jar')), \
             patch.object(lifecycle, 'check_backend_tools'), \
             patch.object(lifecycle, 'check_database', side_effect=lifecycle.LifecycleError('preflight failed')), \
             patch.object(lifecycle, 'terminate') as terminate:
            with self.assertRaisesRegex(lifecycle.LifecycleError, 'preflight failed'):
                lifecycle.replace_backend('java')
            terminate.assert_not_called()

    def test_java_release_environment_is_explicit_and_does_not_leak_to_python(self):
        with patch.dict(os.environ, {'RISK_JAVA_RELEASE': '/untrusted.jar'}):
            self.assertNotIn('RISK_JAVA_RELEASE', lifecycle.backend_environment('python'))
            self.assertEqual(lifecycle.backend_environment('java', Path('/fixture/pinned.jar'))['RISK_JAVA_RELEASE'], '/fixture/pinned.jar')

    def test_successful_backend_choice_is_private_and_survives_restart(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory, patch.object(lifecycle, 'RUNTIME', Path(directory)), patch.dict(os.environ, {}, clear=True):
            self.assertEqual(lifecycle.preferred_backend(), 'java')
            lifecycle.remember_backend('python')
            self.assertEqual(lifecycle.preferred_backend(), 'python')
            self.assertEqual((Path(directory) / 'backend-choice').stat().st_mode & 0o777, 0o600)
            with patch.dict(os.environ, {'RISK_BACKEND': 'java'}):
                self.assertEqual(lifecycle.preferred_backend(), 'java')

    def test_backend_reload_worker_and_tracker_are_included_in_shutdown_tree(self):
        parent = process(10, 1, lifecycle.ROOT, 'python', '-m', 'uvicorn', 'app.main:app')
        worker = process(11, 10, lifecycle.ROOT, 'python', '-c', 'multiprocessing.spawn')
        tracker = process(12, 10, lifecycle.ROOT, 'python', '-c', 'multiprocessing.resource_tracker')
        foreign = process(20, 1, lifecycle.ROOT, 'python', 'unrelated.py')
        snapshot = {p.pid: p for p in (parent, worker, tracker, foreign)}
        self.assertEqual(lifecycle.roots('backend', snapshot), [parent])
        self.assertEqual({p.pid for p in lifecycle.descendants([parent], snapshot)}, {10, 11, 12})

    def test_reused_pid_is_never_signalled(self):
        original = process(10, 1, lifecycle.ROOT, 'old', started='100')
        reused = process(10, 1, Path('/tmp/another-project'), 'new', started='200')
        with patch.object(lifecycle, 'read_process', return_value=reused), patch.object(lifecycle.os, 'kill') as kill:
            lifecycle.send_signal(original, signal.SIGTERM)
            kill.assert_not_called()

    def test_foreign_port_collision_is_reported_without_starting_or_stopping_any_process(self):
        with patch.object(lifecycle, 'processes', return_value={}), patch.object(lifecycle, 'port_free', return_value=False), \
                patch.object(lifecycle.subprocess, 'Popen') as spawn, patch.object(lifecycle, 'terminate') as terminate:
            with self.assertRaises(lifecycle.LifecycleError):
                lifecycle.start_component('backend', [])
            spawn.assert_not_called()
            terminate.assert_not_called()

    def test_existing_owned_service_is_reused_without_duplicate_processes(self):
        own = process(10, 1, lifecycle.ROOT, 'python', '-m', 'uvicorn', 'app.main:app')
        with patch.object(lifecycle, 'processes', return_value={10: own}), patch.object(lifecycle, 'wait_ready') as wait, \
                patch.object(lifecycle.subprocess, 'Popen') as spawn:
            lifecycle.start_component('backend', [])
            wait.assert_called_once_with('backend')
            spawn.assert_not_called()

    def test_browser_command_passes_url_as_argument_without_shell_expansion(self):
        with patch.dict(os.environ, {'BROWSER': 'browser-helper --target %s'}, clear=True):
            self.assertEqual(lifecycle.browser_command('http://127.0.0.1:8081/'),
                             ['browser-helper', '--target', 'http://127.0.0.1:8081/'])
        with patch.dict(os.environ, {}, clear=True), patch.object(lifecycle.shutil, 'which', return_value=None):
            self.assertIsNone(lifecycle.browser_command('http://127.0.0.1:8080/'))
