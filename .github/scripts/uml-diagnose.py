"""Sample the test branch's UML kernel when it stops making progress."""
import os
from pathlib import Path
import socket
import struct
import subprocess
import time


def kernel():
    for entry in Path('/proc').glob('[0-9]*/exe'):
        try:
            binary = entry.readlink()
            if binary.name == 'linux' and '-owd-uml-' in str(binary):
                return entry.parent
        except OSError:
            continue
    raise RuntimeError('UML kernel exited early')


def tasks(proc):
    for line in (proc / 'environ').read_bytes().split(b'\0'):
        if not line.startswith(b'HOME='):
            continue
        home = Path(os.fsdecode(line[5:]))
        for console in home.glob('.uml/*/mconsole'):
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
                sock.settimeout(3)
                sock.bind(str(home / 'sample'))
                sock.connect(str(console))
                sock.send(struct.pack('III512s', 0xcafebabe, 2, 8, b'sysrq t'))
                while True:
                    data = sock.recv(524)
                    err, more, length = struct.unpack_from('III', data)
                    print(data[12:12+length].rstrip(b'\0').decode(errors='replace'))
                    if err or not more:
                        break


driver = subprocess.Popen(['.ci-driver/bin/owd-uml', str(Path.cwd() / '.ci-logs')])
time.sleep(15)
proc = kernel()
if os.environ['CI_SERIES'] in ('6.6', '7.3'):
    time.sleep(225)
subprocess.run(['ps', '-eo', 'comm,pid,ppid,%cpu,state,wchan:30', '--sort=-%cpu'])
try:
    tasks(proc)
except OSError as error:
    print(error)
print('Inspecting UML', proc, flush=True)
os.execlp('gdb', 'gdb', '-nx', '-batch', '-p', proc.name, '-ex',
          'set confirm off', '-ex', 'thread apply all bt 30',
          '-ex', 'x/12i $pc', '-ex', 'kill', '-ex', 'quit 1')
