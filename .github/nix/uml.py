"""Run one time-travelling UML guest per available host CPU."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


def run_guest(command, directory, cpu, index, count, queue):
    directory.mkdir()
    # Keep the frequent ptrace handoffs on the guest's own host CPU.
    args = ['taskset', '-c', str(cpu), *command,
            'mem=4096M' if count == 1 else 'mem=2048M',
            f'CI_OUTPUT={directory}', f'CI_UML_SHARD={index}/{count}',
            f'CI_QUEUE={queue}']
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as home, \
            (directory / 'driver.log').open('wb') as log:
        result = subprocess.run(args, env=dict(os.environ, HOME=home, TMPDIR=home),
                                stdout=log, stderr=subprocess.STDOUT)
    seconds = round(time.monotonic() - start)
    status = directory / 'status'
    passed = (result.returncode == 0 and status.is_file()
              and status.read_text().strip() == '0')
    print(f'UML guest {index} on CPU {cpu} took {seconds}s, '
          f'{"passed" if passed else "failed"}', flush=True)
    return passed


def combine_reports(directories, output):
    combined = dict(version=1, modules=[], not_applicable=[])
    expected = json.loads((directories[0] / 'logs/expected.json').read_text())
    for directory in directories:
        report = json.loads((directory / 'logs/results.json').read_text())
        if report['version'] != 1:
            raise ValueError('Unsupported integration report')
        combined['modules'].extend(report['modules'])
        combined['not_applicable'].extend(report.get('not_applicable', []))
    names = [m['name'] for m in combined['modules']] + combined['not_applicable']
    if len(names) != len(set(names)):
        raise ValueError('Duplicate integration modules across UML guests')
    if not expected or sorted(names) != sorted(expected):
        raise ValueError('Missing or unexpected integration modules across UML guests')
    output.parent.mkdir()
    output.write_text(json.dumps(combined) + '\n')
    print(f'UML covered {len(names)} modules across {len(directories)} guests')


def main(output, command):
    limit = int(os.environ.get('UML_GUESTS', '4'))
    if not 1 <= limit <= 4:
        raise ValueError('UML_GUESTS must be between 1 and 4')
    cpus = sorted(os.sched_getaffinity(0))[:limit]
    logs = Path(output).resolve() / 'test-logs'
    logs.mkdir(parents=True)
    guests = [logs / f'guest-{i}' for i in range(len(cpus))]
    print(f'Running UML on CPUs {cpus}', flush=True)
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as queue, \
            ThreadPoolExecutor(max_workers=len(cpus)) as pool:
        jobs = [pool.submit(run_guest, command, path, cpu, i, len(cpus), queue)
                for i, (path, cpu) in enumerate(zip(guests, cpus))]
    seconds = round(time.monotonic() - start)
    (logs / 'wall-seconds').write_text(f'{seconds}\n')
    print(f'UML elapsed time {seconds} s', flush=True)
    # Replay complete serial streams so kernel traces remain readable.
    for path in guests:
        print(f'--- {path.name} ---', flush=True)
        with (path / 'driver.log').open('rb') as log:
            shutil.copyfileobj(log, sys.stdout.buffer)
    combine_reports(guests, logs / 'logs/results.json')
    return not all(job.result() for job in jobs)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1], sys.argv[2:]))
