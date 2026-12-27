#!/bin/ash
# Enter values for your particular configuration here
CLIENT_ID='client_id'
CLIENT_SECRET='client_secret'
DOMAIN='tesla.example.com' # Public FQDN 
PROXY_HOST='tesla-proxy.home.arpa' # Private TLS hostname; see README for name resolution
REGION='Europe, Middle East, Africa' # Change to match your region
# Optional: read the client secret from a private mounted file instead.
# CLIENT_SECRET_FILE=/run/secrets/tesla_client_secret
# Optional: reuse an existing unencrypted P-256 signing key mounted read-only.
# TESLA_KEY_FILE=/run/secrets/tesla_signing_key.pem
# Optional scopes; defaults include vehicle location, commands and charging.
# SCOPES='openid offline_access vehicle_device_data vehicle_location vehicle_cmds vehicle_charging_cmds'
# PROXY_MODE may be set in the container environment: auto, setup, reauth, proxy.
# Change this to OPTIONS_COMPLETE=1 when ready to run
OPTIONS_COMPLETE=0
