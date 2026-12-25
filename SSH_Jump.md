# SSH access to the lab switches

How to open an SSH session from `noc.example.net` to a switch in the AWS lab, with one command:

```bash
ssh clab-netops-dc1-spine1
```

## The lab

```
+----------------------------------------------------------------+
| Company network   192.0.2.0/24                                 |
|                                                                |
| +----------------------------------------------------------+   |
| | noc.example.net   192.0.2.10                             |   |
| | NOC console, ~/.ssh/config, both private keys            |   |
| +----------------------------------------------------------+   |
+----------------------------------------------------------------+
              |
              |  Internet
              |  login 1: ubuntu, key id_ed25519_aws
              v
+----------------------------------------------------------------+
| AWS default VPC   172.31.0.0/16                                |
| Server subnet     172.31.16.0/20                               |
|                                                                |
| +----------------------------------------------------------+   |
| | clab-aws, Ubuntu                                         |   |
| | public 203.0.113.10, private 172.31.16.10                |   |
| | bridge to the lab: 172.31.255.1                          |   |
| |                                                          |   |
| |         |  login 2: netops, key id_ed25519_noc           |   |
| |         v                                                |   |
| | +----------------------------------------------------+   |   |
| | | ContainerLab network   172.31.255.0/24             |   |   |
| | |                                                    |   |   |
| | | clab-netops-dc1-spine1   172.31.255.11             |   |   |
| | | clab-netops-...          (the other switches)      |   |   |
| | +----------------------------------------------------+   |   |
| +----------------------------------------------------------+   |
+----------------------------------------------------------------+
```

- **`noc.example.net`** is in the company network. It runs the NOC console, and it is where `~/.ssh/config`
  and both private keys are.
- **`clab-aws`** is an Ubuntu server in the default VPC in AWS. It is the only machine in the lab with a
  public address. `clab-aws` is a name in `~/.ssh/config`, not in DNS.
- **The switches** are containers on that server, in ContainerLab's own network. This network exists only
  inside the server, so `noc.example.net` cannot reach a switch directly.

SSH therefore goes through `clab-aws`. This is called a jump, and the `ProxyJump` setting does it for you.

## Setup

Put these two entries in `~/.ssh/config` on `noc.example.net`:

```
Host clab-aws
  HostName 203.0.113.10
  User ubuntu
  IdentityFile ~/.ssh/id_ed25519_aws

Host clab-netops-*
  User netops
  IdentityFile ~/.ssh/id_ed25519_noc
  IdentitiesOnly yes
  ProxyJump clab-aws
```

If the server gets a new public address, change only `HostName`.

## Use

Open a session, or run one command:

```bash
ssh clab-netops-dc1-spine1
ssh clab-netops-dc1-spine1 'show ip bgp summary'
```

To list the names of the switches and the other lab containers:

```bash
ssh clab-aws docker ps --format '{{.Names}}'
```

## How it works

1. SSH logs in to `clab-aws` as `ubuntu`.
2. `clab-aws` looks up the switch name and opens a connection to it. You need no DNS or `/etc/hosts` entry
   on `noc.example.net`.
3. Through that connection, SSH logs in to the switch as `netops`.

Both logins use keys on `noc.example.net`. The session to the switch is encrypted from end to end, and no
private key is needed on `clab-aws`.

The NOC console does not use the `clab-netops-*` entry. It logs in to `clab-aws` only (`SWITCH_HOST` in
`.env`) and runs the `show` commands there with `docker exec`.

## Without ProxyJump

For a tool that cannot use `~/.ssh/config`, forward a local port to the switch. Leave this running:

```bash
ssh -N -L 2201:clab-netops-dc1-spine1:22 clab-aws
```

Then connect to that port from another terminal on `noc.example.net`:

```bash
ssh -i ~/.ssh/id_ed25519_noc -p 2201 netops@127.0.0.1
```

Each switch needs its own local port.

## Problems

| Message | What to do |
|---|---|
| `ubuntu@...: Permission denied (publickey)` | Login 1 failed: check `IdentityFile` under `clab-aws` |
| `netops@...: Permission denied` | Login 2 failed: check the `id_ed25519_noc` key and the `netops` account on the switch |
| `Connection timed out` | Check `HostName`, that the server is running, and that its security group allows SSH from you |
| `stdio forwarding failed` | The switch name is wrong or the lab is not running: list the containers |

To see which login fails, add `-v` to the `ssh` command.
