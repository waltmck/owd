"""Check command execution under the Nix driver's terminal setup."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import fcntl
from io import BytesIO, StringIO
import os
from pathlib import Path
import pty
import runpy
import select
import shlex
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from unittest.mock import Mock, patch


RUNNER = Path(__file__).with_name('run-tests.py').resolve()
run = runpy.run_path(str(RUNNER))['run']


class Execution(unittest.TestCase):
    def load_utils(self):
        # Guest libraries are not installed on the lint runner.
        tools = RUNNER.parents[2] / 'tools'
        with patch.dict(sys.modules, {'dbus': Mock(), 'gi': Mock(),
                                     'gi.repository': Mock(GLib=Mock(
                                         IO_IN=1, IO_HUP=8, IO_ERR=4))}), \
                patch.object(sys, 'argv', ['run-tests']), \
                patch.object(sys, 'path', [str(tools)] + sys.path):
            return runpy.run_path(str(tools / 'utils.py'))

    def test_process_log_chunks(self):
        process = self.load_utils()['Process']
        instance = process.__new__(process)
        instance._output = StringIO()
        instance.write_fds = [StringIO(), StringIO()]
        instance.verbose = False
        instance.process_io(BytesIO(b'fir'), 0)
        self.assertEqual(instance.out, 'fir')
        instance.process_io(BytesIO(b'st\nsecond\n\nlast'), 0)
        self.assertEqual(instance.out, 'first\nsecond\n\nlast')
        first, other = (f.getvalue() for f in instance.write_fds)
        self.assertEqual(first, other)
        self.assertRegex(first, r'^first\n([\d:. -]+: )second\n\1\n\1last$')

    def test_monitor_pipe(self):
        process = self.load_utils()['Process']
        service_exit = Mock()
        process.service_exit = service_exit
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            process.testargs.log = tmp
            with ExitStack() as stack:
                process.cleanup_stack = stack
                script = ('import sys; print("x" * 1000000); '
                          'print("diagnostic", file=sys.stderr)')
                monitor = process([sys.executable, '-c', script], service=True,
                                  logfile='iwmon', compress_log=True)
                subprocess.Popen.wait(monitor, timeout=5)
                process.write_separators('\n====== test ======\n')
                self.assertFalse(monitor.process_io(monitor.pipe, 8))
                self.assertEqual(monitor.out, 'diagnostic\n')
                service_exit.assert_called_once_with('iwmon', 0)
            process.write_separators('after shutdown')
            data = subprocess.check_output(['zstd', '-qdc', Path(tmp) / 'iwmon.zst'])
            self.assertIn(b'x' * 1000000, data)
            self.assertIn(b'====== test ======', data)
            self.assertIn(b'diagnostic', data)
            self.assertNotIn(b'after shutdown', data)

    def test_compressor_failure(self):
        compressed_log = self.load_utils()['compressed_log']
        with tempfile.TemporaryDirectory() as tmp:
            compressor = Path(tmp) / 'zstd'
            compressor.write_text(f'#!{sys.executable}\nimport sys\n'
                                  'sys.stdin.read()\nsys.exit(42)\n')
            compressor.chmod(0o755)
            with patch.dict(os.environ, PATH=tmp), \
                    self.assertRaises(subprocess.CalledProcessError) as caught:
                with compressed_log('iwmon.zst', os.getuid(), os.getgid()) as stream:
                    stream.write('monitor output')
            self.assertEqual(caught.exception.returncode, 42)

    def test_terminal_wrapper_in_background_process_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'console.log'
            command = [sys.executable, '-c',
                       'import fcntl, termios\n'
                       'fcntl.ioctl(0, termios.TIOCSCTTY, 1)\n'
                       'print("terminal-ready")']
            code = ('import runpy, sys\nfrom pathlib import Path\n'
                    f'run = runpy.run_path({str(RUNNER)!r})["run"]\n'
                    f'sys.exit(run({command!r}, Path({str(log)!r}), '
                    'terminal=True))\n')
            # Like machine.execute(), keep the shell in the terminal's
            # foreground group while timeout creates another process group.
            shell = 'set -o pipefail; timeout 3 ' + shlex.join(
                [sys.executable, '-c', code]) + ' | cat'
            master, slave = pty.openpty()

            def acquire_terminal():
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)

            try:
                result = subprocess.run(
                    ['bash', '-c', shell], stdin=slave,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    start_new_session=True, preexec_fn=acquire_terminal,
                    timeout=10, text=True)
            finally:
                os.close(master)
                os.close(slave)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual(result.stdout, 'terminal-ready\n')
            self.assertEqual(result.stdout, log.read_text())

    def test_timeout_kills_grandchild(self):
        code = """
import os, signal, time
if os.fork():
    os.wait()
else:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    print(os.getpid(), flush=True)
    time.sleep(5)
    print('survived', flush=True)
"""
        for terminal in (False, True):
            with self.subTest(terminal=terminal), \
                    tempfile.TemporaryDirectory() as tmp:
                log = Path(tmp) / 'console.log'
                with tempfile.TemporaryFile(mode='w+') as console, \
                        redirect_stdout(console), redirect_stderr(console):
                    status = run([sys.executable, '-c', code], log,
                                 deadline=time.monotonic() + 0.5,
                                 terminal=terminal)
                self.assertEqual(status, 124)
                pid, message = log.read_text().strip().split(maxsplit=1)
                self.assertEqual(message, 'CI timeout')
                try:
                    fd = os.pidfd_open(int(pid))
                except ProcessLookupError:
                    continue
                try:
                    # An exited but unreaped process also signals its pidfd.
                    self.assertTrue(select.select([fd], [], [], 1)[0])
                finally:
                    os.close(fd)


if __name__ == '__main__':
    unittest.main()
