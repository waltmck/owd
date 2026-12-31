#!/usr/bin/env python3
"""Run the integration harness in an already booted NixOS test VM."""
from contextlib import contextmanager
from pathlib import Path
import json
import multiprocessing
import os
import runpy
import shutil
import sys
import time


def snapshot():
    return dict(mono=time.monotonic_ns(), wall=time.time_ns(),
                stat=Path('/proc/stat').read_text(),
                pressure=Path('/proc/pressure/cpu').read_text())


@contextmanager
def trace(logs):
    root = Path('/sys/kernel/tracing')
    event = root / 'events/sched/sched_stat_wait'
    Path('/proc/sys/kernel/sched_schedstats').write_text('1\n')
    (root / 'tracing_on').write_text('0\n')
    (root / 'trace_clock').write_text('mono\n')
    (root / 'buffer_size_kb').write_text('65536\n')
    # Preserve full distributions on the scan path. Short Python and
    # iwmon waits used over half the buffer on two-vCPU SoftMAC guests.
    names = ['hostapd', 'iwd', 'hwsim', 'iw']
    filters = [f'comm == "{name}"' for name in names]
    # Include long waits by other tasks, including kernel workers.
    (event / 'filter').write_text(' || '.join(filters + ['delay >= 1000000']))
    (event / 'enable').write_text('1\n')
    (root / 'trace').write_text('')
    data = dict(before=snapshot(), cpus=sorted(os.sched_getaffinity(0)),
                hostapd_nice=int(os.environ['CI_HOSTAPD_NICE']),
                buffer_kb=int((root / 'buffer_size_kb').read_text()),
                filter=(event / 'filter').read_text().strip())
    (root / 'tracing_on').write_text('1\n')
    try:
        yield
    finally:
        (root / 'tracing_on').write_text('0\n')
        data['after'] = snapshot()
        data['buffers'] = {f.parent.name: f.read_text()
                           for f in root.glob('per_cpu/cpu*/stats')}
        (logs / 'guest.json').write_text(json.dumps(data, indent=2))
        with (root / 'trace').open('rb') as src, \
                (logs / 'wait.trace').open('wb') as dst:
            shutil.copyfileobj(src, dst)


def main():
    tools = Path.cwd() / 'tools'
    sys.path.insert(0, str(tools))
    import runner

    mode = os.environ.get('CI_SCHEDULING')
    if mode:
        counter = multiprocessing.Value('i', 0)

    class GuestRunner(runner.RunnerAbstract):
        def prepare_test(self, test):
            if mode:
                cpus = sorted(os.sched_getaffinity(0))
                if mode in ('workers4', 'double3-io', 'double4'):
                    with counter.get_lock():
                        cpu = cpus[counter.value % len(cpus)]
                        counter.value += 1
                    os.sched_setaffinity(0, {cpu})
                with (logs / 'workers.jsonl').open('a') as log:
                    print(json.dumps(dict(pid=os.getpid(), test=test,
                                          start=time.monotonic_ns(),
                                          cpus=sorted(os.sched_getaffinity(0)))),
                          file=log)
            return super().prepare_test(test)

        def stop(self):
            # The NixOS driver owns the VM's lifetime.
            pass

    args = runner.RunnerCoreArgParse().parse_args()
    # Reuse the harness setup, execution, cleanup and result reporting. NixOS
    # already mounted the guest filesystems. The CI wrapper supplies a PTY.
    runner.Runner = lambda: GuestRunner(args)
    if mode:
        logs = Path(args.log).parent
        os.environ['CI_HOSTAPD_LOG'] = str(logs / 'hostapd-priority.log')
        with trace(logs):
            runpy.run_path(str(tools / 'run-tests'), run_name='__main__')
    else:
        runpy.run_path(str(tools / 'run-tests'), run_name='__main__')


if __name__ == '__main__':
    main()
