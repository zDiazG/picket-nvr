# Quick start: one Debian host

This guide installs Storage and Hub on one clean Debian 13 amd64 host and connects one ONVIF
camera. It is for a first installation, not a production hardening checklist. Picket has no
release archive yet. Build a source archive from a commit you can access with `git archive`, then
copy it to the target host. Do not use a working tree with uncommitted changes.

## Contents

- [Build and copy the source archive](#1-build-and-copy-the-source-archive)
- [Install host packages and unpack](#2-install-host-packages-and-unpack)
- [Set the host values](#3-set-the-host-values)
- [Install the root helper and create node certificate requests](#4-install-the-root-helper-and-create-node-certificate-requests)
- [Configure credentials and apply both roles](#5-configure-credentials-and-apply-both-roles)
- [Put Nginx in front of the Hub](#6-put-nginx-in-front-of-the-hub)
- [Create the first admin and check recording](#7-create-the-first-admin-and-check-recording)
- [Uninstall](#uninstall)

The steps below assume a hostname `nvr.example.test` that resolves to the host from the browser
and camera network, a camera at `192.0.2.50`, and a mounted media filesystem at `/srv/picket-media`.
The deployment user is called `nvradmin`; Debian already has a group named `operator`, so that name
does not work for a new account. Replace those example values with addresses and paths in your
network. Keep the media filesystem mounted before deployment; the descriptor requires its
filesystem UUID.

## 1. Build and copy the source archive

On a machine with access to the source checkout, choose the commit to install and create the
archive. `HEAD` must be the commit you intend to run:

```sh
git archive --format=tar.gz --output=picket-nvr.tar.gz HEAD
scp picket-nvr.tar.gz nvradmin@nvr.example.test:~
```

No signed release or release checksum is published yet. Verify the archive through your own
trusted transfer path.

## 2. Install host packages and unpack

Log in to the Debian host as the deployment user. This account needs `sudo` for package
installation and the root helper. The deploy tool installs its declared runtime packages, but
this guide also needs Node.js 22 and Nginx for the web build and TLS proxy.

```sh
sudo apt-get update
sudo apt-get install -y ca-certificates curl ffmpeg nginx openssl python3 python3-venv sudo xz-utils
```

Extract the archive before changing into the source directory:

```sh
mkdir -p "$HOME/src/picket-nvr"
tar -xzf "$HOME/picket-nvr.tar.gz" -C "$HOME/src/picket-nvr"
cd "$HOME/src/picket-nvr"
```

Install the official Node.js 22.24.0 amd64 archive and verify it against the checksum file served
from the Node.js download site:

```sh
cd /tmp
curl -fSLO https://nodejs.org/dist/v22.24.0/node-v22.24.0-linux-x64.tar.xz
curl -fSLO https://nodejs.org/dist/v22.24.0/SHASUMS256.txt
grep ' node-v22.24.0-linux-x64.tar.xz$' SHASUMS256.txt | sha256sum -c -
sudo tar -xJf node-v22.24.0-linux-x64.tar.xz -C /opt
for bin in node npm npx; do
  sudo ln -sfn "/opt/node-v22.24.0-linux-x64/bin/$bin" "/usr/local/bin/$bin"
done
```

Then confirm the versions:

```sh
node --version
npm --version
python3 --version
ffmpeg -version | head -n 1
```

The web package requires Node.js 22.22.2 or newer.

Build the browser files:

```sh
cd apps/web
npm ci
npm run build
cd ../..
```

## 3. Set the host values

Find the UUID of the filesystem mounted at the media root:

```sh
findmnt -no UUID --target /srv/picket-media
```

Copy the combined descriptor and edit the bind address, media root, filesystem UUID, camera
address and vendor name. Both `release_source` paths must point to the directory you extracted in
step 2. If the camera uses a different ONVIF port, set `onvif_port` in its
`[cameras.front-door]` table too. The descriptor is host configuration and must stay outside
the source tree. Keep this working copy in the operator's home until certificate signing is done:

```sh
install -m 0644 deploy/examples/combined-host.toml "$HOME/host.toml"
${EDITOR:-vi} "$HOME/host.toml"
```

## 4. Install the root helper and create node certificate requests

Install the helper as a root-owned file before installing certificates:

```sh
sudo install -D -o root -g root -m 0755 deploy/picket-root-helper /usr/lib/picket/root-helper
```

`pki request` runs on the NVR host and creates one key and signing request for each role. If the
administrator uses another machine, transfer only each CSR there and return its signed
certificate and the CA certificate. Never copy a node private key or `ca.key` between machines.

For a one-person, one-host setup, the CA can stay on the NVR host, but signing must happen before
the descriptor is installed under `/etc/picket`. Run `pki init` and `pki sign` as root, using
`/root/.local/share/picket-ca`; root has a separate deploy state directory, so the operator's
node request marker does not trigger the signing guard. A compromise of the NVR host then also
exposes the CA private key and allows issuing replacement node identities. Keep the CA directory
root-only and maintain a separate protected backup. A separate administrator machine keeps the
signing key outside the recorder's trust boundary.

On the NVR host, make requests using the node IDs in the example descriptor:

```sh
install -d -m 0700 "$HOME/.local/share/picket-state/pki"
./deploy/picket-deploy pki request --role storage --node-id storage-01 \
  --dns nvr.example.test --pki-dir "$HOME/.local/share/picket-state/pki"
./deploy/picket-deploy pki request --role hub --node-id hub-01 \
  --dns nvr.example.test --pki-dir "$HOME/.local/share/picket-state/pki"
```

On the administrator machine, initialize the CA once and sign both requests. For the one-host
case above, use the `sudo` signing commands below with `--ca-dir /root/.local/share/picket-ca`;
the CSR and output certificate paths stay under the operator's `$HOME`. Use a private transfer
method when the administrator uses another machine:

```sh
./deploy/picket-deploy pki init --ca-dir "$HOME/.local/share/picket-ca"
./deploy/picket-deploy pki sign --ca-dir "$HOME/.local/share/picket-ca" \
  --csr storage-storage-01.csr --out "$HOME/storage-storage-01.crt"
./deploy/picket-deploy pki sign --ca-dir "$HOME/.local/share/picket-ca" \
  --csr hub-hub-01.csr --out "$HOME/hub-hub-01.crt"
```

For the same-host case, run these commands before any `/etc/picket` directory or Picket unit
exists:

```sh
sudo ./deploy/picket-deploy pki init --ca-dir /root/.local/share/picket-ca
sudo ./deploy/picket-deploy pki sign --ca-dir /root/.local/share/picket-ca \
  --csr "$HOME/.local/share/picket-state/pki/storage-storage-01.csr" \
  --out "$HOME/storage-storage-01.crt"
sudo ./deploy/picket-deploy pki sign --ca-dir /root/.local/share/picket-ca \
  --csr "$HOME/.local/share/picket-state/pki/hub-hub-01.csr" \
  --out "$HOME/hub-hub-01.crt"
sudo install -m 0644 /root/.local/share/picket-ca/ca.crt "$HOME/ca.crt"
```

On the NVR host, after returning the two certificates and `ca.crt`, install each identity:

```sh
./deploy/picket-deploy pki install --pki-dir "$HOME/.local/share/picket-state/pki" \
  --cert "$HOME/storage-storage-01.crt" --ca-cert "$HOME/ca.crt" --helper /usr/lib/picket/root-helper
./deploy/picket-deploy pki install --pki-dir "$HOME/.local/share/picket-state/pki" \
  --cert "$HOME/hub-hub-01.crt" --ca-cert "$HOME/ca.crt" --helper /usr/lib/picket/root-helper
```

The TLS proxy uses the Hub certificate and key installed by the second command. Install the CA
certificate in the browser's trust store so it accepts `https://nvr.example.test`.

## 5. Configure credentials and apply both roles

Install the descriptor and create the service credentials now that certificate signing is done.
Use a camera account with only the permissions Picket needs, and generate one random HMAC value
for both roles:

```sh
sudo install -m 0644 "$HOME/host.toml" /etc/picket/host.toml
sudo install -m 0600 /dev/null /etc/picket/credentials/camera-front-door
sudoedit /etc/picket/credentials/camera-front-door
sudo sh -c 'umask 077; openssl rand -hex 32 > /etc/picket/credentials/hub-identity-hmac'
```

Do not put credentials in the descriptor or shell history. Both roles reference the same generated
`hub-identity-hmac` file; Storage reads the camera login through systemd credentials.

Bootstrap the host packages. The deploy tool uses `sudo` to call only the installed helper for
privileged operations:

```sh
./deploy/picket-deploy bootstrap --descriptor /etc/picket/host.toml --role storage \
  --helper /usr/lib/picket/root-helper
```

Review both role plans, then apply each role:

```sh
./deploy/picket-deploy plan --descriptor /etc/picket/host.toml --role storage
./deploy/picket-deploy apply --descriptor /etc/picket/host.toml --role storage --start \
  --helper /usr/lib/picket/root-helper
./deploy/picket-deploy plan --descriptor /etc/picket/host.toml --role hub
./deploy/picket-deploy apply --descriptor /etc/picket/host.toml --role hub --start \
  --helper /usr/lib/picket/root-helper
./deploy/picket-deploy status --descriptor /etc/picket/host.toml --role storage
./deploy/picket-deploy status --descriptor /etc/picket/host.toml --role hub
```

The first apply registers `/srv/picket-media` as the media root. Do not point it at a directory
containing unrelated files. If `picket-deploy` refuses the descriptor or filesystem, fix the
reported input; do not bypass preflight.

After the first apply the media root and state belong to the service accounts. To run `plan` or
`apply` again later, put `sudo` in front of the command.

The example uses the Hub's release virtual environment. Debian 13's system Python does not ship
the Hub's Python packages, so this apply needs network access to the package index. The deploy
tool verifies the pinned package hashes while building the environment.

## 6. Put Nginx in front of the Hub

The Hub listens on plain HTTP at `127.0.0.1:18810`. Configure Nginx with TLS on the public name
and proxy to that listener. `pki install` places the certificate and key at these paths. The
proxy forwards the original host and HTTPS scheme, matching `public_origin` in the descriptor.
Write the site and enable it:

```sh
sudo tee /etc/nginx/sites-available/picket >/dev/null <<'EOF'
server {
    listen 443 ssl;
    server_name nvr.example.test;
    client_max_body_size 1m;
    ssl_certificate /etc/picket/tls/hub.crt;
    ssl_certificate_key /etc/picket/credentials/hub-tls-key;
    location / {
        proxy_pass http://127.0.0.1:18810;
        proxy_http_version 1.1;
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header Range $http_range;
        proxy_set_header If-Range $http_if_range;
    }
}
EOF
sudo ln -sfn /etc/nginx/sites-available/picket /etc/nginx/sites-enabled/picket
```

The Nginx root master process reads the key. Keep its mode at 0600. Validate and reload Nginx:

```sh
sudo nginx -t
sudo systemctl enable --now nginx
sudo systemctl reload nginx
```

## 7. Create the first admin and check recording

After Hub apply, copy the built browser files into the Hub data directory and add `web_dist` and
the camera to the generated Hub configuration. Its mTLS paths must point to the installed Hub
identity:

```sh
sudo install -d -o root -g root -m 0755 /var/lib/picket/hub/web
sudo cp -r apps/web/dist/. /var/lib/picket/hub/web/
sudoedit /etc/picket/hub.toml
```

The deploy tool has already written the storage identity paths and configures the Hub key as a
systemd credential. Add `web_dist` at the top level of `/etc/picket/hub.toml`, above the first
`[table]`:

```toml
web_dist = "/var/lib/picket/hub/web"
```

At the end of the file, list each camera from the descriptor. The `id` is the name of its
`[cameras.<id>]` table; the Hub does not list a camera that is only in the Storage configuration:

```toml
[[cameras]]
id = "front-door"
name = "Front door"
```

Restart Hub after saving:

```sh
sudo systemctl restart picket-hub.service
```

Read the one-time setup token, then open `https://nvr.example.test` from a browser that trusts
the CA and use the token to create the first admin:

```sh
sudo cat /var/lib/picket/hub/setup-token
```

Then sign in and confirm the camera appears and has a live picture.

A segment lasts five minutes by default and appears once it is complete. For a recording check,
wait for the first one, open the Media page, select the camera and current date, and play the
segment. A green unit state alone does not prove that the camera produced a playable recording.
Check service status and recent logs if no segment appears:

```sh
./deploy/picket-deploy status --descriptor /etc/picket/host.toml --role storage
sudo journalctl -u picket-storage.service --since '15 minutes ago' --no-pager
```

## Uninstall

There is no automated uninstall command. Stop and disable the services first, then remove their
installed release trees and configuration only after preserving any data you need:

```sh
sudo systemctl disable --now picket-hub.service picket-storage.service
sudo rm -rf /opt/picket/hub /opt/picket/storage
sudo rm -f /etc/systemd/system/picket-hub.service /etc/systemd/system/picket-storage.service
sudo rm -f /etc/tmpfiles.d/picket-hub.conf /etc/tmpfiles.d/picket-storage.conf
sudo rm -f /etc/nginx/sites-enabled/picket
sudo systemctl daemon-reload
sudo systemctl reload nginx
```

Review `/etc/picket` and `/var/lib/picket` before removing anything. They contain credentials,
certificates, Hub accounts and database, Storage index and state. `/srv/picket-media` contains
recordings and is never removed by this procedure. Keep or remove the CA separately on its
administrator machine. The root helper, packages and Nginx are shared host resources; remove them
only after confirming no other deployment uses them.
