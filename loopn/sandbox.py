"""Process runners for test commands and agents.

PlainRunner gives a clean environment, a timeout and process-group cleanup. It
is NOT a security boundary. The bubblewrap runner that is one arrives with the
first real agent adapter; until then only the mock adapter is supported.
"""
from __future__ import annotations

import os
import signal
import subprocess


class PlainRunner:
    isolated = False

    def run(self, argv, *, cwd, timeout, network=False):
        """Run a command and return (exit_code, combined_output_tail). 124 means timeout."""
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(cwd), "LC_ALL": "C",
               "PYTHONDONTWRITEBYTECODE": "1"}
        proc = subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            out, _ = proc.communicate(timeout=timeout)
            code = proc.returncode
        except subprocess.TimeoutExpired:
            code, out = 124, b"timed out"
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        return code, out.decode("utf-8", "replace")[-4000:]
