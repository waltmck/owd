"""Check UML scheduling, CPU placement and failure propagation."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from threading import Barrier
import unittest


HERE = Path(__file__).parent
runner = runpy.run_path(str(HERE / 'run-tests.py'))
claim = runpy.run_path(str(HERE / 'integration.py'))['claim']
combine = runpy.run_path(str(HERE / 'uml.py'))['combine_reports']


class UML(unittest.TestCase):
    def test_worker_count(self):
        workers = runner['integration_workers']
        self.assertEqual(workers(None), 8)
        for count in range(1, 5):
            slots = [workers(f'{index}/{count}') for index in range(count)]
            self.assertEqual(sum(slots), 8)
            self.assertLessEqual(max(slots) - min(slots), 1)

    def test_competing_guests(self):
        modules = sorted(runner['integration_modules'](HERE.parents[1] / 'autotests'))
        self.assertTrue(modules)
        start = Barrier(4)

        def guest():
            start.wait(timeout=5)
            return [name for name in modules if claim(queue, name)]

        with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(4) as pool:
            queue = Path(tmp)
            guests = [pool.submit(guest) for _ in range(4)]
            self.assertCountEqual([m for g in guests for m in g.result()], modules)
            self.assertFalse(claim(queue, modules[0]))
            with self.assertRaises(FileNotFoundError):
                claim(queue / 'missing', modules[0])

    def test_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'logs/results.json'
            path.parent.mkdir()
            expected = path.with_name('expected.json')
            expected.write_text(json.dumps(['a', 'b', 'c']))
            path.write_text(json.dumps(dict(version=1, modules=[dict(name='a')],
                                            not_applicable=['b'])))
            with self.assertRaisesRegex(ValueError, 'Missing'):
                combine([root], root / 'merged/results.json')
            with self.assertRaisesRegex(ValueError, 'Duplicate'):
                combine([root, root], root / 'merged/results.json')
            with self.assertRaises(FileNotFoundError):
                combine([root, root / 'missing'], root / 'merged/results.json')

    def test_driver(self):
        # A stand-in kernel checks its actual CPU mask and returns a
        # complete report even when one guest signals a test failure.
        script = """
import json, os, sys
from pathlib import Path
args = dict(a.split('=', 1) for a in sys.argv[3:])
dest = Path(args['CI_OUTPUT'])
cpus = os.sched_getaffinity(0)
assert len(cpus) == 1
name = str(cpus.pop())
(dest / 'logs').mkdir()
assert Path(args['CI_QUEUE']).is_dir()
(dest / 'logs/expected.json').write_text(sys.argv[2])
report = dict(version=1, modules=[dict(name=name)])
(dest / 'logs/results.json').write_text(json.dumps(report))
if not args['CI_UML_SHARD'].startswith('0/') or sys.argv[1] != 'missing':
    status = sys.argv[1] if args['CI_UML_SHARD'].startswith('0/') else '0'
    (dest / 'status').write_text(status)
"""
        cpus = sorted(os.sched_getaffinity(0))[:4]
        for status in ('0', '1', 'missing'):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                result = subprocess.run(
                    [sys.executable, HERE / 'uml.py', tmp, sys.executable,
                     '-c', script, status, json.dumps(list(map(str, cpus)))],
                    env=dict(os.environ, UML_GUESTS='4'),
                    capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, int(status != '0'), result.stderr)
                logs = Path(tmp) / 'test-logs'
                report = json.loads((logs / 'logs/results.json').read_text())
                self.assertEqual([int(m['name']) for m in report['modules']], cpus)
                self.assertTrue((logs / 'wall-seconds').is_file())
