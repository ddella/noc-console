"""Arista switches, reached with eAPI over HTTPS."""

import ssl

import httpx

from . import TIMEOUT, Switch, SwitchError


class EapiDriver:
    def __init__(self, user: str, password: str, ca_file: str = "", insecure: bool = False, transport=None):
        """ca_file: CA that signed the switch certificates. Empty = the public CAs.

        insecure: accept any certificate. Then anyone who can pose as a switch gets the password.
        """
        if insecure:
            verify = False
        else:
            verify = ssl.create_default_context(cafile=ca_file) if ca_file else True
        self._http = httpx.Client(
            auth=httpx.BasicAuth(user, password),
            verify=verify,
            timeout=httpx.Timeout(TIMEOUT, connect=10),
            trust_env=False,  # never send switch traffic to the proxy used for the internet
            transport=transport,
        )

    def run(self, switch: Switch, command: str) -> str:
        # Only this command is sent, never "enable", so it runs with the login's own rights.
        request = {
            "jsonrpc": "2.0", "id": "noc", "method": "runCmds",
            "params": {"version": 1, "cmds": [command], "format": "text"},
        }
        try:
            response = self._http.post(f"https://{switch.address}/command-api", json=request)
        except httpx.TimeoutException:
            raise SwitchError(f"No answer from {switch.address} in time") from None
        except httpx.HTTPError as error:
            if "CERTIFICATE_VERIFY_FAILED" in str(error):
                raise SwitchError(f"The certificate of {switch.address} is not trusted: {error}") from None
            raise SwitchError(f"Cannot connect to {switch.address}: {error}") from None
        if response.status_code == 401:
            raise SwitchError("The switch refused the login. Check EAPI_USER and EAPI_PASSWORD.")
        if response.status_code != 200:
            raise SwitchError(f"The switch answered with HTTP status {response.status_code}")
        try:
            reply = response.json()
            if "error" in reply:
                details = [d["output"] for d in reply["error"].get("data") or [] if d.get("output")]
                raise SwitchError("\n".join([reply["error"]["message"], *details]).strip())
            return reply["result"][0]["output"].strip()
        except (ValueError, LookupError, TypeError, AttributeError):
            raise SwitchError("The switch sent an answer that is not eAPI") from None
