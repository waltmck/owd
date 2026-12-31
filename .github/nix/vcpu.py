"""Measure host run-queue time for this test driver's QEMU threads."""
from contextlib import contextmanager, ExitStack
from pathlib import Path
import json
import os
import re
import threading
import time


def threads(pid):
    # Include the driver's virtiofsd children, even with a QEMU wrapper.
    for task in Path(f'/proc/{pid}/task').iterdir():
        try:
            yield int(task.name), (task / 'comm').read_text().strip()
            for child in (task / 'children').read_text().split():
                yield from threads(child)
        except FileNotFoundError:
            pass


def placement(mode, count):
    cpus = sorted(os.sched_getaffinity(0))
    if len(cpus) < 4:
        raise RuntimeError(f'Need four runner CPUs, got {cpus}')
    tasks = list(threads(os.getpid()))
    vcpus = {}
    for tid, name in tasks:
        match = re.fullmatch(r'CPU (\d+)/KVM', name)
        if match:
            vcpus[int(match[1])] = tid
    if sorted(vcpus) != list(range(count)):
        raise RuntimeError(f'Expected {count} vCPUs, got {tasks}')

    separate_io = mode in ('pin3-io', 'double3-io')
    for index, tid in vcpus.items():
        if mode in ('pin4', 'double4'):
            os.sched_setaffinity(tid, {cpus[index]})
        elif separate_io:
            os.sched_setaffinity(tid, {cpus[index + 1]})
    if separate_io:
        for tid, name in tasks:
            if tid not in vcpus.values():
                os.sched_setaffinity(tid, {cpus[0]})

    masks = [(tid, name, sorted(os.sched_getaffinity(tid)),
              os.getpriority(os.PRIO_PROCESS, tid)) for tid, name in tasks]
    print('Runner TID, name, allowed CPUs, nice:', masks, flush=True)
    return vcpus, masks


def snapshot(machine):
    # Bound guest realtime between two host monotonic timestamps.
    clocks = []
    for _ in range(5):
        start = time.monotonic_ns()
        guest = int(machine.succeed('date +%s%N').strip())
        clocks.append([start, guest, time.monotonic_ns()])
    return dict(clocks=clocks, stat=Path('/proc/stat').read_text(),
                pressure=Path('/proc/pressure/cpu').read_text())


def sample(vcpus, out, stop):
    with ExitStack() as stack:
        stats = {i: stack.enter_context(open(f'/proc/{tid}/schedstat'))
                 for i, tid in sorted(vcpus.items())}
        log = stack.enter_context(out.open('w'))
        print('host_mono_ns vcpu runtime_ns wait_ns slices', file=log)
        while not stop.is_set():
            for index, source in stats.items():
                source.seek(0)
                print(time.monotonic_ns(), index, source.read().strip(), file=log)
            stop.wait(0.005)


@contextmanager
def monitor(machine, mode, count):
    from concurrent.futures import ThreadPoolExecutor

    vcpus, masks = placement(mode, count)
    out = machine.out_dir
    meta = dict(mode=mode, threads=masks, before=snapshot(machine))
    info = out / 'host.json'
    info.write_text(json.dumps(meta, indent=2))
    stop = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(sample, vcpus, out / 'vcpu.schedstat', stop)
        try:
            yield
        finally:
            stop.set()
            job.result()
            meta['after'] = snapshot(machine)
            info.write_text(json.dumps(meta, indent=2))
