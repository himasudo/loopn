"""`loopn service`: run `loopn up` in the background as a systemd user service.

The service keeps the controller and the dashboard running when the terminal is closed, starts them again when
they stop with an error, and starts them when the owner logs in (or at boot, once `loginctl enable-linger` is
on for the owner). It runs as the owner, with the PATH the owner had when installing it, so it finds the same
claude, codex and git.

Two things it needs are kept out of the unit file:

- The dashboard's access token, made at install and kept in ~/.config/loopn/<unit>.env (readable by the owner
  only), so the dashboard's address stays the same from one start to the next.
- The GitHub token. By default it is asked of the GitHub CLI each time the service starts (`gh auth token`), so
  it is not written anywhere new. With --save-token the token in the environment now is written into the same
  file instead, for machines without gh.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys

TOKEN_ENV = "LOOPN_SERVE_TOKEN"


class ServiceError(Exception):
    pass


def config_home():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def unit_name(config):
    """loopn-<project>.service, from the project's name."""
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(config["project"].get("name") or config["project"]["repository"]))
    return "loopn-%s.service" % (name.strip("-.").lower() or "project")


def paths(config):
    unit = unit_name(config)
    return {"unit": config_home() / "systemd" / "user" / unit,
            "env": config_home() / "loopn" / (unit[:-len(".service")] + ".env"), "name": unit}


def _quote(arg):
    """One argument for ExecStart: systemd reads $ and % itself, so both are doubled, and spaces are quoted."""
    text = str(arg).replace("%", "%%").replace("$", "$$")
    if re.fullmatch(r"[A-Za-z0-9_@%+=:,./$-]+", text):
        return text
    return '"%s"' % text.replace("\\", "\\\\").replace('"', '\\"')


def _path(path):
    """A path setting such as WorkingDirectory=: systemd takes the rest of the line as it is, with no quoting,
    and reads % itself."""
    text = str(path)
    if "\n" in text or "\r" in text or not text.startswith("/"):
        raise ServiceError("the service cannot use the path %r" % text)
    return text.replace("%", "%%")


def render(config, *, port, python, path_env, gh=None, token_env="GITHUB_TOKEN"):
    """The unit file's text."""
    files = paths(config)
    command = [python, "-m", "loopn.cli", "--config", str(Path(config["path"]).resolve()), "up", "--port", str(port)]
    if gh:
        # Ask the GitHub CLI for the token at each start: it is written nowhere new.
        script = 'export %s="$(%s auth token)" && exec "$0" "$@"' % (token_env, shlex.quote(gh))
        command = ["/bin/sh", "-c", script] + command
    lines = [
        "# Written by `loopn service install`. `loopn service uninstall` removes it.",
        "[Unit]",
        "Description=Loopn for %s" % config["project"]["repository"],
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        "WorkingDirectory=%s" % _path(Path(config["path"]).resolve().parent),
        "Environment=%s" % _quote("PATH=" + path_env),
        "Environment=PYTHONUNBUFFERED=1",
        "EnvironmentFile=%s" % _path(files["env"]),
        "ExecStart=%s" % " ".join(_quote(part) for part in command),
        "Restart=on-failure",
        "RestartSec=30",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ]
    return "\n".join(lines)


def read_env(path):
    """{name: value} from an env file Loopn wrote."""
    found = {}
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return found
    for line in text.splitlines():
        name, sep, value = line.partition("=")
        if sep and re.fullmatch(r"[A-Z_][A-Z0-9_]*", name.strip()):
            found[name.strip()] = value.strip()
    return found


def _write_private(path, text):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, 0o600)


def systemctl(*args, run=subprocess.run):
    proc = run(["systemctl", "--user", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
               stderr=subprocess.STDOUT, timeout=60)
    return proc.returncode, (proc.stdout or b"").decode("utf-8", "replace").strip()


def install(config, *, port, save_token=False, start=True, python=None, run=subprocess.run, which=shutil.which):
    """Write the unit and its env file, then enable and start the service. Returns lines to print."""
    if which("systemctl") is None:
        raise ServiceError("systemd is not available here; run `loopn up` in a terminal, or under tmux or screen")
    files = paths(config)
    token_env = config.get("github", {}).get("token_env", "GITHUB_TOKEN")
    if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", token_env):
        raise ServiceError("github.token_env must be the name of an environment variable")
    env = read_env(files["env"])
    serve = env.get(TOKEN_ENV) or os.environ.get(TOKEN_ENV) or secrets.token_urlsafe(24)
    lines = ["%s=%s" % (TOKEN_ENV, serve)]
    gh = None
    if save_token:
        token = os.environ.get(token_env, "")
        if not token:
            raise ServiceError("--save-token writes $%s into the service's env file, but it is not set" % token_env)
        if "\n" in token or "\r" in token:
            raise ServiceError("$%s holds a line break" % token_env)
        lines.append("%s=%s" % (token_env, token))
    else:
        gh = which("gh")
        if gh is None:
            raise ServiceError("the service asks the GitHub CLI (gh) for a token at each start, and gh is not "
                               "installed; install it and run `gh auth login`, or use --save-token")
        proc = run([gh, "auth", "token"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                   timeout=30)
        if proc.returncode != 0 or not (proc.stdout or b"").strip():
            raise ServiceError("`gh auth token` gives no token; run `gh auth login`, or use --save-token")
    _write_private(files["env"], "# Written by `loopn service install`. Readable by you only.\n" + "\n".join(lines) + "\n")
    files["unit"].parent.mkdir(parents=True, exist_ok=True)
    files["unit"].write_text(render(config, port=port, python=python or sys.executable,
                                    path_env=os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), gh=gh,
                                    token_env=token_env), encoding="utf-8")
    said = ["wrote %s" % files["unit"], "wrote %s (the dashboard's access token%s)" % (
        files["env"], " and the GitHub token" if save_token else "")]
    code, out = systemctl("daemon-reload", run=run)
    if code != 0:
        raise ServiceError("systemctl --user daemon-reload failed: %s" % out[-300:])
    if start:
        code, out = systemctl("enable", "--now", files["name"], run=run)
        if code != 0:
            raise ServiceError("systemctl --user enable --now %s failed: %s" % (files["name"], out[-300:]))
        said.append("started %s; it starts again when you log in" % files["name"])
    said.append("dashboard: http://127.0.0.1:%d/#token=%s" % (port, serve))
    said.append("To keep it running after you log out and start it at boot: loginctl enable-linger %s"
                % _user())
    return said


def uninstall(config, *, run=subprocess.run):
    files = paths(config)
    said = []
    if files["unit"].exists():
        systemctl("disable", "--now", files["name"], run=run)
        files["unit"].unlink()
        said.append("stopped and removed %s" % files["name"])
    if files["env"].exists():
        files["env"].unlink()
        said.append("removed %s" % files["env"])
    systemctl("daemon-reload", run=run)
    return said or ["%s is not installed" % files["name"]]


def status(config, *, run=subprocess.run):
    files = paths(config)
    if not files["unit"].exists():
        return ["%s is not installed; `loopn service install` installs it" % files["name"]]
    code, state = systemctl("is-active", files["name"], run=run)
    said = ["%s: %s" % (files["name"], state or "unknown")]
    token = read_env(files["env"]).get(TOKEN_ENV)
    port = re.search(r"--port (\d+)", files["unit"].read_text(encoding="utf-8"))
    if token and port:
        said.append("dashboard: http://127.0.0.1:%s/#token=%s" % (port.group(1), token))
    said.append("logs: journalctl --user -u %s -f" % files["name"])
    return said


def _user():
    try:
        import getpass
        return getpass.getuser()
    except Exception:
        return "$USER"
