#!/usr/bin/env python3
"""Run the integration harness in an already booted test VM."""
import json
import os
from pathlib import Path
import runpy
import sys
from urllib.parse import quote


def claim(queue, name):
    # hostfs forwards mkdir to the host. Only one guest can create
    # this directory, even if several reach the same module at once.
    try:
        (queue / quote(name, safe='')).mkdir()
    except FileExistsError:
        return False
    return True


def main():
    tools = Path.cwd() / 'tools'
    sys.path.insert(0, str(tools))
    import runner

    shared = 'CI_UML_SHARD' in os.environ
    claimed = []

    class GuestRunner(runner.RunnerAbstract):
        def claim_test(self, name):
            if not shared:
                return True
            if not claim(Path('/ci/queue'), name):
                return False
            claimed.append(name)
            return True

        def stop(self):
            if shared:
                path = Path(self.args.result).with_name('claimed.json')
                path.write_text(json.dumps(claimed))

    args = runner.RunnerCoreArgParse().parse_args()
    # The guest filesystems are mounted and the CI wrapper supplies a PTY.
    runner.Runner = lambda: GuestRunner(args)
    runpy.run_path(str(tools / 'run-tests'), run_name='__main__')


if __name__ == '__main__':
    main()
