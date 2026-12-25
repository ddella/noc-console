"""Read-only access to the switches: the command filter, secret removal and parallel limit.

How a switch is reached is in drivers/. All access goes through SwitchClient.run().
"""

import re
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase

from .drivers import Driver, Inventory, Switch, SwitchError

MAX_PARALLEL = 4  # for all users together, so the console cannot overload the switches or lab server

# Only simple text: no newlines, redirects (>) or other special characters.
SAFE_TEXT = re.compile(r"""[A-Za-z0-9 ./:,_|*^$"'()\[\]+=-]+""")
SAFE_FILTERS = {"include", "exclude", "begin", "section", "json", "no-more"}

REMOVED = "<removed>"
# Everything after one of these is removed, up to the end of the line. It is better to
# remove too much than too little, so harmless text after such a word can disappear too.
SECRET = re.compile(r"""(
      (?<![\w-]) (?:secret|password|passwd|passphrase|(?:[\w-]+-)?key|key-string) (?:\s*[:=]\s*|\s+)
        (?!(?:minimum|policy|encryption)\s)              # password rules, not passwords
    | \bsnmp-server\ community\s+
    | \bsnmp-server\ host\s+\S+\s+(?:vrf\s+\S+\s+)?     # the community follows the host
    | \bsnmp-server\ user\s.*?\s(?:auth|priv|localized)\s+
    | \bcommunity\ (?:name|string)\s*:\s*
    | \bauthentication\ text\s+
    )\S.*""", re.VERBOSE | re.IGNORECASE)
# These can be anywhere in a line; only the value itself is removed.
SECRET_VALUES = [
    re.compile(r"(\$(?:\d\w?|sha512)\$)[^\s\"]+"),                            # password hashes
    re.compile(r"(://[^\s/:@\"]*:)[^\s/@\"]+(?=@)"),                          # https://user:password@host
    re.compile(r"(\s--?\w*(?:auth|password|passwd|token|secret|key)[= ])[^\s\"]+", re.I),  # daemon options
    re.compile(r"(\buser:\s+)\S+(?=\s+security model)", re.I),               # show snmp host
    re.compile(r"(\")eyJ[\w-]+\.[\w.-]+|(\b)eyJ[\w-]+\.[\w.-]+"),             # web tokens
]
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
JSON_TEXT = re.compile(r'"(?:[^"\\]|\\.)*"')
JSON_SECRET = re.compile(
    r'("[\w-]*(?:secret|password|passwd|passphrase|community(?:name|string)|sshkey|authkey|privkey|sharedkey)"\s*:\s*)'
    r'(?:"(?:[^"\\]|\\.)*"|[^\s,{}\[\]]+)', re.I)


def check_command(command: str) -> str:
    """Return the cleaned-up command, or raise SwitchError if it is not allowed."""
    command = command.strip()
    if not SAFE_TEXT.fullmatch(command):
        raise SwitchError("The command is empty or contains characters that are not allowed.")
    main, *filters = [part.split() for part in command.split("|")]
    if len(main) < 2 or main[0] != "show":
        raise SwitchError("Only full 'show ...' commands are allowed.")
    if "tech-support".startswith(main[1]):  # also catches abbreviations
        raise SwitchError("show tech-support is too large. Use a more specific command.")
    if any(not f or f[0] not in SAFE_FILTERS for f in filters):
        raise SwitchError("Allowed filters after | are: " + ", ".join(sorted(SAFE_FILTERS)))
    return command


def remove_secrets(output: str) -> str:
    """Replace passwords, keys and SNMP communities with <removed>."""
    output = PRIVATE_KEY.sub(REMOVED, output)
    lines = []
    for line in output.splitlines():
        for pattern in SECRET_VALUES:
            line = pattern.sub(lambda m: (m[1] or "") + REMOVED, line)
        if line.lstrip().startswith('"'):  # JSON: clean inside each quoted text, so it stays valid
            line = JSON_SECRET.sub(rf'\1"{REMOVED}"', line)
            line = JSON_TEXT.sub(lambda m: '"' + SECRET.sub(rf"\1{REMOVED}", m[0][1:-1]) + '"', line)
        else:
            line = SECRET.sub(rf"\1{REMOVED}", line)
        lines.append(line)
    return "\n".join(lines)


class SwitchClient:
    def __init__(self, inventory: Inventory, drivers: Mapping[str, Driver]):
        """drivers: one driver for each driver name used in the inventory."""
        self._inventory = inventory
        self._drivers = drivers
        self._pool = ThreadPoolExecutor(MAX_PARALLEL)

    def names(self) -> list[str]:
        """Return the names of all switches, e.g. dc1-leaf1a."""
        return sorted(switch.name for switch in self._inventory.switches())

    def _run_one(self, switch: Switch, command: str) -> dict:
        try:
            if switch.driver not in self._drivers:
                raise SwitchError(f"Unknown driver: {switch.driver}")
            ok, output = True, self._drivers[switch.driver].run(switch, command)
        except SwitchError as error:
            ok, output = False, str(error)
        return {"switch": switch.name, "ok": ok, "output": remove_secrets(output)}

    def run(self, patterns: list[str], command: str) -> list[dict]:
        """Run one show command on every switch that matches a name or pattern (dc1-*)."""
        command = check_command(command)
        known = sorted(self._inventory.switches(), key=lambda switch: switch.name)
        results = [
            {"switch": p, "ok": False, "output": "No switch matches this name"}
            for p in patterns if not any(fnmatchcase(s.name, p) for s in known)
        ]
        targets = [s for s in known if any(fnmatchcase(s.name, p) for p in patterns)]
        if not targets and not results:
            raise SwitchError("No switches given.")
        return results + list(self._pool.map(lambda s: self._run_one(s, command), targets))
