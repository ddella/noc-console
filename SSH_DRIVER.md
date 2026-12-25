# Connect the NOC console to switches with SSH

With the SSH driver, the console logs in to each Arista switch with a username and a private key, and runs
`show` commands there. It connects directly, or through a jump host (bastion).

```
Direct:      NOC console ------------------------> switch
Jump host:   NOC console -------> jump host -----> switch
```

You need the `ssh` program on the machine that runs the console, and a list of switches. Run all commands below
as **the account that runs the console**, because that account's `~/.ssh` is used.

## 1. Create an account on the switches

Create an account for the console only, and add its public key. To make a key pair without a passphrase:

```bash
ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519_noc -C noc-console
```

Example for EOS, with an account that may only run `show` commands:

```
role noc-show
   10 permit command show .*
   20 deny command .*
!
username noc-ro privilege 15 role noc-show nopassword
username noc-ro ssh-key ssh-ed25519 AAAA... noc-console
!
aaa authorization exec default local
aaa authorization commands all default local
```

The role has no effect without the last line. That line applies to **every** user, so check your other accounts
and your TACACS+ setup first. Then test that the switch itself refuses changes: `ssh` to it with the new account
and type `configure`.

The console never sends `enable`. `show running-config` needs privilege 15; most other commands do not.

## 2. List the switches

Copy `noc_console/inventory.example.yaml` to `inventory.yaml`, next to `.env`, and give each switch `driver: ssh`:

```yaml
switches:
  - {name: dc1-spine1, address: 192.0.2.11, driver: ssh}
  - {name: dc1-leaf1a, address: dc1-leaf1a.example.net, driver: ssh}
  - {name: dc2-spine1, address: "192.0.2.21:2222", driver: ssh}   # another port than 22
```

With a jump host, `address` is what **the jump host** uses to reach the switch.

You can mix drivers in one file. Later changes to it work without a restart: click **Refresh list**.

## 3. Add the settings to `.env`

**Direct access:**

```
SWITCH_INVENTORY=inventory.yaml
SSH_USER=noc-ro
SSH_KEY_FILE=~/.ssh/id_ed25519_noc
```

**Through a jump host,** add its address and its key too:

```
SSH_JUMP=noc@bastion.example.net
SSH_JUMP_KEY_FILE=~/.ssh/id_ed25519_bastion
```

| Setting | Meaning | If empty |
|---|---|---|
| `SSH_USER` | Username on the switches | Required |
| `SSH_KEY_FILE` | Private key for that user | Required |
| `SSH_JUMP` | Jump host: `user@host`, `user@host:port`, or a name from `~/.ssh/config` | Direct connection |
| `SSH_JUMP_KEY_FILE` | Private key for the jump host | What `~/.ssh/config` says |
| `SSH_KNOWN_HOSTS` | File with the known host keys | `~/.ssh/known_hosts` |
| `SSH_INSECURE` | `true` = accept any switch host key. Only for a lab | `false` |

All switches use the same username, key and jump host.

## 4. Save the host keys

A host key proves that you reached the right machine. The console only connects to machines whose key is in the
known hosts file. Connect once to each, compare the fingerprint, and answer `yes`:

```bash
# the jump host, if you have one: use the exact host or name in SSH_JUMP
ssh -o StrictHostKeyChecking=ask -o UserKnownHostsFile=~/.ssh/known_hosts \
    -i ~/.ssh/id_ed25519_bastion noc@bastion.example.net true

# each switch: use the exact address in inventory.yaml. Leave out -J for direct access.
ssh -o StrictHostKeyChecking=ask -o UserKnownHostsFile=~/.ssh/known_hosts \
    -i ~/.ssh/id_ed25519_noc -J noc@bastion.example.net noc-ro@192.0.2.11 'show version'
```

`-J` takes the key of the jump host from `~/.ssh/config` or from your SSH agent, not from `-i`.

In a lab where the switches get new keys all the time, set `SSH_INSECURE=true` instead. The jump host is always
checked, also then.

## 5. Start and test

Restart the console, because `.env` is only read at the start:

```bash
.venv/bin/python -m noc_console
```

Open the page, choose **Run a command**, select one switch and run `show version`.

## Example: a ContainerLab server as jump host

The lab in [SSH_Jump.md](SSH_Jump.md) has its switches behind the server `clab-aws`, which has an entry in
`~/.ssh/config`. The key of that server comes from there.

1. Make the inventory from the running containers, in the folder that contains `.env`:

   ```bash
   (echo "switches:"
    ssh clab-aws docker ps --format "'{{.Names}} {{.Image}}'" | sort |
      sed -n 's|^clab-netops-\([^ ]*\) .*/ceos:.*|  - {name: \1, address: clab-netops-\1, driver: ssh}|p'
   ) > inventory.yaml
   ```

2. Add to `.env`:

   ```
   SWITCH_INVENTORY=inventory.yaml
   SSH_USER=netops
   SSH_KEY_FILE=~/.ssh/id_ed25519_noc
   SSH_JUMP=clab-aws
   SSH_INSECURE=true
   ```

3. Save the host key of the server, then restart the console:

   ```bash
   ssh -o StrictHostKeyChecking=ask -o UserKnownHostsFile=~/.ssh/known_hosts clab-aws true
   ```

   Do this again when the server gets a new IP address.

To go back to `docker exec`, empty `SWITCH_INVENTORY` and restart.

## Good to know

- **Speed:** the first command on a switch includes the login. The connection then stays open for a minute after
  the last command, so the next commands are much faster. You see it as an open session on the switch.
- **`~/.ssh/config` is used too.** The settings in `.env` win, but if an entry there matches a switch, its keys are
  also tried. If `SSH_JUMP` is empty, its `ProxyJump` is used.
- **Keys with a passphrase** only work through an SSH agent that the console can reach. Passwords are not supported.
- **Several jump hosts in a row:** give the last one an entry with `ProxyJump` in `~/.ssh/config`, and use its name
  in `SSH_JUMP`.

## Problems

| Message | What to do |
|---|---|
| `Set SSH_USER and SSH_KEY_FILE in .env` | A switch in the inventory has `driver: ssh`, but one of these is empty |
| `Cannot read SSH_KEY_FILE` | The file does not exist, or the account that runs the console may not read it |
| `<user>@<host>: Permission denied` | That host refused the login: check the username, the key, and the account there. The host tells you if it is the jump host or the switch |
| `... is not in the known hosts file` | Do step 4 for that host |
| `... does not have the identity that is in the known hosts file` | The switch was replaced or reinstalled, or another machine answers at its address. Find out which. Then run `ssh-keygen -R <host>` and do step 4 again |
| `stdio forwarding failed` | The jump host cannot reach the switch: check `address` and the firewall between them |
| `Connection timed out` | Check the address, and that a firewall allows SSH from the console |
| `% Invalid input` or `% Authorization denied` | The login works, but the switch refused the command: check the command and the role |

To see every step of a connection, run the `ssh` command from step 4 with `-v`.
