"""Tests that need no switches, network or API key: python -m unittest discover -s noc_console/tests -t ."""

import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from noc_console.agent import build_agent, build_tools
from noc_console.config import switch_client_from_env
from noc_console.drivers import Switch
from noc_console.drivers.docker import DockerLab
from noc_console.drivers.eapi import EapiDriver
from noc_console.drivers.ssh import SshDriver
from noc_console.inventory import FileInventory
from noc_console.switches import SwitchClient, SwitchError, check_command, remove_secrets
from noc_console.web import create_noc_router


class FakeModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class FakeLab(DockerLab):
    """Two switches and a host; records the commands instead of running them."""

    def _docker(self, *args):
        if args[0] == "ps":
            return CompletedProcess(args, 0, "clab-netops-dc1-leaf1a arista/ceos:4\n"
                                    "clab-netops-dc2-leaf1a arista/ceos:4\nclab-netops-dc1-host1 alpine:3\n", "")
        self.calls = [*getattr(self, "calls", []), args]
        return CompletedProcess(args, 0, f"output of {args[-1]}", "")


def lab_client(lab=None):
    lab = lab or FakeLab()
    return SwitchClient(lab, {"docker": lab})


def call(name, **args):
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": "1", "type": "tool_call"}])


class CommandTest(unittest.TestCase):
    def test_refused(self):
        for command in ["", "show", "configure", "enable", "reload", "sh version", "bash id",
                        "show version\nreload", "show version\rreload", "show version; reload",
                        "show version > flash:x", "show version | tee flash:x", "show version | bash id",
                        "show version |", "show version `id`", "show tech-support", "show tec", "show version && id"]:
            with self.subTest(command), self.assertRaises(SwitchError):
                check_command(command)

    def test_allowed(self):
        for command in ["show version", " show ip bgp summary vrf all | exclude Estab ", "show vlan | json"]:
            self.assertEqual(check_command(command), command.strip())


class SecretTest(unittest.TestCase):
    LINES = """username admin privilege 15 role network-admin secret sha512 $6$abXYZZY/x
username bob secret 0 XYZZY
username bob ssh-key ssh-ed25519 XYZZY bob@host
enable password sha512 $6$abXYZZY
   neighbor 10.0.0.1 password 7 XYZZY
   ip ospf message-digest-key 1 md5 7 XYZZY
   ip ospf authentication-key 7 XYZZY
   isis authentication key 7 XYZZY
ntp authentication-key 1 md5 7 XYZZY
tacacs-server host 10.0.0.1 vrf MGMT key 7 XYZZY
radius-server key 8a XYZZY
snmp-server community XYZZY ro
snmp-server host 10.0.0.1 vrf MGMT version 2c XYZZY
snmp-server user u g v3 auth sha XYZZY priv aes XYZZY
snmp-server user u g v3 localized f5 auth sha XYZZY priv aes XYZZY
Community name: XYZZY
user: XYZZY       security model: v2c
   key 0abc 7 XYZZY fallback
   shared-key 7 XYZZY
   secret 1 7 XYZZY receive-lifetime infinite
   vrrp 1 peer authentication text XYZZY
   exec /usr/bin/TerminAttr -cvaddr=10.0.0.1:9910 -cvauth=key,XYZZY -taillogs
   url https://bob:XYZZY@10.0.0.1/x
Password: XYZZY""".splitlines()

    def test_removed(self):
        for line in self.LINES:
            with self.subTest(line):
                self.assertNotIn("XYZZY", remove_secrets(line))
                self.assertIn("<removed>", remove_secrets(line))

    def test_removed_from_json(self):
        data = {"cmds": {line: None for line in self.LINES}, "password": "XYZZY", "sshAuthorizedKey": "ssh-key XYZZY", "mtu": 9214}
        for indent in (None, 4):
            clean = remove_secrets(json.dumps(data, indent=indent))
            self.assertNotIn("XYZZY", clean)
        self.assertEqual(json.loads(clean)["mtu"], 9214)

    def test_private_key(self):
        self.assertEqual(remove_secrets("a\n-----BEGIN RSA PRIVATE KEY-----\nXYZZY\n-----END RSA PRIVATE KEY-----\nb"),
                         "a\n<removed>\nb")

    def test_other_text_kept(self):
        for line in ["   neighbor 10.0.0.1 send-community", "username bob privilege 15 nopassword",
                     "ip community-list A permit 65000:1", "   password minimum length 12",
                     "service routing protocols model multi-agent", "aaa authorization exec default local",
                     "  Community: 65000:1 Extended Community: Route-Target-AS:1:1"]:
            self.assertEqual(remove_secrets(line), line)

    def test_applied_to_switch_output(self):
        lab = FakeLab()
        lab._docker = lambda *args: CompletedProcess(args, 0, (
            "clab-netops-dc1-leaf1a arista/ceos:4\n" if args[0] == "ps" else "tacacs-server key 7 XYZZY\n"), "")
        self.assertEqual(lab_client(lab).run(["*"], "show running-config")[0]["output"], "tacacs-server key <removed>")


class SwitchTest(unittest.TestCase):
    def test_only_matching_switches(self):
        lab = FakeLab()
        results = lab_client(lab).run(["dc1-*", "dc9-*", "--help"], "show version")
        self.assertEqual([(r["switch"], r["ok"]) for r in results],
                         [("dc9-*", False), ("--help", False), ("dc1-leaf1a", True)])
        self.assertEqual(lab.calls, [("exec", "clab-netops-dc1-leaf1a", "Cli", "-p", "15", "-c", "show version")])

    def test_ssh_quotes_arguments(self):
        with patch("subprocess.run") as run:
            DockerLab("user@host")._docker("exec", "x", "$(id) 'a'")
        self.assertEqual(run.call_args.args[0][-2:], ["user@host", """docker exec x '$(id) '"'"'a'"'"''"""])

    def test_filtered_output_is_marked(self):
        run_show = build_tools(lab_client())[1]
        self.assertIn("filtered", run_show.invoke({"switches": ["*"], "command": "show vlan | include x"}))
        self.assertNotIn("filtered", run_show.invoke({"switches": ["*"], "command": "show vlan"}))


class DriverTest(unittest.TestCase):
    """The safety rules must hold for any driver, not only docker."""

    class Driver:
        def __init__(self):
            self.calls = []

        def run(self, switch, command):
            self.calls.append((switch.address, command))
            if switch.name == "b":
                raise SwitchError("login failed, password: XYZZY")
            return "tacacs-server key 7 XYZZY"

        def switches(self):
            return [Switch("b", "10.0.0.2", "new"), Switch("a", "10.0.0.1", "new"), Switch("c", "10.0.0.3", "other")]

    def setUp(self):
        self.driver = self.Driver()
        self.client = SwitchClient(self.driver, {"new": self.driver})

    def test_results(self):
        self.assertEqual(self.client.names(), ["a", "b", "c"])
        self.assertEqual(self.client.run(["*"], "show version"), [
            {"switch": "a", "ok": True, "output": "tacacs-server key <removed>"},
            {"switch": "b", "ok": False, "output": "login failed, password: <removed>"},
            {"switch": "c", "ok": False, "output": "Unknown driver: other"}])
        self.assertEqual(sorted(self.driver.calls), [("10.0.0.1", "show version"), ("10.0.0.2", "show version")])

    def test_refused_command_never_reaches_the_driver(self):
        with self.assertRaises(SwitchError):
            self.client.run(["*"], "reload")
        self.assertEqual(self.driver.calls, [])

    def test_docker_failures(self):
        lab = FakeLab()
        with patch.object(lab, "_docker", side_effect=TimeoutExpired("docker", 30)):
            with self.assertRaisesRegex(SwitchError, "No answer after 30 seconds"):
                lab.run(Switch("a", "x", "docker"), "show version")
            with self.assertRaisesRegex(SwitchError, "did not answer"):
                lab.switches()
        with patch.object(lab, "_docker", return_value=CompletedProcess([], 1, "% Invalid input", "")):
            with self.assertRaisesRegex(SwitchError, "% Invalid input"):
                lab.run(Switch("a", "x", "docker"), "show nothing")


class EapiTest(unittest.TestCase):
    SWITCH = Switch("a", "10.0.0.1:8443", "eapi")

    def run_with(self, handler):
        return EapiDriver("noc-ro", "unit-test-only", transport=httpx.MockTransport(handler)).run(self.SWITCH, "show version")

    def test_request_and_answer(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"result": [{"output": "EOS 4.36\n"}]})

        self.assertEqual(self.run_with(handler), "EOS 4.36")
        self.assertEqual(str(seen[0].url), "https://10.0.0.1:8443/command-api")
        self.assertTrue(seen[0].headers["Authorization"].startswith("Basic "))
        # Exactly the checked command: no "enable" or anything else.
        self.assertEqual(json.loads(seen[0].content)["params"], {"version": 1, "cmds": ["show version"], "format": "text"})

    def test_failures(self):
        def fail(error):
            def handler(request):
                raise error
            return handler

        eos_error = {"error": {"code": 1002, "message": "failed: invalid command", "data": [{"output": "% Invalid input\n"}]}}
        for handler, message in [
            (lambda r: httpx.Response(200, json=eos_error), "invalid command\n% Invalid input"),
            (lambda r: httpx.Response(401), "refused the login"),
            (lambda r: httpx.Response(302, headers={"Location": "https://evil.example/"}), "HTTP status 302"),
            (lambda r: httpx.Response(200, text="<html>"), "not eAPI"),
            (lambda r: httpx.Response(200, json=[]), "not eAPI"),
            (lambda r: httpx.Response(200, json={"result": []}), "not eAPI"),
            (fail(httpx.ReadTimeout("x")), "No answer from 10.0.0.1:8443"),
            (fail(httpx.ConnectError("refused")), "Cannot connect to 10.0.0.1:8443"),
            (fail(httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED]")), "not trusted"),
        ]:
            with self.subTest(message), self.assertRaises(SwitchError) as caught:
                self.run_with(handler)
            self.assertIn(message, str(caught.exception))
            self.assertNotIn("unit-test-only", str(caught.exception))


class SshTest(unittest.TestCase):
    def ssh(self, address="10.0.0.1", result=(0, "ok", ""), command="show version", **settings):
        """Run a command with a fake ssh; return the output and the arguments of ssh."""
        driver = SshDriver("noc-ro", Path("/keys/switch"), Path("/keys/known"), **settings)
        with patch("subprocess.run", return_value=CompletedProcess([], *result)) as run:
            output = driver.run(Switch("a", address, "ssh"), command)
        return output, run.call_args.args[0]

    def resolved(self, arguments):
        """What the real ssh makes of the arguments (it does not connect), without ~/.ssh/config."""
        text = subprocess.run(["ssh", "-G", "-F", "none", *arguments[1:]], capture_output=True, text=True, check=True).stdout
        return dict(line.split(" ", 1) for line in text.splitlines() if " " in line)

    def test_direct(self):
        output, arguments = self.ssh("10.0.0.1:2222")
        self.assertEqual(output, "ok")
        self.assertEqual(arguments[-3:], ["--", "10.0.0.1", "show version"])
        found = self.resolved(arguments)
        for name, value in {"hostname": "10.0.0.1", "port": "2222", "user": "noc-ro", "identityfile": "/keys/switch",
                            "stricthostkeychecking": "true", "userknownhostsfile": "/keys/known", "batchmode": "yes"}.items():
            self.assertEqual(found[name], value, name)
        self.assertNotIn("proxycommand", found)
        self.assertEqual(self.resolved(self.ssh("[2001:db8::1]:2222")[1])["hostname"], "2001:db8::1")

    def test_jump(self):
        _, arguments = self.ssh(jump="ubuntu@192.0.2.1:2200", jump_key_file=Path("/keys/my %h jump"), insecure=True)
        found = self.resolved(arguments)
        self.assertEqual(found["stricthostkeychecking"], "false")
        command = shlex.split(found["proxycommand"])
        self.assertEqual(command[:3], ["ssh", "-W", "[%h]:%p"])
        jump = self.resolved(["ssh", *(part.replace("%%", "%") for part in command[3:])])
        for name, value in {"hostname": "192.0.2.1", "port": "2200", "user": "ubuntu", "identityfile": "/keys/my %%h jump",
                            "stricthostkeychecking": "true", "userknownhostsfile": "/keys/known"}.items():
            self.assertEqual(jump[name], value, name)

    def test_jump_name_from_ssh_config(self):
        command = shlex.split(self.resolved(self.ssh(jump="clab-aws")[1])["proxycommand"])
        self.assertEqual(command[-2:], ["--", "clab-aws"])
        self.assertFalse({"-l", "-p"} & set(command))
        self.assertNotIn("IdentityFile", " ".join(command))

    def test_output(self):
        command = "show vlan | include x"
        self.assertEqual(self.ssh(command=command, result=(0, f"> {command}\nx1\n", ""))[0], "x1")

    def test_failures(self):
        changed = "@@@@\n@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @\nHost key for jump1 has changed and you\n"
        for result, message in [
            ((1, "\n> show version\n% Invalid input\n", ""), "^% Invalid input$"),
            ((255, "", "noc-ro@10.0.0.1: Permission denied (publickey)."), "connect to 10.0.0.1: noc-ro@.*denied"),
            ((255, "", changed), "jump1 does not have the identity"),
            ((255, "", "No ED25519 host key is known for [sw1]:2222 and you have requested strict checking."),
             r"\[sw1\]:2222 is not in the known hosts file"), ((255, "", ""), "no reason"),
        ]:
            with self.subTest(message), self.assertRaisesRegex(SwitchError, message) as caught:
                self.ssh(result=result)
            self.assertEqual(remove_secrets(str(caught.exception)), str(caught.exception))  # stays readable
        with self.assertRaisesRegex(SwitchError, "Invalid address"):
            self.ssh("-oProxyCommand=id")
        driver = SshDriver("noc-ro", Path("k"), Path("h"))
        for error, message in [(TimeoutExpired("ssh", 30), "No answer after 30"), (FileNotFoundError("ssh"), "Cannot start ssh")]:
            with patch("subprocess.run", side_effect=error), self.assertRaisesRegex(SwitchError, message):
                driver.run(Switch("a", "10.0.0.1", "ssh"), "show version")

    def test_second_try(self):
        """After a broken connection, but not after a refused login."""
        driver = SshDriver("noc-ro", Path("k"), Path("h"))
        for error, tries in [("Connection closed by UNKNOWN port 65535", 2), ("x: Permission denied (publickey).", 1)]:
            results = [CompletedProcess([], 255, "", error), CompletedProcess([], 0, "ok", "")]
            with self.subTest(error), patch("subprocess.run", side_effect=results) as run:
                try:
                    self.assertEqual(driver.run(Switch("a", "10.0.0.1", "ssh"), "show version"), "ok")
                except SwitchError as refused:
                    self.assertIn("Permission denied", str(refused))
                self.assertEqual(run.call_count, tries)
        self.assertIn("ControlMaster=auto", run.call_args_list[0].args[0])

    def test_wrong_settings(self):
        for settings in [{"jump": "-oProxyCommand=id"}, {"jump": "a b"}, {"jump": "a,b"}, {"jump": "-x@host"}]:
            with self.subTest(settings), self.assertRaisesRegex(ValueError, "SSH_JUMP"):
                self.ssh(**settings)
        with self.assertRaisesRegex(ValueError, "SSH_USER"):
            SshDriver("-x", Path("k"), Path("h"))


class InventoryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "inventory.yaml"

    def read(self, text):
        self.path.write_text(text)
        return FileInventory(self.path).switches()

    def test_example_file(self):
        self.assertEqual(FileInventory(Path(__file__).parent.parent / "inventory.example.yaml").switches(), [
            Switch("dc1-spine1", "192.0.2.11", "eapi"), Switch("dc1-leaf1a", "dc1-leaf1a.example.net", "eapi"),
            Switch("dc2-spine1", "192.0.2.21:8443", "eapi"), Switch("dc3-spine1", "192.0.2.31", "ssh"),
            Switch("lab-leaf1a", "clab-netops-dc1-leaf1a", "docker")])

    def test_mistakes(self):
        row = "switches:\n  - {name: %s, address: %s}\n"
        for text, message in [
            ("", "list called"), ("switches: []", "list called"), ("switches: [", "Cannot read"),
            ("switches: [a]", "give name"), ("switches: [{name: a}]", "give name"),
            ("switches: [{name: a, address: b, password: c}]", "give name"),
            (row % ("a b", "x"), "invalid name"), (row % ("'*'", "x"), "invalid name"),
            (row % ("a", "x/path"), "invalid address"), (row % ("a", "'user@x'"), "invalid address"),
            (row % ("a", "'-x'"), "invalid address"),
            (row % ("a", "x") + "  - {name: a, address: y}\n", "twice"),
        ]:
            with self.subTest(text), self.assertRaisesRegex(SwitchError, message):
                self.read(text)
        with self.assertRaisesRegex(SwitchError, "Cannot read"):
            FileInventory(self.path.with_name("missing.yaml")).switches()

    def test_ssh_settings(self):
        self.path.write_text("switches: [{name: a, address: 10.0.0.1, driver: ssh}]")
        key = self.path.with_name("key")
        key.touch()
        good = {"SWITCH_INVENTORY": str(self.path), "SSH_USER": "noc-ro", "SSH_KEY_FILE": str(key), "SSH_KNOWN_HOSTS": str(key)}
        for extra in [{}, {"SSH_JUMP": "clab-aws"}, {"SSH_JUMP": "ubuntu@192.0.2.1", "SSH_JUMP_KEY_FILE": str(key)}]:
            with self.subTest(extra), patch.dict(os.environ, good | extra, clear=True):
                self.assertEqual(switch_client_from_env().names(), ["a"])
        with patch("builtins.print") as printed, patch.dict(os.environ, good | {"SSH_INSECURE": "true"}, clear=True):
            switch_client_from_env()
            self.assertIn("WARNING", printed.call_args.args[0])
        for wrong, message in [
            ({"SSH_USER": ""}, "Set SSH_USER"), ({"SSH_KEY_FILE": ""}, "Set SSH_USER"),
            ({"SSH_KEY_FILE": "missing"}, "Cannot read SSH_KEY_FILE"), ({"SSH_KNOWN_HOSTS": "missing"}, "SSH_KNOWN_HOSTS"),
            ({"SSH_JUMP": "x", "SSH_JUMP_KEY_FILE": "missing"}, "SSH_JUMP_KEY_FILE"), ({"SSH_INSECURE": "1"}, "SSH_INSECURE"),
        ]:
            with self.subTest(wrong), patch.dict(os.environ, good | wrong, clear=True):
                with self.assertRaisesRegex(ValueError, message):
                    switch_client_from_env()

    def test_settings(self):
        self.path.write_text("switches: [{name: a, address: 10.0.0.1}]")
        login = {"EAPI_USER": "noc-ro", "EAPI_PASSWORD": "unit-test-only"}
        settings = {"SWITCH_INVENTORY": str(self.path)}
        with patch.dict(os.environ, settings | login, clear=True):
            self.assertEqual(switch_client_from_env().names(), ["a"])
        with patch("builtins.print") as printed, patch.dict(
                os.environ, settings | login | {"EAPI_INSECURE": "true"}, clear=True):
            switch_client_from_env()
            self.assertIn("WARNING", printed.call_args.args[0])
        for wrong, message in [({}, "Set EAPI_USER"), (login | {"EAPI_CA_FILE": "missing.pem"}, "EAPI_CA_FILE"),
                               (login | {"EAPI_INSECURE": "yes"}, "EAPI_INSECURE")]:
            with self.subTest(message), patch.dict(os.environ, settings | wrong, clear=True):
                with self.assertRaisesRegex(ValueError, message):
                    switch_client_from_env()
        self.path.write_text("switches: [{name: a, address: 10.0.0.1, driver: telnet}]")
        with patch.dict(os.environ, settings | login, clear=True), self.assertRaisesRegex(ValueError, "telnet"):
            switch_client_from_env()


class WebTest(unittest.TestCase):
    THREAD = "0123456789abcdef"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.audit = Path(folder.name) / "audit.jsonl"
        env = patch.dict(os.environ, {"NOC_USER": "noc", "NOC_PASSWORD": "unit-test-only", "LANGSMITH_TRACING": "false"})
        env.start()
        self.addCleanup(env.stop)

    def web(self, *replies):
        switches = lab_client()
        app = FastAPI()
        app.include_router(create_noc_router(
            switches, build_agent(switches, FakeModel(messages=iter(replies))), audit_file=self.audit))
        return TestClient(app, headers={"Authorization": "Basic bm9jOnVuaXQtdGVzdC1vbmx5"})

    def ask(self, web, **extra):
        response = web.post("/noc/api/chat", json={"thread": self.THREAD, "message": "hi", **extra})
        self.assertEqual(response.status_code, 200, response.text)
        return [json.loads(line[6:]) for line in response.text.split("\n\n") if line]

    def test_login_required_everywhere(self):
        web = self.web()
        del web.headers["Authorization"]
        for method, path in [("GET", ""), ("GET", "api/info"), ("GET", "api/switches"),
                             ("POST", "api/run"), ("POST", "api/chat")]:
            self.assertEqual(web.request(method, "/noc/" + path, json={}).status_code, 401, path)
        self.assertEqual(web.get("/noc/", auth=("noc", "wrong")).status_code, 401)
        with patch.dict(os.environ, {"NOC_PASSWORD": ""}):
            self.assertEqual(web.get("/noc/", auth=("noc", "")).status_code, 401)

    def test_other_sites_refused(self):
        body = {"switches": ["*"], "command": "show version"}
        for origin, status in [("https://evil.example", 403), ("null", 403), ("http://testserver", 200)]:
            self.assertEqual(self.web().post("/noc/api/run", json=body, headers={"Origin": origin}).status_code, status)

    def test_run(self):
        web = self.web()
        results = web.post("/noc/api/run", json={"switches": ["dc2-leaf1a"], "command": "show vlan"}).json()["results"]
        self.assertEqual(results, [{"switch": "dc2-leaf1a", "ok": True, "output": "output of show vlan"}])
        self.assertEqual(web.post("/noc/api/run", json={"switches": ["*"], "command": "reload"}).status_code, 400)
        self.assertEqual(web.post("/noc/api/run", json={"switches": ["a;b"], "command": "show vlan"}).status_code, 422)

    def test_chat_events_and_audit(self):
        web = self.web(call("run_show", switches=["dc1-*"], command="show vlan"), AIMessage("All good"))
        events = self.ask(web, switches=["dc1-leaf1a"])
        self.assertEqual([e["type"] for e in events], ["tool_call", "tool_result", "final"])
        self.assertIn("output of show vlan", events[1]["content"])
        self.assertEqual(events[2]["text"], "All good")
        entries = [json.loads(line) for line in self.audit.read_text().splitlines()]
        self.assertEqual([(e["user"], e["kind"]) for e in entries], [("noc", "question"), ("noc", "agent")])

    def test_conversation_usable_after_error(self):
        web = self.web(call("run_show", switches=["dc1-*"], command="show vlan"))  # then the model fails
        with self.assertLogs("noc_console", "ERROR"):
            self.assertEqual(self.ask(web)[-1]["type"], "error")
        with self.assertLogs("noc_console", "ERROR"):  # not refused as "still working"
            self.assertEqual(self.ask(web)[-1]["type"], "error")


if __name__ == "__main__":
    unittest.main()
