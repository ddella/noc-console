"""Build the switch client from the settings in .env."""

import os
from pathlib import Path

from .drivers import SwitchError
from .drivers.docker import DockerLab
from .drivers.eapi import EapiDriver
from .drivers.ssh import SshDriver
from .inventory import FileInventory
from .switches import SwitchClient

FOLDER = Path(__file__).parent.parent  # paths in .env are relative to this folder


def _true(name: str) -> bool:
    value = (os.getenv(name) or "").lower()
    if value not in ("", "true", "false"):
        raise ValueError(f"{name} must be true or false")
    return value == "true"


def _file(name: str, default: str = "") -> Path | None:
    """The file in this setting. "~" is the home folder of the account that runs the console."""
    value = os.getenv(name) or default
    if not value:
        return None
    path = FOLDER / Path(value).expanduser()
    if not os.access(path, os.R_OK) or not path.is_file():
        raise ValueError(f"Cannot read {name}: {path}")
    return path


def _ssh_driver() -> SshDriver:
    insecure, jump = _true("SSH_INSECURE"), os.getenv("SSH_JUMP") or ""
    default = "~/.ssh/known_hosts"
    if insecure and not jump:  # then nothing uses the known hosts
        known_hosts = Path(default).expanduser()
    else:
        known_hosts = _file("SSH_KNOWN_HOSTS", default)
    driver = SshDriver(os.environ["SSH_USER"], _file("SSH_KEY_FILE"), known_hosts, insecure,
                       jump, _file("SSH_JUMP_KEY_FILE") if jump else None)
    if insecure:
        print("WARNING: SSH_INSECURE=true: switch host keys are not checked. Only for a lab.")
    return driver


def switch_client_from_env() -> SwitchClient:
    """Raise ValueError, with a message for the user, if a setting is wrong."""
    lab = DockerLab(os.getenv("SWITCH_HOST") or "", os.getenv("SWITCH_PREFIX") or "clab-netops-")
    path = os.getenv("SWITCH_INVENTORY")
    if not path:
        return SwitchClient(lab, {"docker": lab})  # the lab: ask docker which switches there are

    inventory = FileInventory(FOLDER / path)
    try:
        used = {switch.driver for switch in inventory.switches()}
    except SwitchError as error:
        raise ValueError(str(error)) from None
    if unknown := used - {"docker", "eapi", "ssh"}:
        raise ValueError(f"Unknown driver in {path}: {', '.join(sorted(unknown))}")

    drivers = {"docker": lab}
    user, password = os.getenv("EAPI_USER"), os.getenv("EAPI_PASSWORD")
    if user and password:
        ca_file, insecure = os.getenv("EAPI_CA_FILE"), _true("EAPI_INSECURE")
        try:
            drivers["eapi"] = EapiDriver(
                user, password, str(FOLDER / ca_file) if ca_file else "", insecure)
        except OSError as error:  # includes ssl.SSLError
            raise ValueError(f"Cannot use EAPI_CA_FILE: {error}") from None
        if insecure:
            print("WARNING: EAPI_INSECURE=true: switch certificates are not checked. Only for a lab.")
    elif "eapi" in used:
        raise ValueError("Set EAPI_USER and EAPI_PASSWORD in .env")
    if os.getenv("SSH_USER") and os.getenv("SSH_KEY_FILE"):
        drivers["ssh"] = _ssh_driver()
    elif "ssh" in used:
        raise ValueError("Set SSH_USER and SSH_KEY_FILE in .env")
    return SwitchClient(inventory, drivers)
