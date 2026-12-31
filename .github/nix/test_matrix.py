"""Check coverage of the pinned kernels across VM and radio types."""
import json
from pathlib import Path
import runpy
import unittest


ROOT = Path(__file__).resolve().parents[1]
matrix = runpy.run_path(str(ROOT / 'scripts/ci-matrix.py'))['matrix']


class Matrix(unittest.TestCase):
    def test_integration_kernels(self):
        pins = json.loads((ROOT / 'nix/kernels.json').read_text())
        rows = matrix()['include']
        baseline = [row for row in rows if row['suite'] == 'integration'
                    and row['arch'] == 'x86_64' and row['cc'] == 'gcc'
                    and row['libc'] == 'glibc' and not row['sanitizers']]
        for runner in ('qemu', 'uml'):
            with self.subTest(runner=runner):
                self.assertCountEqual(
                    [(row['series'], row['medium']) for row in baseline
                     if row['runner'] == runner],
                    [(series, medium) for series in pins
                     for medium in ('softmac', 'fullmac')])
        for row in rows:
            if row not in baseline:
                self.assertEqual(row['runner'], 'qemu')
