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
- A `login_required` response can indicate a rotated or expired refresh token. Use explicit `PROXY_MODE=reauth` to obtain a new token for an existing application and update HA. Leave HA responsible for subsequent token rotation. Return the mode to `auto` after setup.
- If registration reports a key mismatch, verify the intended developer application, region, public web route and existing keyring. Restore matching material from backup. Replacing the vehicle signing key requires pairing it with the vehicle again.

## Private proxy connection

Verify that the proxy hostname resolves to the Docker host from inside Home Assistant, and that its certificate matches the configured hostname. Transfer `/share/home-assistant/selfsigned.pem` to the configured HA certificate location if HA is on another host. The certificate is a public trust anchor; do not copy the private TLS key to HA.

For a read-only connectivity check, from inside HA, use a current authorized access token supplied through a private shell prompt or your existing secure workflow:

```sh
curl --cacert /config/tesla_http_proxy/selfsigned.pem \
    --header "Authorization: Bearer $TESLA_AUTH_TOKEN" \
    "https://proxy.local:4430/api/1/products"
```

Do not print the token or include it in a shared shell history or issue. Vehicle commands should be tested only when safe to do so.
