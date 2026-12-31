"""Regression checks for the scheduling experiment and packet matching."""
import gzip
from pathlib import Path
import runpy
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
matrix = runpy.run_path(str(SCRIPTS / 'ci-matrix.py'))['latency_matrix']
latency = runpy.run_path(str(SCRIPTS / 'latency.py'))
directed = latency['directed']


def packet(head, when, *body):
    prefix = '2026-12-31 09:51:43.750000: '
    return [prefix + line + '\n' for line in (f'{head} (0x00) {when}', *body)]


def trigger(when):
    return packet('< Request: Trigger Scan', when, '    owe-hidden-same')


def results(when):
    return packet('> Event: New Scan Results', when)


def frame(dev, when, reply=False):
    head = '< Request: Frame' if reply else '> Event: Frame'
    subtype = 'Response' if reply else 'Request'
    return packet(head, when, f'    Wireless Device: {dev}',
                  '    Subtype: Probe ' + subtype, '    SSID: owe-hidden-same')


class Latency(unittest.TestCase):
    def test_compressed_log(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / 'iwmon'
            lines = trigger('1.0') + results('1.102')
            with gzip.open(str(log) + '.gz', 'wt') as out:
                out.writelines(lines)
            with latency['open_log'](log) as src:
                self.assertEqual(directed(src), directed(lines))

    def test_profiles(self):
        rows = matrix()['include']
        self.assertEqual(len({r['id'] for r in rows}), 20)
        for medium in ('softmac', 'fullmac'):
            self.assertCountEqual([r['mode'] for r in rows if r['medium'] == medium],
                                  ['free2', 'free4', 'pin4', 'pin3-io', 'workers4'] * 2)

    def test_late_replies(self):
        # Preserve the tail from job 163905410272. Multicast delivers
        # duplicate results, and the APs answer after scan completion.
        lines = (trigger('122.601938') + frame(1, '122.602427') +
                 frame(2, '122.602588') + results('122.632268') +
                 results('122.632270') + frame(1, '122.650565', True) +
                 frame(2, '122.650791', True))
        scan, = directed(lines)
        self.assertEqual(scan['done'], 122632268000)
        self.assertEqual([tx - rx for _, rx, tx in scan['replies']],
                         [48138000, 48203000])
        self.assertTrue(all(tx > scan['done'] for _, _, tx in scan['replies']))

    def test_reply_after_next_trigger(self):
        first, second = directed(trigger('1.0') + frame(1, '1.001') +
                                 results('1.030') + trigger('1.035') +
                                 frame(1, '1.036') + frame(1, '1.041', True) +
                                 frame(1, '1.042', True) + results('1.065'))
        self.assertEqual(first['replies'][0][2], 1041000000)
        self.assertEqual(second['replies'][0][2], 1042000000)

    def test_missing_reply(self):
        first, second = directed(trigger('1.0') + frame(1, '1.001') +
                                 results('1.030') + trigger('1.035') +
                                 frame(1, '1.036') + frame(1, '1.041', True))
        self.assertFalse(first['replies'])
        self.assertEqual(second['replies'][0][1], 1036000000)
        self.assertIsNone(second['done'])

    def test_fullmac(self):
        scan, = directed(trigger('1.0') + results('1.105') + results('1.106'))
        self.assertEqual(scan['done'] - scan['trigger'], 105000000)
        self.assertFalse(scan['replies'])
