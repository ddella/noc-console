"""What a driver and an inventory must provide.

A driver only knows how to reach a switch. The command filter, the removal of secrets and
the limit on parallel commands are in switches.py, so they apply to every driver.
"""

from dataclasses import dataclass
from typing import Protocol

TIMEOUT = 30  # seconds per switch


class SwitchError(Exception):
    """A problem to show to the user."""


@dataclass(frozen=True)
class Switch:
    name: str  # what people see and type, e.g. dc1-leaf1a
    address: str  # what the driver connects to: a container name, IP address or host name
    driver: str  # which driver to use, e.g. "docker"


class Inventory(Protocol):
    def switches(self) -> list[Switch]:
        """Return all switches, or raise SwitchError."""


class Driver(Protocol):
    def run(self, switch: Switch, command: str) -> str:
        """Run one command and return its text output.

        Raise SwitchError with the reason if it fails or takes longer than TIMEOUT.
        Several threads call this at the same time. The command is already checked.
        """
