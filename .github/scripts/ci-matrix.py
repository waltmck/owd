#!/usr/bin/env python3
"""Kernel coverage on the baseline; complementary toolchains on latest."""
import json
import sys
from pathlib import Path


def profile_id(*, suite, arch, cc, libc, sanitizers, series, medium):
    suffix = '-asan-ubsan' if sanitizers else ''
    # Only the integration tests use radios
    if suite == 'integration':
        suite += '-' + medium
    return f'{suite}-{arch}-{cc}-{libc}{suffix}-linux-{series}'


def matrix():
    pins = json.loads((Path(__file__).parent.parent /
                       'nix/kernels.json').read_text())
    latest = max(pins, key=lambda s: tuple(map(int, s.split('.'))))
    baseline = dict(arch='x86_64', cc='gcc', libc='glibc', sanitizers=False)
    profiles = [baseline, dict(baseline, arch='aarch64'),
                dict(baseline, cc='clang'), dict(baseline, libc='musl'),
                dict(baseline, cc='clang', sanitizers=True)]
    rows = []
    for profile in profiles:
        kernels = pins if profile == baseline else [latest]
        for series in kernels:
            suites = [('unit', 'softmac')]
            if profile['arch'] == 'x86_64':
                suites += [('integration', 'softmac'),
                           ('integration', 'fullmac')]
            for suite, medium in suites:
                row = dict(profile, series=series, suite=suite,
                           medium=medium)
                row['id'] = profile_id(**row)
                rows.append(row)
    if len({row['id'] for row in rows}) != len(rows):
        raise ValueError('Duplicate CI profile ID')
    return {'include': rows}


def latency_matrix():
    # Compare placements within a runner. Both sets include pin4 to
    # connect the comparisons without seven consecutive VM boots.
    groups = {
        'pinned': ('pin3-io', 'double3-io', 'pin4', 'double4'),
        'baseline': ('free2', 'free4', 'pin4', 'workers4'),
    }
    rows = []
    for medium, repeats in [('softmac', 12), ('fullmac', 8)]:
        for i in range(repeats):
            for group, modes in groups.items():
                # Each four-row cycle balances positions and preceding
                # modes. Swap priorities between cycles.
                order = [modes[(i + j) % 4] for j in (0, 1, 3, 2)]
                nice = -10 if (i + i // 4) % 2 else 0
                rows.append(dict(id=f'latency-{medium}-{group}-{i+1:02d}',
                                 arch='x86_64', cc='gcc', libc='glibc',
                                 sanitizers=False, series='6.12',
                                 modes=' '.join(order), nice=str(nice),
                                 suite='integration', medium=medium))
    return {'include': rows}


if __name__ == '__main__':
    rows = latency_matrix() if sys.argv[1:] == ['--latency'] else matrix()
    print(json.dumps(rows, separators=(',', ':')))
