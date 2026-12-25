"""Arista switches, reached with SSH, directly or through a jump host.

It runs the system's ssh program, so ~/.ssh/config and ssh-agent work. The settings given
here win over ~/.ssh/config, but ssh also tries the keys that are listed there for a switch.
"""

import re
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

from . import TIMEOUT, Switch, SwitchError

HOST = r"(?:\[(?P<ipv6>[0-9A-Fa-f:.]+)\]|(?P<host>[A-Za-z0-9][A-Za-z0-9_.-]*))(?::(?P<port>[0-9]{1,5}))?"
ADDRESS = re.compile(HOST)  # host or host:port
JUMP = re.compile(r"(?:(?P<user>[A-Za-z0-9_][A-Za-z0-9_.-]*)@)?" + HOST)  # the same, with an optional user@
USER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@\\-]*")

COMMON = [
    "-o", "BatchMode=yes",  # never wait for a password
    "-o", "LogLevel=ERROR",
    "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no", "-o", "ForwardX11=no",
    "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3",
]


def _path(path: Path | str) -> str:
    return str(path).replace("%", "%%")  # ssh gives % a special meaning


def _key(path: Path) -> list[str]:
    # Not "-i": that ignores a path with %% in it.
    return ["-o", f'IdentityFile="{_path(path)}"', "-o", "IdentitiesOnly=yes"]


def _host_keys(known_hosts: Path) -> list[str]:
    return ["-o", "StrictHostKeyChecking=yes", "-o", f'UserKnownHostsFile="{_path(known_hosts)}"']


def _target(match: re.Match) -> list[str]:
    port = ["-p", match["port"]] if match["port"] else []
    return [*port, "--", match["ipv6"] or match["host"]]


class SshDriver:
    def __init__(self, user: str, key_file: Path, known_hosts: Path, insecure: bool = False,
                 jump: str = "", jump_key_file: Path | None = None):
        """jump: [user@]host[:port] of the jump host, or a name in ~/.ssh/config. Empty = connect directly.

        jump_key_file: private key for the jump host. None = what ~/.ssh/config says.
        insecure: accept any switch host key. The key of the jump host is always checked.
        """
        if not USER.fullmatch(user):
            raise ValueError(f"Invalid SSH_USER: {user}")
        # Keep each connection for a minute: a login can take a switch 2 seconds.
        self._dir = tempfile.TemporaryDirectory(prefix="noc-")
        self._reuse = self._share("%C")  # %C = a different name for each switch
        self._options = [
            *COMMON, "-T", "-o", "ConnectTimeout=10", "-l", user, *_key(key_file),
        ]
        if insecure:
            self._options += ["-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null"]
        else:
            self._options += _host_keys(known_hosts)
        if jump:
            self._options += ["-o", f"ProxyCommand={self._jump_command(jump, jump_key_file, known_hosts)}"]

    def _share(self, name: str) -> list[str]:
        return ["-o", "ControlMaster=auto", "-o", "ControlPersist=60",
                "-o", f'ControlPath="{_path(self._dir.name)}/{name}"']

    def _jump_command(self, jump: str, key_file: Path | None, known_hosts: Path) -> str:
        """Like ProxyJump, but that has no way to set the key of the jump host."""
        match = JUMP.fullmatch(jump)
        if not match:
            raise ValueError(f"Invalid SSH_JUMP: {jump}")
        # All switches share one connection to the jump host.
        command = ["ssh", *COMMON, "-o", "ConnectTimeout=10", *_host_keys(known_hosts), *self._share("jump")]
        if match["user"]:
            command += ["-l", match["user"]]
        if key_file:
            command += _key(key_file)
        command += _target(match)
        # The first ssh replaces %h and %p with the switch, and %% with %.
        command = [part.replace("%", "%%") for part in command]
        return shlex.join([command[0], "-W", "[%h]:%p", *command[1:]])

    def run(self, switch: Switch, command: str) -> str:
        match = ADDRESS.fullmatch(switch.address)
        if not match:
            raise SwitchError(f"Invalid address: {switch.address}")
        # Only this command is sent, never "enable", so it runs with the login's own rights.
        arguments = [*self._options, *_target(match), command]
        deadline = time.monotonic() + TIMEOUT
        try:
            result = self._ssh([*self._reuse, *arguments], deadline)
            if result.returncode == 255 and "Permission denied" not in result.stderr:
                # A shared connection may be broken, and ssh hides the errors of the jump host when it
                # shares one. So try once more without. Not after a refused login: that can lock an account.
                result = self._ssh(["-o", "ControlMaster=no", "-o", "ControlPath=none", *arguments], deadline)
        except subprocess.TimeoutExpired:
            raise SwitchError(f"No answer after {TIMEOUT} seconds") from None
        except OSError as error:
            raise SwitchError(f"Cannot start ssh: {error}") from None
        if result.returncode == 255:  # ssh itself failed, not the command
            raise SwitchError(self._reason(switch, result.stderr))
        # EOS repeats a command that has a filter.
        output = result.stdout.strip().removeprefix(f"> {command}\n").strip()
        if result.returncode:
            raise SwitchError(f"{output}\n{result.stderr}".strip() or f"The command failed ({result.returncode})")
        return output

    @staticmethod
    def _ssh(arguments: list[str], deadline: float) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["ssh", *arguments], capture_output=True, text=True, errors="replace",
            timeout=max(deadline - time.monotonic(), 1), stdin=subprocess.DEVNULL,
        )

    @staticmethod
    def _reason(switch: Switch, stderr: str) -> str:
        # Do not write "key" before other words here: remove_secrets() would remove those.
        reason = f"Cannot connect to {switch.address}: "
        if changed := re.search(r"Host key for (\S+) has changed", stderr):
            return reason + (f"{changed[1]} does not have the identity that is in the known hosts file. "
                             "Find out why before you change that file.")
        if unknown := re.search(r"host key is known for (\S+)", stderr):
            return reason + f"{unknown[1]} is not in the known hosts file (SSH_KNOWN_HOSTS)."
        return reason + (stderr.strip()[-500:] or "ssh gave no reason")
