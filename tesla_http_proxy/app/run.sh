#!/bin/ash
set -eu
set -o pipefail
umask 077

fail() { echo "ERROR: $*" >&2; exit 1; }

# Existing installations keep their persistent config.sh and keyring.
if [ ! -f /data/config.sh ]; then
  cp /app/config.sh /data/config.sh
fi
chmod 600 /data/config.sh
. /data/config.sh
if [ "${OPTIONS_COMPLETE:-0}" != 1 ]; then
  echo "Configure /data/config.sh and set OPTIONS_COMPLETE=1 before starting."
  exit 0
fi
MODE=${PROXY_MODE:-auto}
case "$MODE" in auto|setup|reauth|proxy) ;; *) fail 'PROXY_MODE must be auto, setup, reauth or proxy' ;; esac
[ -n "${PROXY_HOST:-}" ] || fail 'PROXY_HOST is required'
case "$PROXY_HOST" in *[!a-zA-Z0-9.-]*|.*|*.) fail 'PROXY_HOST must be a hostname' ;; esac
case "$PROXY_HOST" in *[!0-9.]* ) ;; *) fail 'PROXY_HOST must be a hostname rather than an IP address' ;; esac
for file in /data/access_token /data/refresh_token /data/setup_password /data/key.pem; do
  if [ -f "$file" ]; then chmod 600 "$file"; fi
done

public=/share/nginx/com.tesla.3p.public-key.pem
signing_key_file=${TESLA_KEY_FILE:-}
mkdir -p /share/nginx /share/home-assistant
scratch=$(mktemp -d /data/.proxy-init.XXXXXX)
trap 'rm -rf "$scratch"' EXIT

# Never replace a key because a public file or keyring has gone missing.
if [ -n "$signing_key_file" ]; then
  [ -f "$signing_key_file" ] && [ -r "$signing_key_file" ] || fail 'TESLA_KEY_FILE is missing or unreadable'
  openssl pkey -in "$signing_key_file" -passin pass: -pubout -out "$scratch/signing.pem" || fail 'TESLA_KEY_FILE is not a valid unencrypted private signing key'
elif [ ! -f "$PASSWORD_STORE_DIR/.gpg-id" ]; then
  if [ -e "$public" ] || [ -e /data/access_token ] || [ -e /data/refresh_token ] || [ -e /data/setup_complete ] || [ -e /data/key.pem ] || [ -d "$GNUPGHOME" ] || [ -d "$PASSWORD_STORE_DIR" ]; then
    fail 'Existing installation evidence but no initialized keyring; restore the original signing key from backup'
  fi
  mkdir -m 700 -p "$GNUPGHOME"
  gpg --batch --passphrase '' --quick-gen-key myself default default
  pass init myself
  tesla-keygen -keyring-type pass -key-name myself create > "$scratch/generated.pem"
fi
if [ -z "$signing_key_file" ]; then
  if ! tesla-keygen -keyring-type pass -key-name myself export | openssl pkey -pubout -out "$scratch/signing.pem"; then
    fail 'Cannot recover the existing signing key; restore the keyring from backup'
  fi
fi
openssl pkey -pubin -in "$scratch/signing.pem" -outform DER > "$scratch/signing.der"
openssl pkey -pubin -in "$scratch/signing.pem" -text_pub -noout | grep -Fx 'ASN1 OID: prime256v1' >/dev/null || fail 'Signing key must contain an EC P-256 key'
if [ -f "$public" ]; then
  if grep -q "PRIVATE KEY" "$public"; then fail 'Published file contains private key material; remove it from public access immediately'; fi
  openssl pkey -pubin -in "$public" -outform DER > "$scratch/published.der" || fail 'Invalid published public key'
  cmp -s "$scratch/signing.der" "$scratch/published.der" || fail 'Published key differs from the signing key; resolve the mismatch before starting'
else
  # The signing key is authoritative; regenerate only its public representation.
  install -m 644 "$scratch/signing.pem" "$public"
fi

cert=/data/cert.pem
key=/data/key.pem
ha_cert=/share/home-assistant/selfsigned.pem
if [ ! -f "$cert" ] && [ -f "$key" ] && [ -f "$ha_cert" ]; then
  cp "$ha_cert" "$scratch/recovered.pem"
  openssl x509 -in "$scratch/recovered.pem" -noout -pubkey > "$scratch/recovered.pub"
  openssl pkey -in "$key" -pubout > "$scratch/tls.pub"
  cmp -s "$scratch/recovered.pub" "$scratch/tls.pub" || fail 'HA certificate does not match the private TLS key'
  install -m 644 "$scratch/recovered.pem" "$cert"
fi
if [ ! -f "$cert" ] && [ ! -f "$key" ] && [ ! -f "$ha_cert" ]; then
  # Legacy installations must restore missing TLS material explicitly.
  if [ -f /data/access_token ] || [ -f /data/setup_complete ]; then
    fail 'Existing setup is missing TLS material; restore the certificate and key from backup'
  fi
  openssl req -x509 -nodes -newkey ec -pkeyopt ec_paramgen_curve:secp521r1 \
    -subj "/CN=$PROXY_HOST" -keyout "$scratch/tls.key" -out "$scratch/tls.crt" -sha256 -days 3650 \
    -addext "subjectAltName=DNS:$PROXY_HOST" -addext 'extendedKeyUsage=serverAuth' \
    -addext 'keyUsage=digitalSignature,keyCertSign,keyAgreement' -addext 'basicConstraints=critical,CA:TRUE'
  install -m 600 "$scratch/tls.key" "$key"
  install -m 644 "$scratch/tls.crt" "$cert"
fi
[ -f "$cert" ] && [ -f "$key" ] || fail 'Incomplete TLS key and certificate; restore both from backup'
openssl x509 -in "$cert" -noout -pubkey > "$scratch/cert.pub"
openssl pkey -in "$key" -pubout > "$scratch/tls.pub"
cmp -s "$scratch/cert.pub" "$scratch/tls.pub" || fail 'TLS certificate and private key do not match'
openssl x509 -in "$cert" -noout -checkend 0 >/dev/null || fail 'TLS certificate has expired'
openssl x509 -in "$cert" -noout -checkhost "$PROXY_HOST" | grep -q 'does match certificate' || fail 'TLS certificate does not match PROXY_HOST; explicitly renew and distribute it'
if [ -f "$ha_cert" ]; then
  openssl x509 -in "$cert" -outform DER > "$scratch/cert.der"
  openssl x509 -in "$ha_cert" -outform DER > "$scratch/ha.der"
  cmp -s "$scratch/cert.der" "$scratch/ha.der" || fail 'HA certificate differs from the proxy certificate; reconcile the trusted copy'
else
  install -m 644 "$cert" "$ha_cert"
fi

if [ "$MODE" = auto ]; then
  if [ -f /data/setup_complete ] || { [ -s /data/access_token ] && [ ! -f /data/setup_password ]; }; then MODE=proxy; else MODE=setup; fi
fi
if [ "$MODE" = setup ] || [ "$MODE" = reauth ]; then
  if [ -n "${CLIENT_SECRET_FILE:-}" ]; then
    [ -f "$CLIENT_SECRET_FILE" ] || fail 'CLIENT_SECRET_FILE is missing'
    CLIENT_SECRET=$(cat "$CLIENT_SECRET_FILE")
  fi
  export CLIENT_ID CLIENT_SECRET DOMAIN PROXY_HOST REGION
  if [ -n "${SCOPES:-}" ]; then export SCOPES; fi
  export TESLA_KEY_FILE="$signing_key_file"
  python3 /app/run.py --mode "$MODE"
  [ -f /data/setup_complete ] || fail 'Setup did not complete'
fi
rm -rf "$scratch"
trap - EXIT
# The running proxy needs neither the application secret nor setup tokens.
unset CLIENT_SECRET CLIENT_SECRET_FILE
if [ -n "$signing_key_file" ]; then
  exec tesla-http-proxy -key-file "$signing_key_file" -cert "$cert" -tls-key "$key" -port 443 -host 0.0.0.0
fi
exec tesla-http-proxy -keyring-type pass -key-name myself -cert "$cert" -tls-key "$key" -port 443 -host 0.0.0.0
