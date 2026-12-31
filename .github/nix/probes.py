"""Repeat the hidden OWE scan in eight isolated radio namespaces."""
from pathlib import Path
import json
import os
import re
import time

import connection_test
from config import ctx
from utils import Process


class Test(connection_test.Test):
    def test_probes(self):
        self.configure('same', second_pair=True)
        self.configure_second_pair(self.owe_ssid)
        device = self.wd.list_devices(1)[0]
        device.autoconnect = False
        self.wd.wait_for_object_condition(device, 'not obj.scanning')

        out = Path(Process.testargs.log)
        peers = {p.pid: [(Path(f'/proc/{p.pid}') / 'comm').read_text().strip(),
                         sorted(os.sched_getaffinity(p.pid)),
                         os.getpriority(os.PRIO_PROCESS, p.pid)]
                 for p in Process.processes if p.poll() is None}
        (out / 'peers.json').write_text(json.dumps(peers))
        ap = [(cpus, nice) for comm, cpus, nice in peers.values()
              if comm == 'hostapd']
        self.assertEqual(ap, [(sorted(os.sched_getaffinity(0)),
                               int(os.environ['CI_HOSTAPD_NICE']))])
        failures = []
        with (out / 'scans.jsonl').open('w', buffering=1) as log:
            for index in range(512):
                start = time.monotonic_ns()
                wall = time.time_ns()
                scan = ctx.start_process(['iw', 'dev', device.name, 'scan',
                                          'freq', '2412', 'flush', 'ssid',
                                          self.owe_ssid])
                timeout = not ctx.non_block_wait(lambda: scan.hup, 5,
                                                 exception=False)
                if timeout:
                    scan.kill()
                else:
                    scan.wait()
                end = time.monotonic_ns()
                # Count distinct BSSIDs with the directed SSID, ignoring
                # duplicate information elements and blank beacons.
                blocks = re.split(r'(?m)^BSS ', scan.out)[1:]
                seen = {b[:17] for b in blocks
                        if '\tSSID: ' + self.owe_ssid in b.splitlines()}
                print(json.dumps(dict(index=index, start=start, wall=wall,
                                      end=end, seen=sorted(seen), timeout=timeout,
                                      status=scan.returncode)), file=log)
                if timeout or scan.returncode:
                    failures.append(index)
                    if len(failures) >= 10:
                        break
        self.assertFalse(failures, f'iw scans failed at {failures}')
