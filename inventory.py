"""The list of switches, from a YAML file. See inventory.example.yaml."""

import re
from pathlib import Path

import yaml

from .drivers import Switch, SwitchError

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
ADDRESS = re.compile(r"(?:\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9][A-Za-z0-9_.-]*)(?::[0-9]{1,5})?")  # host or host:port


class FileInventory:
    """Reads the file every time, so changes work without a restart."""

    def __init__(self, path: Path):
        self.path = path

    def switches(self) -> list[Switch]:
        try:
            data = yaml.safe_load(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as error:
            raise SwitchError(f"Cannot read the inventory: {error}") from None
        rows = data.get("switches") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not rows:
            raise SwitchError(f'{self.path.name}: it must contain a list called "switches"')
        found: dict[str, Switch] = {}
        for number, row in enumerate(rows, 1):
            where = f"{self.path.name}, switch {number}"
            if not isinstance(row, dict) or not {"name", "address"} <= row.keys() <= {"name", "address", "driver"}:
                raise SwitchError(f"{where}: give name, address and optionally driver")
            switch = Switch(str(row["name"]), str(row["address"]), str(row.get("driver", "eapi")))
            if not NAME.fullmatch(switch.name):
                raise SwitchError(f"{where}: invalid name {switch.name!r}")
            if not ADDRESS.fullmatch(switch.address):
                raise SwitchError(f"{where}: invalid address {switch.address!r}")
            if switch.name in found:
                raise SwitchError(f"{where}: {switch.name} is in the list twice")
            found[switch.name] = switch
        return list(found.values())
