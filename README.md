# Tesla HTTP Proxy Docker

Tested and working as expected with Home Assistant custom integration https://github.com/alandtse/tesla

Originally this was a fork of https://github.com/llamafilm/tesla-http-proxy-addon. All credit to llamafilm (https://github.com/llamafilm) for developing most of this. 

This version provides a standalone docker version instead of a Home Assistant Add-on. This means it can work with versions of Home Assistant which don't allow Add-Ons (e.g. docker version).

This docker runs the official Tesla HTTP Proxy to allow Fleet API requests on modern vehicles. Please do not bother Tesla for support on this.

<a href="https://www.buymeacoffee.com/iainbullock" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/default-orange.png" alt="Buy Me A Coffee" height="41" width="174"></a>

## About
Runs a temporary Flask web server to handle initial Tesla authorization flow and store the refresh token.  Once that is complete, it quits Flask and runs Tesla's HTTP Proxy code in Go.

Setting this up is fairly complex.  Please read [DOCS.md](./tesla_http_proxy/DOCS.md) for troubleshooting, or follow the high level summary below:

## Installation and set up

Many thanks to [@tux43](https://github.com/tux43) for creating this blog, which describes his set up in detail: https://www.smartmotion.life/2024/04/23/tesla-custom-integration-with-home-assistant-on-docker

Also many thanks to [@juchong](https://github.com/juchong) for writing a Cloudflare configuration / setup guide: [CLOUDFLARE.md](./tesla_http_proxy/CLOUDFLARE.md)

If you would prefer to use a Tailscale-provided public HTTPS hostname without purchasing a domain, see the [Tailscale Funnel setup guide](./tesla_http_proxy/TAILSCALE_FUNNEL.md).

 - Setup your webserver so it can receive ssl connections to your FQDN from the internet. This FQDN should be different to that used to access your instance of Home Assistant. I have provided my Nginx configuration file (nginx_tesla.conf). The default config for this project assumes you are running Nginx in its own docker container, and the webserver document root for the FQDN is at /var/lib/docker/volumes/nginx/_data/tesla_http_proxy on the docker host. This can be changed in docker-compose.yml

 - Create a directory tesla_http_proxy in the /config directory of your Home Assistant (HA) instance. The default config for this project assumes you are running HA in its owner docker container and /config/tesla_http_proxy is at /var/lib/docker/volumes/home-assistant/_data/tesla_http_proxy on the docker host. This can be changed in docker-compose.yml

 - Build the docker image using the Dockerfile. Alternatively you can get the image directly from Dockerhub https://hub.docker.com/r/iainbullock/tesla_http_proxy

 - Make any required changes required to suit your setup in docker-compose.yml, and deploy the stack. On the first run of the container various files will be initialised and the container will exit

 - Enter your configuration parameters in /data/config.sh (/data is mounted as a volume on the docker host). The default `PROXY_HOST` is `tesla-proxy.home.arpa`. Configure name resolution as described below before starting the proxy. Change `OPTIONS_COMPLETE=0` to `OPTIONS_COMPLETE=1` when the configuration parameters have been entered.
 
 - Start the container again. Further configuration will occur, and the Flask service will start to handle the creation of the vehicle keypair with Tesla and installing the key into your vehicle

 - Open your public HTTPS FQDN in a browser. Read the temporary setup password privately from `/data/setup_password` inside the container (for example, `docker exec tesla_http_proxy cat /data/setup_password`). Enter it on the setup page. Never put this password or the refresh token in a public log or issue.

 - Check the public key URL, then click **Verify and register partner account**. The setup server checks that the served P-256 key matches its signing key and verifies the registration by retrieving the key from Tesla. A previously registered matching key is accepted. Resolve mismatches before continuing.

 - Click **Authorize with Tesla** and approve the required scopes. The callback validates the authorization state and saves the token files privately. Retrieve `/data/refresh_token` for Home Assistant through the Docker host, without copying it into logs. The access token and refresh token are rotated by HA after handoff.

 - Open the vehicle enrolment link on your phone and follow the Tesla app prompts. The vehicle receives the public key while the signing private key stays in its configured local storage. If using Tailscale Funnel and pairing stalls, see the [mobile pairing instructions](./tesla_http_proxy/TAILSCALE_FUNNEL.md#7-complete-virtual-key-enrolment-and-proxy-testing).

 - Click **Finish setup and start proxy**. Remove public routing to the temporary setup UI and callback; keep the public key endpoint available. The TLS proxy on port 4430 is for private network access by Home Assistant.

 - Optionally run the [curl connectivity checks](./tesla_http_proxy/DOCS.md#curl-checks).

 - Once you are happy it is working, change restart: no to restart: unless-stopped in your docker-compose.yml, and restart the stack

## Private hostname and Docker networking

The supplied Compose file and nginx template use the private hostname `tesla-proxy.home.arpa`. The public Tesla application domain (`DOMAIN`) is separate. On a single Docker host, Docker can resolve the private name without a LAN DNS record or a fixed subnet address.

Add the following to the **Home Assistant and nginx service definitions** in their respective Compose files. The proxy's supplied Compose file already includes this mapping for its own container.

```yaml
extra_hosts:
  - "tesla-proxy.home.arpa:host-gateway"
```

Docker substitutes its host gateway address when each container is created. Keep the existing `network_mode` of both services. Recreate the affected containers to apply `extra_hosts` so Docker updates the host mappings. Use `https://tesla-proxy.home.arpa:4430` in Home Assistant and `http://tesla-proxy.home.arpa:8099` as the temporary nginx setup upstream. The supplied proxy publishes these host ports.

For services running on different physical hosts or virtual machines, map `tesla-proxy.home.arpa` to the reachable private IP address of the machine running the proxy instead of using `host-gateway` on the remote machines. You can use an equivalent local DNS record. Keep port 4430 private, and use nginx or Funnel for public HTTPS. If a different private hostname is preferred, update `PROXY_HOST`, the HA URL and nginx upstream consistently before generating the TLS certificate. Existing installations should retain their current hostname and certificate unless intentionally migrating them.

## Configuration, upgrades and reauthorization

The existing `/data/config.sh` remains authoritative. `PROXY_MODE` is optional and defaults to `auto` (legacy token-bearing installations start the proxy, new installations start setup). `setup` runs full registration; `reauth` runs OAuth only for an existing application; `proxy` starts the proxy directly. Set the mode in the container environment for the required operation, then return it to `auto` after completing setup or reauthorization. The setup UI requires HTTPS so the session cookie can be sent to the callback.

The default scopes include vehicle data, location, commands and charging. Override `SCOPES` in `/data/config.sh` if your application needs different granted scopes, e.g. energy permissions. Keep `openid` and `offline_access`. You may use `CLIENT_SECRET_FILE` to read the secret from a private mounted file rather than embedding it in the configuration. The startup script restricts permissions on persistent credential files and never prints their contents.

By default the proxy stores its signing key in the password-store keyring. To reuse an existing Tesla signing key stored in an unencrypted EC P-256 PEM file, mount that file read-only in the container and set `TESLA_KEY_FILE` in `/data/config.sh` or the container environment to its absolute container path, for example `/run/secrets/tesla_signing_key.pem`. Restrict access to the source file and keep a private backup. Setup and the running proxy use the same key. Any existing published public key must match it. Keep the file available on subsequent restarts.

Before upgrading, back up `/data` privately (including GPG and password-store), the published public key and the HA certificate. The signing key is never force-regenerated. If its public file is missing, startup derives it again from the existing key. A missing signing key, mismatched published key, or inconsistent TLS material stops startup with an explicit diagnostic. New TLS certificates include a DNS subject alternative name. Existing matching certificates, including older CN-only certificates, are retained. To replace a TLS certificate intentionally, back up and update both the proxy key/certificate and HA's trusted copy together. Do not remove signing-key material to renew TLS.

The image builds Tesla vehicle-command v0.4.1 from its pinned commit and uses Alpine 3.23. Run the offline setup tests with `python3 -m unittest discover -s tests -v` in an environment with Flask, requests and OpenSSL installed.

## Setup Home Assistant Custom Integration ##
 
 - Install using HACS. Start the config flow. 

 - On the 'Tesla - Configuration dialog, click 'Use Fleet API Proxy'

 - On the 'Tesla - Configuration' dialog, enter the email address associated with your Tesla developer account. Retrieve the fresh token from `/data/refresh_token` and enter it in the 'Refresh Token' field. HA handles subsequent refresh-token rotation. If HA later requests reauthentication, see the [token-generation apps listed by the Tesla Custom Integration](https://github.com/alandtse/tesla). Obtain a Fleet API refresh token for your developer application's Client ID.

 - Enter `https://tesla-proxy.home.arpa:4430` as the proxy URL if using the supplied default hostname. Otherwise use `https://<PROXY_HOST>:4430`. The hostname must match the TLS certificate and resolve from within HA. Enter `/config/tesla_http_proxy/selfsigned.pem` as the 'Proxy SSL certificate'.

 - If the initialisation is successful, you will be presented with a 'Success!' dialog, with your name of your vehicle shown. Click the 'Finish' button and the entities for your vehicle will have been created. If the integration fails to setup, the most likely issues are: your refresh token has expired; or the SSL certificate that HA uses to connect to the proxy is invalid (e.g. you used an IP rather than hostname, the hostname does not resolve to the proxy Docker host from HA)

 - Test the integration, in particular by issuing a command e.g. to open the boot. If that fails, most likely culprit is that your webserver is not serving your vehicle's public key (com.tesla.3p.public-key.pem) to Tesla which is required for commands to work
   
