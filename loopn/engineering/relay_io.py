"""Native relay IO. Every entry is closed before DNS, processes or sockets."""
import os
import socket
import subprocess
import time

from .contracts import BoundaryError, require_native_execution
from .codex import strict_json
from .relay import HOSTS, checked_answers, public_address


DNS_HELPER = '''import json,socket,sys
rows=socket.getaddrinfo(sys.argv[1],443,socket.AF_UNSPEC,socket.SOCK_STREAM,socket.IPPROTO_TCP)
if not 1<=len(rows)<=16: raise SystemExit(2)
print(json.dumps([[r[0],r[4][0]] for r in rows],separators=(',',':')))
'''


class NativeRelayIO:
    simulated = False

    def __init__(self,meter=None): self.meter=meter

    def connect(self, host, deadline):
        require_native_execution()
        if host not in HOSTS or not 0 < deadline - time.monotonic() <= 3.1:
            raise BoundaryError('native relay destination/deadline differs')
        # This runs as an already cgroup-contained child of the owned relay.
        # NSS/DNS can block: use a disposable bounded process, not an immortal
        # resolver thread. /proc/self/exe is the checked running Python image.
        try:
            process = subprocess.Popen(('/proc/self/exe', '-I', '-S', '-c', DNS_HELPER, host),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                close_fds=True, env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
            try: output, _ = process.communicate(timeout=max(.001, deadline - time.monotonic()))
            except BaseException:
                process.kill()
                try: process.communicate(timeout=1.)
                except subprocess.TimeoutExpired: pass
                raise
            if process.returncode != 0 or len(output) > 4096: raise BoundaryError('relay resolver unavailable')
            answers = checked_answers(strict_json(output))
            for family, address in answers:
                remaining = deadline - time.monotonic()
                if remaining <= 0: break
                stream = socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP)
                try:
                    stream.settimeout(remaining)
                    stream.connect((address, 443) if family == socket.AF_INET else (address, 443, 0, 0))
                    peer = stream.getpeername()
                    if public_address(peer[0]) != public_address(address) or peer[1] != 443:
                        raise BoundaryError('relay peer differs from validated DNS destination')
                    if self.meter is not None:
                        if os.write(self.meter,b'A' if host=='auth.openai.com' else b'M')!=1: raise BoundaryError('relay observation interrupted')
                    return stream
                except OSError:
                    stream.close()
                except BaseException:
                    stream.close(); raise
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise BoundaryError('relay resolution/dial unavailable') from None
        raise BoundaryError('relay approved endpoint unavailable')
