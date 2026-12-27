# Tesla HTTP Proxy Docker — troubleshooting

Use the [installation instructions](../README.md) for the standalone Docker image, and the [Tailscale Funnel guide](./TAILSCALE_FUNNEL.md) if using a Tailscale-provided public hostname.

## Public endpoint and partner registration

The Tesla developer application must have your public HTTPS origin and its `/callback` redirect URI. Select Authorization Code and Machine-to-Machine grants and the scopes required by your integration. The public P-256 key must remain available at:

```
https://your-public-host/.well-known/appspecific/com.tesla.3p.public-key.pem
```

Check that it returns the same public key as `/share/nginx/com.tesla.3p.public-key.pem` (HTTP 200, valid public TLS, no authentication). The setup application also verifies this key against the signing key and Tesla's partner registration. The public key is safe to publish. Keep the signing private key, TLS private key, client secret and OAuth tokens private.

See the [Tesla partner endpoints](https://developer.tesla.com/docs/fleet-api/endpoints/partner-endpoints) and [third-party token documentation](https://developer.tesla.com/docs/fleet-api/authentication/third-party-tokens).

## Setup and OAuth troubleshooting

- Open the setup page using the same HTTPS origin configured in the developer application. The setup password is in `/data/setup_password` on the Docker host. A browser session is required for OAuth callback state validation.
- If authorization fails, retry the authorization step to obtain a fresh state and code. Check the registered redirect URI and browser reachability.
- A `login_required` response can indicate a rotated or expired refresh token. Obtain a fresh Fleet API refresh token for the same developer application using one of the [token-generation apps listed by the Tesla Custom Integration](https://github.com/alandtse/tesla), then enter it in the HA reauthentication flow. You can also run the proxy in explicit `PROXY_MODE=reauth` and complete the temporary setup UI again. Return the mode to `auto` afterwards.
- If registration reports a key mismatch, verify the intended developer application, region, public web route and existing keyring. Restore matching material from backup. Replacing the vehicle signing key requires pairing it with the vehicle again.

## Private proxy connection

The default private hostname is `tesla-proxy.home.arpa`. Verify the name resolves to the proxy Docker host from the HA container. For same-host deployments, use the [Docker host mapping in the README](../README.md#private-hostname-and-docker-networking). On a separate host, supply the appropriate private DNS or hosts mapping. Keep the hostname consistent with the TLS certificate. Transfer `/share/home-assistant/selfsigned.pem` to the configured HA certificate location if HA is on another host. The certificate is a public trust anchor; do not copy the private TLS key to HA.

## Curl checks

### Public key endpoint

From a device with internet access, substitute your actual public `DOMAIN`:

```sh
curl --fail --show-error --silent \
  https://your-public-host/.well-known/appspecific/com.tesla.3p.public-key.pem
```

Expect a PEM public key. Compare its contents with `/share/nginx/com.tesla.3p.public-key.pem` in the proxy container. HTTPS must validate normally.

### Private proxy TLS

From inside Home Assistant with curl installed, use the proxy hostname and certificate path configured in the integration:

```sh
curl --cacert /config/tesla_http_proxy/selfsigned.pem \
  --connect-timeout 5 --silent --show-error \
  --output /dev/null --write-out 'HTTP %{http_code}\n' \
  https://tesla-proxy.home.arpa:4430/api/1/products
```

An HTTP response confirms DNS, connectivity and certificate verification succeeded. Expect HTTP 403 from the current proxy without a bearer token; some versions may return HTTP 401. A curl certificate or connection error points to the corresponding local configuration problem. Do not use `--insecure`.

### Authenticated read-only request

If you have a current Fleet API **access token**, use it to query your products through the proxy. The example reads it privately and supplies the Authorization header over standard input rather than as a command-line argument. This is a bash-compatible shell example.

```sh
read -rs -p 'Fleet API access token: ' TESLA_AUTH_TOKEN
printf '\n'
printf 'Authorization: Bearer %s\n' "$TESLA_AUTH_TOKEN" | \
  curl --cacert /config/tesla_http_proxy/selfsigned.pem \
    --fail --show-error --silent --header @- \
    https://tesla-proxy.home.arpa:4430/api/1/products
unset TESLA_AUTH_TOKEN
```

Use the current access token only. Do not consume HA's refresh token for this diagnostic because HA owns its rotation. The response may contain vehicle and account identifiers; keep it private.
