# HTTPS for Other Computers

[`compose.https.yaml`](../../compose.https.yaml) adds a web server, `web`, that serves the web app and
the API together at one HTTPS address. Use it when people open Modelryx from other computers. Over plain
HTTP, anyone on the network can read passwords and CAD files, and browsers turn off functions such as
copying to the clipboard.

If you already run a reverse proxy, you can use that instead; see
[Frontend and networking](deployment.md#frontend-and-networking).

## Turn it on

1. Choose the address that people open: a name that every computer can find, or the IP address of the
   server. Give an IP address a fixed lease in your router, because the certificate names it. Do not use
   `localhost`.
2. Add it to `.env`:

   ```dotenv
   COMPOSE_FILE=compose.yaml,compose.https.yaml
   COMPOSE_PATH_SEPARATOR=,
   MODELRYX_WEB_HOST=192.168.1.20
   ```

   With `COMPOSE_FILE`, all other `docker compose` commands and the backup script stay the same.
3. Start it. This restarts the API, so sign-ins and uploads stop for a moment.

   ```powershell
   docker compose up -d --build
   docker compose ps web
   ```

4. Allow TCP ports 443 and 80 in the firewall of the server, for your own network only.
5. [Trust the certificate](#trust-the-certificate) on every computer.
6. Allow the new address in the [Local CAD Agent](#local-cad-agent) on every computer that uses **Open CAD File**.
7. Open `https://192.168.1.20` and sign in. The server URL is already filled in.
8. When everyone uses the new address, [close the old one](#close-the-plain-http-address).

After an update of Modelryx, `docker compose up -d --build` also rebuilds the web app.

## Trust the certificate

By default, `web` makes its own certificate authority and renews the certificate itself. Browsers warn
until a computer trusts that authority. Save its public certificate on the server:

```powershell
docker compose cp web:/data/caddy/pki/authorities/local/root.crt modelryx-root.crt
```

Copy `modelryx-root.crt` to each computer in a way that nobody else can change, such as a USB stick or a
company share. On Windows, run this there and confirm the question:

```powershell
Import-Certificate -FilePath modelryx-root.crt -CertStoreLocation Cert:\CurrentUser\Root
```

In a Windows domain, a Group Policy can do this for all computers. Then restart the browser.

A computer that trusts this authority accepts every certificate that it signs. Its private key is in the
`web-data` volume: protect the server, and do not share that volume. The backup script does not include
it. If you delete the volume, a new authority is made and every computer must trust that one.

### Use your own certificate

With a certificate from your company or a public authority, computers usually trust it already. Put the
certificate, followed by its intermediate certificates, and the key into `certs/` (ignored by Git):

```dotenv
MODELRYX_WEB_TLS=/certs/server.pem /certs/server.key
```

The certificate must name `MODELRYX_WEB_HOST`. Run `docker compose up -d`, and after each renewal
`docker compose restart web`.

## Local CAD Agent

The agent on each computer answers only the web addresses it knows. Run the installer again with the new
one, in the folder of the agent package or the repository:

```powershell
./local_cad_agent/install-windows.ps1 -AllowedOrigins 'https://192.168.1.20'
```

On Linux:

```sh
./local_cad_agent/install-linux.sh --allowed-origins 'https://192.168.1.20'
```

A running agent is stopped first, so finish opening CAD files before. This replaces the list, so also name an old
address that is still in use, separated by a comma. The browser
may ask whether the page may reach apps on this device; allow it, because that is how it reaches the agent.

## Close the plain HTTP address

`web` reaches the API inside Docker, so the API needs no port on the network. In `.env`, remove
`MODELRYX_API_BIND_ADDRESS` (the default is `127.0.0.1`) and the old address in `MODELRYX_CORS_ORIGINS`,
then run `docker compose up -d`. Stop a development server (`npm run dev`) that others used.

First check the CAD workers. A worker that reports to `http://<server>:8000` must use
`http://127.0.0.1:8000` when it runs on the same computer. A worker on another computer needs the HTTPS
address, and must trust the certificate. Otherwise keep the port open, and allow only that computer in the firewall.
The STEP worker port is separate and stays plain HTTP; see [worker security](../security/worker-security.md).

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `MODELRYX_WEB_HOST` | required | Name or IP address that people open. Only this one gets a certificate; plain HTTP requests to another name are sent here. |
| `MODELRYX_WEB_TLS` | `internal` | `internal`, or the certificate and key file in `/certs`. |
| `MODELRYX_WEB_CERT_DIR` | `./certs` | Folder on the server that appears as `/certs`. |
| `MODELRYX_WEB_BIND_ADDRESS` | `0.0.0.0` | Address of the server that listens. |
| `MODELRYX_WEB_HTTPS_PORT` | `443` | With another port, people must type it: `https://192.168.1.20:8443`. |
| `MODELRYX_WEB_HTTP_PORT` | `80` | Only sends browsers on to HTTPS. |
| `MODELRYX_WEB_NETWORK_PREFIX` | `10.213.47` | First three numbers of a small network between the web server and the API. Change it if your network uses these addresses. |

The API trusts only the web server to name the client address and HTTPS, so this file replaces
`MODELRYX_TRUSTED_PROXIES`. The HTTPS address needs no entry in `MODELRYX_CORS_ORIGINS`.

## Good to know

- Browsers remember for a year to use only HTTPS for a host *name* (not for an IP address). Other plain HTTP
  pages on the same name, on any port, then stop working in that browser.
- With Docker Desktop, all computers appear with one address, so the
  [sign-in limit per address](../security/sign-in-protection.md) counts them together. Docker on Linux shows
  the real addresses.

## If it does not work

| What you see | What to do |
| --- | --- |
| The browser warns about the certificate | Trust the authority on this computer and restart the browser. Check that the address is exactly `MODELRYX_WEB_HOST`. |
| `ports are not available` or `port is already allocated` | Another program uses port 443 or 80. Set other ports. |
| `Pool overlaps with other one on this address space` | Set another `MODELRYX_WEB_NETWORK_PREFIX`. |
| The page does not open from another computer | Check the firewall of the server, and `docker compose logs web`. |
| The Local CAD Agent does not allow the address | Run its installer with the address in the message. |
