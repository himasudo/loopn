"""Check a real agent in the sandbox on this machine: python3 -m loopn.smoke [--binary PATH] [--config-dir PATH]

Runs one tiny task with the Claude Code CLI inside bubblewrap and prints what
happened. It prints no credentials. It uses a small amount of the subscription.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import tempfile

from .adapters.claude import ClaudeAdapter, parse_result
from .sandbox import BwrapRunner, SandboxUnavailable


def main(argv=None):
    parser = argparse.ArgumentParser(prog="loopn.smoke")
    parser.add_argument("--binary", default="~/.local/bin/claude")
    parser.add_argument("--config-dir", default="~/.claude")
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args(argv)
    try:
        runner = BwrapRunner()
    except SandboxUnavailable as exc:
        print("SANDBOX: unavailable: %s" % exc)
        return 2
    adapter = ClaudeAdapter(runner, binary=args.binary, config_dir=args.config_dir)
    print("SANDBOX: ok")
    print("BINARY: %s (exists: %s)" % (adapter.binary, adapter.binary.exists()))
    code, out = runner.run([adapter.binary, "--version"], cwd=tempfile.gettempdir(), timeout=60,
                           ro=[adapter.binary.parent])
    print("VERSION IN SANDBOX: exit %s: %s" % (code, out.strip()[-120:]))
    code, out = runner.run(["true"], cwd=tempfile.gettempdir(), timeout=30, network="https")
    print("NETWORK GATE (Landlock, port 443 only): %s" % ("ok" if code == 0 else "FAILED: " + out.strip()[-200:]))
    with tempfile.TemporaryDirectory(prefix="loopn-smoke-") as temp:
        work = Path(temp)
        (work / "README.md").write_text("# smoke test\n")
        code, out = adapter.ask(work, "Create a file named hello.txt containing exactly the word ok. Then stop.",
                                timeout=args.timeout)
        result = parse_result(out)
        print("AGENT EXIT: %s" % code)
        if result is None:
            print("AGENT RESULT: none parsed. Last output:\n%s" % out.strip()[-1500:])
        else:
            print("AGENT RESULT KEYS: %s" % sorted(result))
            print("AGENT is_error=%s subtype=%s turns=%s" % (result.get("is_error"), result.get("subtype"),
                                                            result.get("num_turns")))
            print("AGENT TEXT: %s" % str(result.get("result"))[:400])
        created = (work / "hello.txt").exists()
        print("FILE CREATED IN WORKSPACE: %s%s" % (created, " -> %r" % (work / "hello.txt").read_text()[:20] if created else ""))
        print("FILES: %s" % sorted(p.name for p in work.iterdir()))
    ok = code == 0 and result is not None and not result.get("is_error") and created
    print("SMOKE: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
