"""Containerlab cEOS switches, reached with "docker exec". For the lab only."""

import shlex
import subprocess
import tempfile

from . import TIMEOUT, Switch, SwitchError


class DockerLab:
    """Both the inventory (the running cEOS containers) and the driver."""

    def __init__(self, host: str = "", prefix: str = "clab-netops-"):
        """host: SSH address of the server that runs docker, or "" for this machine."""
        self.prefix = prefix
        self._ssh: list[str] = []
        if host:
            if host.startswith("-"):
                raise ValueError(f"Invalid SWITCH_HOST: {host}")
            # Reuse one SSH connection for all commands, which is much faster.
            self._dir = tempfile.TemporaryDirectory(prefix="noc-")
            self._ssh = [
                "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                "-o", "ControlMaster=auto", "-o", "ControlPersist=60",
                "-o", f"ControlPath={self._dir.name}/ssh", host,
            ]

    def _docker(self, *args: str) -> subprocess.CompletedProcess:
        command = ["docker", *args]
        if self._ssh:
            # SSH hands the command to a remote shell, so shlex.join quotes every argument.
            command = [*self._ssh, shlex.join(command)]
        return subprocess.run(
            command, capture_output=True, text=True, errors="replace",
            timeout=TIMEOUT, stdin=subprocess.DEVNULL,
        )

    def switches(self) -> list[Switch]:
        try:
            result = self._docker("ps", "--format", "{{.Names}} {{.Image}}")
        except subprocess.TimeoutExpired:
            raise SwitchError("The lab server did not answer.") from None
        if result.returncode:
            raise SwitchError(f"Cannot list the switches: {result.stderr.strip()[:300]}")
        rows = (line.split() for line in result.stdout.splitlines())
        return [
            Switch(row[0].removeprefix(self.prefix), row[0], "docker") for row in rows
            if len(row) == 2 and row[0].startswith(self.prefix) and "/ceos:" in row[1]
        ]

    def run(self, switch: Switch, command: str) -> str:
        try:
            # "-p 15" is EOS privileged mode, needed for "show running-config". The switch would
            # also accept changes, so check_command() is what keeps this console read-only.
            result = self._docker("exec", switch.address, "Cli", "-p", "15", "-c", command)
        except subprocess.TimeoutExpired:
            raise SwitchError(f"No answer after {TIMEOUT} seconds") from None
        output = (result.stdout + result.stderr).strip()
        if result.returncode:
            raise SwitchError(output)
        return output
