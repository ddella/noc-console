# NOC console on AWS

Run the NOC console container on the AWS server that also runs Containerlab. The console joins the lab network
and logs in to the switches directly with the [SSH driver](SSH_DRIVER.md), without a jump host.

There are two ways to open the page:

| | Who can connect | You need |
|---|---|---|
| [Container on 0.0.0.0](#container-on-0000) | Any computer that the AWS security group allows | A security group rule for TCP/8810 |
| [Container on 127.0.0.1](#container-on-127001) | Only people who can log in to the server with SSH | An SSH tunnel |

127.0.0.1 is the safer choice. Use 0.0.0.0 if people without SSH access to the server need the page.

## Images

Both are the same console, for amd64 and arm64:

- `ghcr.io/ddella/noc-console:latest`
- `registry.gitlab.com/ddella/noc-console:latest`

## Prepare the server

Do this once, on the AWS server. The folder `~/netops-lab/config` holds the settings; you can use another one.

1. Create the `.env` file from [.env.example](.env.example), if you do not have one yet. Fill in `NOC_PASSWORD`,
   `OPENROUTER_API_KEY` and `OPENROUTER_MODEL`. To make a password: `openssl rand -base64 24`.

2. Make the list of switches from the running containers:

   ```bash
   cd ~/netops-lab/config
   mkdir -p config
   sudo chown "$USER": config     # in case Docker created this folder as root

   (echo "switches:"
    docker ps --format '{{.Names}} {{.Image}}' | sort |
      sed -n 's|^clab-netops-\([^ ]*\) .*/ceos:.*|  - {name: \1, address: clab-netops-\1, driver: ssh}|p'
   ) > config/inventory.yaml
   ```

3. Add the SSH settings to `.env`. The first command removes the old values, so you can run this again:

   ```bash
   sed -i -E '/^(SWITCH_HOST|SWITCH_INVENTORY|SSH_USER|SSH_KEY_FILE|SSH_JUMP|SSH_INSECURE)=/d' .env
   cat >> .env <<'END'
   SWITCH_INVENTORY=config/inventory.yaml
   SSH_USER=netops
   SSH_KEY_FILE=~/.ssh/id_ed25519_ai_ops
   SSH_INSECURE=true
   END
   chmod 600 .env
   ```

   `SSH_INSECURE=true` skips the check of the switch host keys. Use it only in a lab.

The private key must be in `~/.ssh` on the server and belong to user ID 1000, which is `ubuntu` on an AWS Ubuntu server.

## Container on 0.0.0.0

The container listens on all addresses of the server. The security group decides who can reach it.

### 1. Create the security group

Allow only your own public address, never `0.0.0.0/0`. To find it, open https://checkip.amazonaws.com on the
computer with the browser.

**In the AWS console:**

1. Go to **EC2 > Security Groups > Create security group**. Name it `noc-console` and choose the VPC of the server.
2. Add an inbound rule: type **Custom TCP**, port **8810**, source `<your public IP>/32`. Create the group.
3. Go to **EC2 > Instances**, select the server, then **Actions > Security > Change security groups**. Add
   `noc-console`, **keep the groups that are already there**, and save.

**Or with the AWS CLI,** on a computer that is logged in to your AWS account:

```bash
SERVER_IP=<public IP of the server>
MY_IP=<your public IP>

read -r INSTANCE VPC <<< "$(aws ec2 describe-instances --filters "Name=ip-address,Values=$SERVER_IP" \
  --query 'Reservations[0].Instances[0].[InstanceId,VpcId]' --output text)"
CURRENT=$(aws ec2 describe-instances --instance-ids "$INSTANCE" \
  --query 'Reservations[0].Instances[0].SecurityGroups[].GroupId' --output text)

SG=$(aws ec2 create-security-group --group-name noc-console --vpc-id "$VPC" \
  --description "NOC console TCP 8810" --query GroupId --output text)
aws ec2 authorize-security-group-ingress --group-id "$SG" --protocol tcp --port 8810 --cidr "$MY_IP/32"

# This replaces the whole list, so it includes the current groups ($CURRENT without quotes)
aws ec2 modify-instance-attribute --instance-id "$INSTANCE" --groups $CURRENT "$SG"
```

If your public address changes, change the source of the rule.

### 2. Create a certificate

Without HTTPS, the password and all answers cross the internet unencrypted. On the server, in
`~/netops-lab/config`:

```bash
openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj "/CN=noc-console" \
  -addext "subjectAltName=IP:<public IP of the server>" \
  -keyout config/noc.key -out config/noc.crt
```

The browser warns about this certificate, because you signed it yourself. With a domain name, use a certificate
from a public CA instead.

### 3. Start the container

```bash
IMAGE=ghcr.io/ddella/noc-console:latest     # or registry.gitlab.com/ddella/noc-console:latest

docker pull "$IMAGE"
docker rm -f noc-console
docker run -d --name noc-console --restart unless-stopped \
  --network avd-mgmt --ip 172.31.255.250 \
  --env-file .env \
  -p 0.0.0.0:8810:8810 \
  -v ~/.ssh:/home/noc/.ssh:ro \
  -v ./config:/app/config:ro \
  -v noc-data:/app/noc_console/data \
  "$IMAGE" --host 0.0.0.0 --certfile config/noc.crt --keyfile config/noc.key
```

Open `https://<public IP of the server>:8810/noc/`.

To use plain HTTP for a short test, remove everything after `"$IMAGE"` and open `http://` instead. Change
`NOC_PASSWORD` afterwards.

## Container on 127.0.0.1

The container listens only on the server itself. No security group rule is needed: if you made one for
TCP/8810, remove it.

1. On the server, in `~/netops-lab/config`, start the container:

   ```bash
   IMAGE=ghcr.io/ddella/noc-console:latest     # or registry.gitlab.com/ddella/noc-console:latest

   docker pull "$IMAGE"
   docker rm -f noc-console
   docker run -d --name noc-console --restart unless-stopped \
     --network avd-mgmt --ip 172.31.255.250 \
     --env-file .env \
     -p 127.0.0.1:8810:8810 \
     -v ~/.ssh:/home/noc/.ssh:ro \
     -v ./config:/app/config:ro \
     -v noc-data:/app/noc_console/data \
     "$IMAGE"
   ```

2. On the computer with the browser, open an SSH tunnel and leave it running:

   ```bash
   ssh -N -L 8810:127.0.0.1:8810 ubuntu@<public IP of the server>
   ```

3. Open http://127.0.0.1:8810/noc/ on that computer. SSH encrypts the traffic, so HTTPS is not needed.

If port 8810 is already in use on your computer, use `-L 8811:127.0.0.1:8810` and open port 8811.

## Good to know

- **Network:** `--network avd-mgmt` puts the console on the lab network, where Docker resolves the switch names.
  `172.31.255.250` must be an address that no lab container uses. Change both if your lab is different.
- **Before you destroy the lab,** remove the console: `docker rm -f noc-console`. Start it again when the new lab is up.
- **New or removed switches:** run step 2 of "Prepare the server" again and click **Refresh list**.
- **After a change in `.env`,** or to update the image, run the commands that start the container again.

## Problems

| Problem | What to do |
|---|---|
| `Could not resolve hostname clab-aws` | `.env` still has `SWITCH_HOST` and no `SWITCH_INVENTORY`. Do step 3 of "Prepare the server", then start the container again |
| The browser gets no answer | Check the security group: port 8810, and your current public address. Check that `docker ps` shows `0.0.0.0:8810` |
| `Permission denied` when you list or query switches | Check `SSH_USER`, `SSH_KEY_FILE`, and that the key belongs to user ID 1000 |
| `unauthorized` or `denied` at `docker pull` | Run `docker logout ghcr.io` or `docker logout registry.gitlab.com`, or use the other image |
| The container does not start | Look at `docker logs noc-console` |
