"""Regression checks for the scheduling experiment and packet matching."""
import gzip
from itertools import pairwise, permutations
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
        self.assertEqual(len(rows), 40)
        self.assertEqual(len({r['id'] for r in rows}), 40)
        for medium, repeats in [('softmac', 12), ('fullmac', 8)]:
            for group, modes in [
                    ('pinned', ['pin3-io', 'double3-io', 'pin4', 'double4']),
                    ('baseline', ['free2', 'free4', 'pin4', 'workers4'])]:
                block = [r for r in rows if r['id'].startswith(
                    f'latency-{medium}-{group}-')]
                self.assertCountEqual([r['nice'] for r in block],
                                      ['0', '-10'] * (repeats // 2))
                orders = [r['modes'].split() for r in block]
                for order in orders:
                    self.assertCountEqual(order, modes)
                for position in zip(*orders):
                    self.assertCountEqual(position, modes * (repeats // 4))
                self.assertCountEqual(
                    [pair for order in orders for pair in pairwise(order)],
                    list(permutations(modes, 2)) * (repeats // 4))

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

    def test_tx_status(self):
        def status(when, cookie, ack):
            return packet('> Event: Frame TX Status', when,
                          '    Wireless Device: 1', '    Subtype: Probe Response',
                          '    SSID: owe-hidden-same', f'    Cookie: {cookie}',
                          '    ACK: true' if ack else '')

        # Job 164283393217 submitted in time but got no ACK.
        first, second, third = directed(
            trigger('1.0') + frame(1, '1.028') + frame(1, '1.030', True) +
            results('1.031') + status('1.032', 57, False) +
            status('1.033', 57, False) + trigger('2.0') +
            frame(1, '2.001') + frame(1, '2.002', True) + results('2.030') +
            trigger('3.0') + frame(1, '3.001') + frame(1, '3.002', True) +
            status('3.003', 59, True) + results('3.030'))
        self.assertEqual(first['tx_status'], [('1', 1032000000, False)])
        self.assertFalse(second['tx_status'])
        self.assertEqual(third['tx_status'], [('1', 3003000000, True)])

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
