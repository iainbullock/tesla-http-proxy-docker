# Hosting the Tesla public key with Tailscale Funnel

[Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel) can provide the publicly accessible HTTPS hostname required by the Tesla Fleet API. It provides a `*.ts.net` hostname and a publicly trusted certificate without requiring a purchased domain name or inbound port forwarding.

This guide covers the public endpoint for Tesla partner registration, vehicle key pairing and the temporary OAuth callback. The Tesla HTTP Proxy used by Home Assistant still runs on your private network with its own TLS certificate.

## What has been tested

The Docker configuration below is based on a separate pilot installation tested in December 2026. Tesla accepted the Funnel hostname in its developer portal, approved the application, registered and returned the matching public key, issued OAuth tokens, and accepted token renewal. Vehicle discovery, charging data, vehicle state and location data worked through a separate Tesla HTTP Proxy.

The revised integrated setup flow also passed partner registration verification, browser OAuth authorization, virtual key enrolment and a signed vehicle command. Token renewal and container recreation were verified. Home Assistant was subsequently migrated to the new application using a dedicated private proxy hostname and trusted TLS certificate. Its existing config entry loaded, renewed both OAuth tokens and returned vehicle telemetry. The previous registration was retained for rollback.

## Prerequisites

- A working Docker Engine and Docker Compose installation on a Linux host.
- A Tailscale account and tailnet with MagicDNS and HTTPS certificates enabled. See [Enabling HTTPS](https://tailscale.com/docs/how-to/set-up-https-certificates).
- Administrator access to arrange a scoped Funnel permission in the tailnet policy.
- A public key corresponding to the private key used by your Tesla HTTP Proxy. For a fresh application, generate a new key using the method provided by the proxy's setup process.

The examples use the node name `fleet` and an illustrative tailnet name `example-tailnet`. Replace `fleet.example-tailnet.ts.net` with the FQDN assigned by Tailscale.

## 1. Configure the Tailscale and nginx containers

Create a separate directory on the Docker host. The public directory will contain only material that is intended to be publicly accessible.

```sh
mkdir -p tesla-funnel
cd tesla-funnel
mkdir -p state socket public/.well-known/appspecific
chmod 700 state
chmod 755 socket public public/.well-known public/.well-known/appspecific
```

Create `compose.yaml` in this directory.

```yaml
name: tesla-funnel
services:
  tailscale:
    image: tailscale/tailscale:v1.104.7
    hostname: fleet
    entrypoint: ["tailscaled"]
    command: ["--tun=userspace-networking", "--statedir=/var/lib/tailscale"]
    volumes:
      - ./state:/var/lib/tailscale
      - ./socket:/run/funnel:ro
    restart: unless-stopped

  web:
    image: nginx:latest
    volumes:
      - ./nginx.conf:/etc/nginx/conf.d/default.conf:ro
      - ./public:/usr/share/nginx/html:ro
      - ./socket:/run/funnel
    restart: unless-stopped
```

The pilot used Tailscale v1.104.7 and nginx 1.31.11. Use a supported version that includes Funnel Unix socket support.

Create `nginx.conf`.

```nginx
server {
    listen unix:/run/funnel/http.sock;
    server_name _;
    access_log off;

    location = / {
        default_type text/plain;
        return 200 'Fleet API public key endpoint';
    }

    location = /.well-known/appspecific/com.tesla.3p.public-key.pem {
        root /usr/share/nginx/html;
        default_type application/x-pem-file;
        try_files $uri =404;
    }

    location / { return 404; }
}
```

Copy your Tesla **public key** into the public directory once it has been generated. For example, the Docker proxy normally writes its public key to the host directory mounted at `/share/nginx` in the proxy container.

```sh
cp /path/to/com.tesla.3p.public-key.pem \
  public/.well-known/appspecific/com.tesla.3p.public-key.pem
chmod 644 public/.well-known/appspecific/com.tesla.3p.public-key.pem
```

Never copy the vehicle's private key, TLS private key, client secret or OAuth tokens into `public`. If you are starting from scratch, it is fine to create the Funnel hostname before the Tesla public key is available, then add the key before partner registration. Use the matching key from your chosen proxy installation and retain its private key securely.

Start the containers.

```sh
docker compose config -q
docker compose up -d
docker compose exec web nginx -t
```

### Why use a Unix socket?

Funnel can forward to a Unix socket. The Tailscale and nginx containers communicate through the shared socket directory and each has an independent Docker network namespace. No TCP ports need to be published on the Docker host.

Using `network_mode: service:tailscale` was also tested, but restarting both services together caused nginx to fail to start while the Tailscale container was restarting. The socket configuration resolved that dependency and passed a concurrent `docker compose restart` test.

## 2. Authorise the dedicated Tailscale device

Run the following in a terminal and open the sign-in URL it displays.

```sh
docker compose exec tailscale tailscale up \
  --hostname=fleet --accept-dns=false --accept-routes=false
```

Complete sign-in using your tailnet account. The direct `tailscaled` entrypoint in the Compose file keeps the daemon running while you authorise it. The default Docker image startup process can time out while waiting for interactive sign-in.

Check the device's status and assigned DNS name.

```sh
docker compose exec tailscale tailscale status
```

## 3. Permit Funnel on this device

Funnel needs the `funnel` node attribute in the tailnet policy. A dedicated tag allows you to grant this capability only to the Fleet API endpoint device. In the [Tailscale access controls](https://login.tailscale.com/admin/acls), merge the following entries into your existing `tagOwners` and `nodeAttrs` sections. Retain all existing policy entries.

```jsonc
"tagOwners": {
  "tag:tesla-funnel": ["autogroup:admin"]
},
"nodeAttrs": [
  {
    "target": ["tag:tesla-funnel"],
    "attr": ["funnel"]
  }
]
```

Once the policy is saved, assign the tag to the isolated device.

```sh
docker compose exec tailscale tailscale up \
  --hostname=fleet --accept-dns=false --accept-routes=false \
  --advertise-tags=tag:tesla-funnel
```

Tagged devices normally have key expiry disabled. Verify the device is tagged and authorised in the admin console. The persistent `state` directory retains its identity and configuration across container recreation.

## 4. Enable Funnel

```sh
docker compose exec tailscale tailscale funnel --bg unix:/run/funnel/http.sock
docker compose exec tailscale tailscale funnel status
```

The output should show a public HTTPS URL similar to `https://fleet.example-tailnet.ts.net`. Tailscale automatically provisions the certificate. Initial public DNS and certificate issuance can take a few minutes.

Test it from a device outside your tailnet, for example a phone using mobile data with Tailscale disconnected.

```sh
curl -f https://fleet.example-tailnet.ts.net/
curl -f https://fleet.example-tailnet.ts.net/.well-known/appspecific/com.tesla.3p.public-key.pem
```

Compare the SHA-256 fingerprint of the downloaded file with the original public key on the Docker host.

```sh
sha256sum public/.well-known/appspecific/com.tesla.3p.public-key.pem
curl -fsS https://fleet.example-tailnet.ts.net/.well-known/appspecific/com.tesla.3p.public-key.pem | sha256sum
```

Both hashes should match. The callback and every other unconfigured path should return HTTP 404 at this stage.

### Access from inside the tailnet

MagicDNS may resolve the same `*.ts.net` hostname to its private Tailscale IP when a browser is connected to your tailnet. If the public endpoint works from outside the tailnet but your local browser times out, check the tailnet access policy. You may need a narrow grant from the device used for OAuth setup to the Funnel device on TCP 443.

For example, merge this grant into the existing `grants` array, replacing the illustrative source IP with your own setup device's Tailscale IP or an appropriate existing selector.

```jsonc
{
  "src": ["100.64.0.10"],
  "dst": ["tag:tesla-funnel"],
  "ip": ["tcp:443"]
}
```

In the pilot, this corrected a browser timeout during the Tesla OAuth callback while the public relay itself was working. Test both reachability paths before beginning OAuth, since authorisation codes are short-lived.

## 5. Configure the Tesla developer application

Open the [Tesla developer dashboard](https://developer.tesla.com/dashboard). If you have a working registration and want to test a new setup, create a separate application with its own key pair and credentials.

Use the following client settings, replacing the illustrative hostname with your actual Funnel hostname.

| Setting | Value |
| --- | --- |
| OAuth grant type | Authorisation Code and Machine-to-Machine |
| Allowed Origin URL | `https://fleet.example-tailnet.ts.net` |
| Allowed Redirect URI | `https://fleet.example-tailnet.ts.net/callback` |
| Allowed Returned URL | Optional |

Select the scopes required by your application. The vehicle-only pilot used Vehicle Information, Vehicle Location, Vehicle Commands and Vehicle Charging Management. Billing details were optional for the pilot application and were skipped.

Tesla accepted the tested Funnel FQDN and approved the application. This does not establish that every `*.ts.net` hostname will be accepted. Tesla performs its own validation of application domains.

Store the application's Client ID and Client Secret securely. These credentials belong to the corresponding proxy setup, and must never be published through Funnel.

## 6. Route the temporary OAuth callback

During registration, the revised Docker image serves an operator-authenticated setup UI and OAuth callback on port 8099. Both must use the same public HTTPS hostname so the secure session cookie accompanies the callback. Configure nginx to forward only the temporary setup routes. The signing proxy port 443 must remain private.

For example, if the proxy setup service is available on the nginx Docker network as `oauth`, add these locations temporarily. If the containers are on different networks, use the actual reachable private host and port instead.

```nginx
location ~ ^/(login|authorize|register-partner-account|callback|shutdown)$ {
    access_log off;
    error_log /dev/null;
    resolver 127.0.0.11 valid=30s;
    set $setup_backend http://oauth:8099;
    proxy_pass $setup_backend;
}
location = / {
    access_log off;
    error_log /dev/null;
    resolver 127.0.0.11 valid=30s;
    set $setup_backend http://oauth:8099;
    proxy_pass $setup_backend;
}
```

Replace the existing exact `/` location while setup is active, and keep the exact public-key location and deny-by-default fallback. The backend checks the setup password, validates CSRF and OAuth state, rejects unsolicited callbacks, and stores tokens privately. The OAuth browser endpoint is `https://auth.tesla.com/oauth2/v3/authorize`; server-side token calls use `https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token`.

Read `/data/setup_password` privately from the proxy container and sign in at the public HTTPS origin. Click **Verify and register partner account**, then **Authorize with Tesla**. Retrieve `/data/refresh_token` privately for Home Assistant. Follow the vehicle pairing link and complete setup. This integrated flow was tested successfully against the Funnel pilot.

See [Tesla partner endpoints](https://developer.tesla.com/docs/fleet-api/endpoints/partner-endpoints) and [third-party token authentication](https://developer.tesla.com/docs/fleet-api/authentication/third-party-tokens) for the current registration and OAuth requirements.

After completing setup, remove the temporary setup locations, restore the original exact `/` location, and reload or recreate only the Funnel web service. The public key remains accessible; `/callback` and the administrative paths should return HTTP 404. Re-enable the temporary routes for a later explicit reauthorization.

## 7. Complete virtual key enrolment and proxy testing

Open the following URL on a device with the Tesla app and follow the key-pairing instructions. The car must be available to complete pairing as required by Tesla.

If the Tesla app opens but displays a persistent loading spinner, temporarily disconnect Tailscale on the phone and open the link again. In the December 2026 pilot, pairing stalled with Tailscale connected and succeeded immediately after disconnecting it. MagicDNS can direct the phone to the Funnel node's private Tailscale address, where tailnet access policy may block HTTPS. See [Access from inside the tailnet](#access-from-inside-the-tailnet) for the relevant TCP 443 grant. Reconnect Tailscale after pairing is complete.

```text
https://tesla.com/_ak/fleet.example-tailnet.ts.net
```

See the [Tesla virtual key developer guide](https://developer.tesla.com/docs/fleet-api/virtual-keys/developer-guide).

The signing proxy and Home Assistant should use a separate, private HTTPS endpoint as described in the [main installation guide](../README.md). Keep the matching signing key and local proxy TLS certificate in their persistent private storage. The Tailscale publicly trusted certificate is used for the Funnel web endpoint.

Verify product discovery, live vehicle data, refresh-token renewal, and a signed vehicle command after pairing. For location data, grant `vehicle_location` and request `location_data` alongside `drive_state`. Tesla returns the coordinates in `drive_state`, including `latitude`, `longitude`, and `gps_as_of`.

## 8. Verify restart persistence

```sh
docker compose restart
docker compose ps
docker compose exec tailscale tailscale funnel status
curl -fsS https://fleet.example-tailnet.ts.net/.well-known/appspecific/com.tesla.3p.public-key.pem | sha256sum
```

Both containers should come back without requiring manual startup ordering or another Tailscale login. After the restart, the public key should still match and no host TCP ports should be published by either service. Keep the `state` directory, public key and proxy's matching private key backed up privately so the registration can be recovered.

To disable public access if you are retiring the endpoint:

```sh
docker compose exec tailscale tailscale funnel --https=443 off
```

Tesla requires the public key to remain available at the registered domain, so keep Funnel running while the application is in use.

## Further reading

- [Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel)
- [Tailscale Funnel command reference](https://tailscale.com/docs/reference/tailscale-cli/funnel)
- [Tailscale Docker configuration](https://tailscale.com/docs/features/containers/docker/docker-params)
- [Tesla Fleet API documentation](https://developer.tesla.com/docs/fleet-api/)
