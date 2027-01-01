"""Summarize raw scheduling and directed scan timings, even on failures."""
from bisect import bisect_right
from collections import Counter, defaultdict
from pathlib import Path
import gzip
import json
import math
import os
import re
import sys


MS = 1_000_000
SECOND = 1000 * MS
WAIT = re.compile(r'\[(\d+)\]\s+\S+\s+(\d+\.\d+): sched_stat_wait: '
                  r'comm=(.*?) pid=(\d+) delay=(\d+)')
HEADERS = ('< Request: Trigger Scan (', '> Event: New Scan Results (',
           '> Event: Frame (', '< Request: Frame (', '> Event: Frame TX Status (')


def distribution(label, values):
    if not values:
        print(f'| {label} | 0 |')
        return
    values.sort()
    quantiles = [values[math.ceil(p * len(values)) - 1]
                 for p in (.5, .95, .99, .999, 1)]
    cells = [label, str(len(values)), *(f'{x / MS:.3f}' for x in quantiles)]
    cells += [str(sum(v >= t * MS for v in values)) for t in (10, 20, 30, 50)]
    print('| ' + ' | '.join(cells) + ' |')


def heading(title):
    print(f'\n### {title} (ms)\n')
    print('| Metric | n | p50 | p95 | p99 | p99.9 | max | ≥10 | ≥20 | ≥30 | ≥50 |')
    print('|---|' + '---:|' * 10)


def packets(lines):
    # The last field is iwmon's packet timestamp. The leading timestamp
    # is when the Python worker got around to draining the log pipe.
    header = None
    for line in lines:
        line = line[28:]
        if line.startswith(('< ', '> ')):
            if header:
                yield header, timestamp, ''.join(body)
            header = None
            if line.startswith(HEADERS):
                header = line
                timestamp = round(float(line.split()[-1]) * SECOND)
                body = []
        elif header:
            body.append(line)
    if header:
        yield header, timestamp, ''.join(body)


def directed(lines):
    starts, ends = [], []
    rx, tx = defaultdict(list), defaultdict(list)
    statuses = defaultdict(dict)
    active = False
    for head, stamp, body in packets(lines):
        if head.startswith(HEADERS[0]):
            active = 'owe-hidden-same' in body
            if active:
                starts.append(stamp)
                ends.append(None)
        elif head.startswith(HEADERS[1]):
            if active and ends[-1] is None:
                ends[-1] = stamp
        elif 'SSID: owe-hidden-same' in body:
            wdev = re.search(r'Wireless Device: (\d+)', body)
            if not wdev:
                continue
            if head.startswith(HEADERS[2]) and 'Subtype: Probe Request' in body:
                rx[wdev[1]].append(stamp)
            if head.startswith(HEADERS[3]) and 'Subtype: Probe Response' in body:
                tx[wdev[1]].append(stamp)
            if head.startswith(HEADERS[4]) and 'Subtype: Probe Response' in body:
                cookie = re.search(r'Cookie: (\d+)', body)
                if cookie:
                    # Multicast can deliver multiple copies of one status.
                    statuses[wdev[1]].setdefault(cookie[1], (stamp, 'ACK: true' in body))

    scans = [dict(trigger=t, done=d, replies=[], tx_status=[])
             for t, d in zip(starts, ends)]
    # All four radios hear the probe. Only the two hidden APs reply.
    # Match in order per AP, including replies after scan completion.
    # If a packet is missing, pair only unambiguous intervals between
    # requests. Never shift every subsequent pair by one.
    for dev, replies in tx.items():
        requests = rx[dev]
        # Only count a unique TX status between successive submissions
        # on this device. Missing status is distinct from a negative ACK.
        feedback = defaultdict(list)
        for stamp, ack in statuses[dev].values():
            index = bisect_right(replies, stamp) - 1
            if index >= 0:
                feedback[replies[index]].append((stamp, ack))
        if len(requests) == len(replies):
            pairs = zip(requests, replies)
        else:
            groups = defaultdict(list)
            for stamp in replies:
                groups[bisect_right(requests, stamp) - 1].append(stamp)
            pairs = ((requests[i], group[0]) for i, group in groups.items()
                     if i >= 0 and len(group) == 1)
        for request, reply in pairs:
            i = bisect_right(starts, request) - 1
            if i >= 0 and reply >= request:
                scans[i]['replies'].append((dev, request, reply))
                if len(feedback[reply]) == 1:
                    scans[i]['tx_status'].append((dev, *feedback[reply][0]))
    return scans


def open_log(path):
    if not path.is_file():
        return gzip.open(str(path) + '.gz', 'rt', errors='replace')
    return path.open(errors='replace')


def probes(root, medium):
    counts = Counter()
    metrics = defaultdict(list)
    worst = []
    late = []
    base = root / 'test-logs/logs'
    paths = sorted((base / 'probes/processes').glob('*/burst*_test'))
    real = base / 'processes/testOWE-transition/connection_test'
    paths.append(real)
    with (root / 'scans.jsonl').open('w') as dest:
        for folder in paths:
            worker = folder.name
            if not ((folder / 'iwmon').is_file() or (folder / 'iwmon.gz').is_file()):
                continue
            with open_log(folder / 'iwmon') as lines:
                scans = directed(lines)
            measured = folder / 'scans.jsonl'
            samples = []
            if measured.is_file():
                samples = [json.loads(line) for line in measured.read_text().splitlines()
                           if line.startswith('{')]
                counts['iw calls'] += len(samples)
                for row in samples:
                    metrics['iw start to exit'].append(row['end'] - row['start'])
                    if row['status'] or row.get('timeout'):
                        counts['iw errors or timeouts'] += 1
                        continue
                    counts['no hidden BSS'] += int(not row['seen'])
                    counts['only one hidden BSS'] += int(len(row['seen']) == 1)
            for i, scan in enumerate(scans):
                start, end = scan['trigger'], scan['done']
                scan.update(worker=worker, index=i)
                if len(samples) == len(scans):
                    row = samples[i]
                    # iwmon subtracts the first packet's whole realtime
                    # second. Recover it from the enclosing iw invocation.
                    delta = (start - row['wall']) % SECOND
                    if 0 <= delta <= row['end'] - row['start']:
                        trigger = row['start'] + delta
                        scan.update(guest_mono_ns=trigger, seen=row['seen'],
                                    status=row['status'], timeout=row['timeout'])
                        metrics['iw start to trigger'].append(delta)
                        if end is not None:
                            metrics['Results to iw exit'].append(
                                row['end'] - trigger - (end - start))
                    else:
                        counts['clock mismatches'] += 1
                print(json.dumps(scan), file=dest)
                if medium == 'softmac':
                    prefix = 'suite ' if folder == real else ''
                    statuses = scan['tx_status']
                    counts[prefix + 'unmatched TX statuses'] += (
                        len(scan['replies']) - len(statuses))
                    counts[prefix + 'both replies unacked'] += int(
                        len(statuses) == 2 and not any(s[2] for s in statuses))
                    for dev, stamp, ack in statuses:
                        counts[prefix + 'unacked replies'] += int(not ack)
                        if folder != real:
                            metrics['Trigger to TX status'].append(stamp - start)
                if folder == real:
                    for dev, rx, tx in scan['replies']:
                        metrics['Suite OWE AP response'].append(tx - rx)
                        if end and tx >= end:
                            counts['late suite replies'] += 1
                    continue
                counts['triggers'] += 1
                if end is None:
                    counts['missing results event'] += 1
                    continue
                metrics['Trigger to first results event'].append(end - start)
                if medium == 'fullmac':
                    # SCAN_TIMEOUT_MS in the pinned vwifi revision.
                    metrics['Excess over 100 ms'].append(max(0, end - start - 100 * MS))
                    continue
                if len(scan['replies']) != 2:
                    counts['incomplete AP pairs'] += 1
                elif all(tx >= end for _, _, tx in scan['replies']):
                    counts['both replies late'] += 1
                for dev, rx, tx in scan['replies']:
                    metrics['Trigger to AP RX'].append(rx - start)
                    metrics['AP RX to response'].append(tx - rx)
                    metrics['Trigger to AP response'].append(tx - start)
                    counts['replies after results'] += int(tx >= end)
                    worst.append((tx - rx, worker, i, dev, end - tx))
                    if tx >= end:
                        late.append((tx - end, worker, i, rx - start, tx - rx,
                                     end - start, scan.get('guest_mono_ns')))
    heading('Directed hidden OWE scans')
    for name, values in metrics.items():
        distribution(name, values)
    print('\n' + ' · '.join(f'{k} = {v}' for k, v in counts.items()))
    if medium == 'fullmac':
        print('\nFullMAC generates probe responses in vwifi.')
    if late:
        print('\nLatest replies relative to scan completion, in ms\n')
        for over, worker, i, rx, tx, dwell, at in sorted(late, reverse=True)[:10]:
            print(f'    {worker} #{i} trigger_ns={at}  delivery={rx/MS:.3f} '
                  f'response={tx/MS:.3f} dwell={dwell/MS:.3f} late={over/MS:.3f}')
    if worst:
        print('\nSlowest AP responses by worker, scan index and wireless device\n')
        for wait, worker, i, dev, margin in sorted(worst, reverse=True)[:5]:
            print(f'    {worker} #{i} wdev {dev}  {wait/MS:.3f} ms, '
                  f'{margin/MS:+.3f} ms before results')
    counts['scan durations'] = len(metrics['Trigger to first results event'])
    counts['AP responses'] = len(metrics['AP RX to response'])
    return counts


def clock(sync):
    a, guest, b = min(sync['clocks'], key=lambda x: x[2] - x[0])
    return (a + b) // 2, guest, (b - a) / MS


def host_waits(root):
    host = json.loads((root / 'host.json').read_text())
    a, start, first = clock(host['before'])
    b, finish, last = clock(host['after'])
    print(f'\nRunner–guest calibration round trips {first:.3f} and {last:.3f} ms.')
    previous = {}
    with (root / 'vcpu.schedstat').open() as log:
        next(log)
        for line in log:
            t, cpu, runtime, wait, slices = map(int, line.split())
            if cpu in previous:
                old_t, old_wait, old_slices = previous[cpu]
                wall = start + (t - a) * (finish - start) // (b - a)
                yield wall, cpu, t - old_t, wait - old_wait, slices - old_slices
            previous[cpu] = t, wait, slices


def phase(name, logs, intervals):
    guest = json.loads((logs / 'guest.json').read_text())
    start, end = guest['before'], guest['after']
    lost = sum(int(n) for stats in guest['buffers'].values() for n in
               re.findall(r'^(?:overrun|commit overrun|dropped events):\s*(\d+)',
                          stats, re.M))
    print(f'\n{name} elapsed {(end["mono"] - start["mono"])/SECOND:.2f} s, '
          f'{len(guest["cpus"])} vCPUs, {lost} trace events lost.')
    used = [int(re.search(r'^bytes:\s*(\d+)', stats, re.M)[1])
            for stats in guest['buffers'].values()]
    peak = max(used) / (1024 * guest['buffer_kb'])
    print(f'\nBusiest trace buffer used {peak:.1%} of {guest["buffer_kb"]} KiB. '
          f'Filter: `{guest["filter"]}`.')
    expected = int(os.environ['CI_HOSTAPD_NICE'])
    path = logs / 'hostapd-priority.log'
    priority = path.read_text().splitlines() if path.exists() else []
    print(f'\n{len(priority)} hostapd launches, requested nice {guest["hostapd_nice"]}.')
    correct = (bool(priority) and guest['hostapd_nice'] == expected and
               all(p.endswith(f'new priority {expected}') for p in priority))
    if not correct:
        print('\nMissing or incorrect hostapd priority setting.')
    if not intervals or not (intervals[0][0] <= start['wall'] <
                             end['wall'] <= intervals[-1][0]):
        print('\nGuest timestamps outside runner sample window.')
        correct = False
    try:
        report = json.loads((logs / 'results.json').read_text())
        failed = [m['name'] for m in report['modules'] if m['status'] != 'pass']
        print(f'\n{name} failed modules: {", ".join(failed) or "none"}.')
    except (OSError, ValueError, KeyError, TypeError):
        print(f'\n{name} module results unavailable.')
    metrics = defaultdict(list)
    worst = {}
    with open_log(logs / 'wait.trace') as src:
        for line in src:
            m = WAIT.search(line)
            if not m:
                continue
            cpu, at, comm, pid, delay = m.groups()
            if comm not in ('hostapd', 'hwsim', 'iwd', 'iw'):
                if comm not in ('iwmon', 'python3.12'):
                    comm = 'other'
                comm += ' (≥1 ms only)'
            delay = int(delay)
            metrics[comm].append(delay)
            if comm not in worst or delay > worst[comm][0]:
                worst[comm] = delay, at, cpu, pid
    heading(name + ' guest run-queue waits')
    for comm in sorted(metrics):
        distribution(comm, metrics[comm])
    print('\nLongest waits by guest monotonic time, CPU and PID\n')
    for comm, (delay, at, cpu, pid) in sorted(worst.items()):
        print(f'    {at}s CPU {cpu} PID {pid} {comm}  {delay/MS:.3f} ms')

    windows = defaultdict(list)
    single = []
    gaps = []
    top = []
    for wall, cpu, gap, wait, slices in intervals:
        if start['wall'] <= wall <= end['wall']:
            gaps.append(gap)
            if slices or wait:
                windows[cpu].append(wait)
                if slices == 1:
                    single.append(wait)
                if wait >= 5 * MS:
                    top.append((wait, wall, cpu, gap, slices))
    heading(name + ' runner scheduling')
    for cpu in sorted(windows):
        distribution(f'vCPU {cpu} wait per active interval', windows[cpu])
    distribution('Intervals with exactly one dispatch', single)
    distribution('Sampling interval', gaps)
    if top:
        print('\nLargest wait sums by estimated guest monotonic time at sample end\n')
        for wait, wall, cpu, gap, slices in sorted(top, reverse=True)[:5]:
            at = (start['mono'] + wall - start['wall']) / SECOND
            print(f'    ~{at:.6f}s vCPU {cpu}  {wait/MS:.3f} ms '
                  f'over {gap/MS:.3f} ms, {slices} dispatches')
    return (correct and not lost and bool(metrics['hostapd'])
            and len(windows) == len(guest['cpus']))


def main(root, medium):
    mode = os.environ['CI_SCHEDULING']
    print(f'## {os.environ.get("CI_PROFILE", medium)} {mode} '
          f'hostapd nice {os.environ["CI_HOSTAPD_NICE"]}')
    print('\nGuest waits are individual sched_stat_wait events. Runner waits '
          'are increases in cumulative QEMU thread run-queue time sampled '
          'every ~5 ms. A wait is charged when it ends and can span samples.')
    logs = root / 'test-logs/logs'
    recorded = json.loads((root / 'host.json').read_text())['mode']
    if mode != recorded:
        raise SystemExit(f'Expected {mode}, found {recorded}')
    intervals = list(host_waits(root))
    ok = True
    for name, path in [('Suite', logs), ('Scans', logs / 'probes')]:
        if (path / 'guest.json').exists():
            ok &= phase(name, path, intervals)
        else:
            print(f'\nMissing {name} scheduling data.')
            ok = False
    counts = probes(root, medium)
    if (not ok or counts['iw calls'] != 4096 or counts['triggers'] != 4096
            or not counts['scan durations']
            or (medium == 'softmac' and not counts['AP responses'])):
        raise SystemExit('Incomplete latency measurements. See raw logs.')


if __name__ == '__main__':
    main(Path(sys.argv[1]), os.environ['CI_MEDIUM'])
