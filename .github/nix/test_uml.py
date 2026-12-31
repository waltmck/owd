"""Check UML partitioning, CPU placement and failure propagation."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).parent
plan = runpy.run_path(str(HERE / 'run-tests.py'))['integration_plan']
combine = runpy.run_path(str(HERE / 'uml.py'))['combine_reports']


class UML(unittest.TestCase):
    def test_partition(self):
        root = HERE.parents[1] / 'autotests'
        suites, jobs, expected = plan(root)
        self.assertEqual((suites, jobs), ('test*', '-j8'))
        self.assertTrue(expected)
        for count in range(1, 5):
            modules = []
            workers = 0
            for index in range(count):
                suites, jobs, assigned = plan(root, f'{index}/{count}')
                self.assertTrue(assigned)
                self.assertCountEqual(assigned, [
                    m for m in expected if m.split('/')[0] in suites.split(',')])
                modules.extend(assigned)
                workers += int(jobs[2:])
            self.assertCountEqual(modules, expected)
            self.assertEqual(workers, 8)

    def test_module_setup_cost(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, counts in [('testA', [5]), ('testB', [1, 1, 1, 1]),
                                 ('testC', [1])]:
                (root / name).mkdir()
                for i, count in enumerate(counts):
                    (root / name / f'test{i}.py').write_text(''.join(
                        f'def test_{j}(): pass\n' for j in range(count)))
            # Four workers running one test each cost more than one
            # worker running five. Give the last suite to the latter.
            self.assertEqual(plan(root, '0/2')[0], 'testB')
            self.assertEqual(plan(root, '1/2')[0], 'testA,testC')

    def test_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'logs/results.json'
            path.parent.mkdir()
            path.write_text(json.dumps(dict(version=1, modules=[dict(name='a')],
                                            not_applicable=['b'])))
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
args = dict(a.split('=', 1) for a in sys.argv[2:])
dest = Path(args['CI_OUTPUT'])
cpus = os.sched_getaffinity(0)
assert len(cpus) == 1
name = str(cpus.pop())
(dest / 'logs').mkdir()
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
                     '-c', script, status], env=dict(os.environ, UML_GUESTS='4'),
                    capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, int(status != '0'), result.stderr)
                logs = Path(tmp) / 'test-logs'
                report = json.loads((logs / 'logs/results.json').read_text())
                self.assertEqual([int(m['name']) for m in report['modules']], cpus)
                self.assertTrue((logs / 'wall-seconds').is_file())
