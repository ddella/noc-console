# NOC console

A web page where your network operations center can query the switches. It is read-only.

- **Ask:** type a question in plain English. The AI agent runs the `show` commands it needs and
  explains the result. Every command is listed; click one to see the raw output.
- **Run a command:** run one `show` command on many switches at once. This uses no AI and costs nothing.
  **Copy** puts one switch's output on the clipboard, and **Copy all** puts every switch's output there.

## Run with Docker

The image works on amd64 and arm64. Build it in this folder, or use the one from your GitLab or GitHub registry:

```bash
docker build -t noc-console .
```

1. Copy `.env.example` to `.env` and fill it in. Do not put quotes around the values. Use
   `SWITCH_INVENTORY=config/inventory.yaml` if you have an inventory, and put that file in a folder `config`.
2. Start the console:

   ```bash
   mkdir -p config
   docker run -d --name noc-console --restart unless-stopped \
     --env-file .env \
     -p 127.0.0.1:8810:8810 \
     -v ~/.ssh:/home/noc/.ssh:ro \
     -v ./config:/app/config:ro \
     -v noc-data:/app/noc_console/data \
     <image>
   ```

### Image name
> 😺 GitHub image: `ghcr.io/ddella/noc-console:latest`
> 🦊 GitLab image: `registry.gitlab.com/ddella/noc-console:latest`

3. Open http://127.0.0.1:8810/noc/. If it does not start, look at `docker logs noc-console`.

- **SSH keys:** `~/.ssh` in `.env` means the folder that you mount above. To share less, mount a folder with only
  the keys, `known_hosts` and `config` that the console needs. The files must belong to user ID 1000, because ssh
  refuses keys of someone else. For another ID, build the image with `--build-arg UID=$(id -u)`.
- **For the whole NOC, use HTTPS:** put the certificate and key in `config`, change `-p` to `8810:8810`, and add this
  after the image name: `--host 0.0.0.0 --certfile config/noc.crt --keyfile config/noc.key`.
- **The audit log** is in the volume `noc-data`. Conversations are lost when the container restarts.
- **After a change in `.env`,** remove the container (`docker rm -f noc-console`) and start it again with step 2.
  A restart does not read `.env` again.
- `SWITCH_HOST` must be set to use the Containerlab switches: the container cannot use the docker of its own host.

### Build it in GitLab or GitHub

Both pipelines run the tests, build for amd64 and arm64, and publish `<year>.<month>.<number>` and `latest`.
You start them by hand:

- **GitLab:** Build > Pipelines > New pipeline. It uses `.gitlab-ci.yml` and `.gitlab/ci/noc-console.yml`.
- **GitHub:** Actions > Build NOC console container > Run workflow. It uses
  `.github/workflows/container_build_native.yml`.

## Install without Docker

You need Python 3.11 or later, an OpenRouter API key, and SSH access to the server that runs Containerlab.

The folder with the code must be called `noc_console`, also if the repository has another name.

1. Go to the folder that **contains** `noc_console/` and install the packages:

   ```bash
   cd ~/projects
   .venv/bin/python -m pip install -r noc_console/requirements.txt
   ```

   If there is no `.venv` yet, create it first with `python3 -m venv .venv`.

2. Create a password for the web page:

   ```bash
   openssl rand -base64 24
   ```

3. Add these lines to the `.env` file in the same folder. `noc_console/.env.example` lists every setting.

   ```
   NOC_USER=noc
   NOC_PASSWORD=<the password from step 2>
   ```

   `SWITCH_HOST`, `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` must be there too.

4. Check that the account that will run the console can reach the lab server without a password prompt.
   Use the address in `SWITCH_HOST`:

   ```bash
   ssh -o BatchMode=yes ubuntu@192.0.2.1 docker ps
   ```

To open an SSH session to a lab switch yourself, see [SSH access to the lab switches](SSH_Jump.md).

## Use real switches (SSH)

The console can log in to the switches with SSH, directly or through a jump host. See
[Connect the NOC console to switches with SSH](SSH_DRIVER.md).

## Use real switches (eAPI)

Without this step, the console uses the Containerlab switches on `SWITCH_HOST`.

1. On each switch, enable eAPI (`management api http-commands`, `no shutdown`, in the management VRF), and
   create an account for the console that may only run the `show` commands you need. Limit it on the switch or
   in TACACS+, so that the switch refuses everything else, whatever the console sends. `show running-config`
   needs privilege 15, so give that account a role that denies the rest. Test the role, with a filter such as
   `| include` too: some roles deny those.
2. Copy `noc_console/inventory.example.yaml` to `inventory.yaml`, next to `.env`, and list your switches.
   Later changes to this file work without a restart. Click **Refresh list** to see them.
3. Add to `.env`:

   ```
   SWITCH_INVENTORY=inventory.yaml
   EAPI_USER=<account>
   EAPI_PASSWORD=<password>
   EAPI_CA_FILE=<file with the CA that signed the switch certificates>
   ```

The address in the inventory must match the switch's certificate. New switches have a self-signed certificate,
which is refused. `EAPI_INSECURE=true` accepts it, but then anyone who can pose as a switch gets the password,
so use that only in a lab.

The console connects to the switches directly, never through a proxy from `HTTPS_PROXY`. **Ask** also needs
internet access to OpenRouter; **Run a command** does not.

If your switch names do not look like `dc1-leaf1a`, also change the line about names in `SYSTEM_PROMPT` in
`agent.py`.

## Start

Only for you, on this machine:

```bash
.venv/bin/python -m noc_console
```

Open http://127.0.0.1:8810/noc/ and log in. From another computer, use an SSH tunnel and open the same address:

```bash
ssh -L 8810:127.0.0.1:8810 noc.example.net
```

For the whole NOC, use HTTPS. Without it, the password and all answers cross the network unencrypted.
Either give the console a certificate:

```bash
.venv/bin/python -m noc_console --host 0.0.0.0 --certfile noc.crt --keyfile noc.key
```

or leave it on 127.0.0.1 and put your existing HTTPS reverse proxy in front of it. The proxy must keep the
original `Host` header and must not buffer responses.

Do not expose the console to the internet. Limit the port to the NOC network with your firewall.

### Start it automatically

Create `/etc/systemd/system/noc-console.service`, then run `sudo systemctl enable --now noc-console`:

```ini
[Unit]
Description=NOC console
After=network-online.target
Wants=network-online.target

[Service]
User=noc
WorkingDirectory=/opt/noc
ExecStart=/opt/noc/.venv/bin/python -m noc_console
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

The SSH key must work without a passphrase, because nobody is there to type it.

## Use

1. Select switches on the left, or none to include them all. The boxes next to DC1, DC2 and DC3 select a whole data center.
2. In **Ask**, type a question or click one of the common checks. Follow-up questions work.
3. **Copy** under an answer puts it on the clipboard as Markdown text, without the commands and their output.
4. **New conversation** starts over. Do this when you change subject: long conversations cost more.

Examples:

- Are any BGP sessions down, in any VRF?
- Compare the VLANs on the selected switches in a table.
- Which switch has learned MAC address 00:1c:73:01:00:06, and on which port?

The AI can be wrong. Before you act on an answer, open the commands and check the raw output, and
name the VRF or data center you care about.

## What it can and cannot do

- Only `show` commands are accepted, including `show running-config`. They run in EOS privileged mode
  (`-p 15`), so the check in `check_command()` is what prevents changes, not the switch. With real switches,
  use a read-only account as well.
- Passwords, keys and SNMP communities are replaced with `<removed>` before the output reaches the page or
  the AI (`remove_secrets()` in `switches.py`). It recognizes known EOS formats, so check it when you start
  using a new feature that has a secret. It does not recognize secrets in free text, such as a description or
  a banner. Filters run on the switch before this, so someone with the login could still test guesses of a
  secret with `| include`.
- At most 4 switches are queried at the same time, for all users together. Each has 30 seconds to answer.
- Conversations are kept in memory and are lost when the console restarts.
- Everyone shares one login.

**Privacy:** questions and switch output go to OpenRouter and the model provider, and to LangSmith if
`LANGSMITH_TRACING=true`. **Run a command** sends nothing to them.

**Audit log:** every question and command is added to `noc_console/data/audit.jsonl` with the time and the
client address. Behind a proxy on another machine, that is the proxy's address. The file is never trimmed.

## Problems

| Message | What to do |
|---|---|
| `Set NOC_PASSWORD ...` at start | Install steps 2 and 3 |
| `Cannot list the switches: ... Permission denied` | Install step 4, as the user that runs the console |
| `The lab server did not answer` | Check that the server is running and `SWITCH_HOST` is right |
| `The certificate of ... is not trusted` | Set `EAPI_CA_FILE`, and use an address that is in the certificate |
| `The switch refused the login` | Check `EAPI_USER` and `EAPI_PASSWORD`, and the account on the switch |
| Other SSH messages | See the table in [SSH_DRIVER.md](SSH_DRIVER.md#problems) |
| `Request from another site refused` | The proxy changes the `Host` header; make it keep the original |
| `... The conversation was reset` | The model failed or took too long. Ask again, or select fewer switches |

## Files

| File | Purpose |
|---|---|
| `switches.py` | The command filter, the removal of secrets and the parallel limit, for every driver |
| `drivers/__init__.py` | What a driver and an inventory must provide |
| `drivers/eapi.py` | The driver for real Arista switches with eAPI |
| `drivers/ssh.py` | The driver for real Arista switches with SSH. See [SSH_DRIVER.md](SSH_DRIVER.md) |
| `drivers/docker.py` | The driver for the Containerlab switches |
| `inventory.py`, `inventory.example.yaml` | The list of switches |
| `config.py` | Chooses the inventory and drivers from `.env` |
| `agent.py` | The LangChain agent: prompt and tools |
| `web.py` | Login, API and audit log, as a FastAPI router |
| `static/index.html` | The page. No external scripts or fonts |
| `__main__.py` | Starts the console on its own |
| `Dockerfile`, `.dockerignore` | The container image |
| `LICENSE` | MIT license |
| `tests/` | Tests that need no switches, network or API key |

Run the tests with:

```bash
.venv/bin/python -m unittest discover -s noc_console/tests -t .
```

## License and credits

Created by Daniel Della-Noce. [MIT license](LICENSE): you may use, change and share this project, also commercially, as long
as you keep the copyright notice.

Built with [LangChain](https://www.langchain.com/), [FastAPI](https://fastapi.tiangolo.com/) and
[OpenRouter](https://openrouter.ai/).
