#!/bin/sh
# Offline Docker integration test. Uses only disposable storage and no host ports.
set -eu
image=${1:-tesla-modernize-test:local}
legacy_image=${2:-}
fixture=$(mktemp -d)
fixture_root=$fixture
name=tesla-modernize-fixture-$$
cleanup() {
    docker rm -f "$name" >/dev/null 2>&1 || true
    rm -rf "$fixture_root"
}
trap cleanup EXIT
mkdir -p "$fixture/data" "$fixture/public" "$fixture/ha"
cat > "$fixture/data/config.sh" <<'CONFIG'
CLIENT_ID=fixture
CLIENT_SECRET=fixture
DOMAIN=fleet.example.net
PROXY_HOST=proxy.local
REGION='Europe, Middle East, Africa'
OPTIONS_COMPLETE=1
CONFIG
start() {
    docker run -d --network none --name "$name" -e "PROXY_MODE=$1" \
        -v "$fixture/data:/data" -v "$fixture/public:/share/nginx" \
        -v "$fixture/ha:/share/home-assistant" "$image" >/dev/null
}
stop() { docker rm -f "$name" >/dev/null; }
wait_tls() {
    for attempt in $(seq 1 60); do
        if [ "$(docker inspect -f '{{.State.Running}}' "$name")" != true ]; then
            docker logs "$name"; return 1
        fi
        if docker exec "$name" python3 -c 'import socket,ssl; c=ssl.create_default_context(cafile="/share/home-assistant/selfsigned.pem"); s=c.wrap_socket(socket.create_connection(("127.0.0.1",443),timeout=1),server_hostname="proxy.local"); print(s.version())' 2>/dev/null; then return 0; fi
        sleep 1
    done
    docker logs "$name"; return 1
}
wait_setup() {
    for attempt in $(seq 1 60); do
        if docker exec "$name" python3 -c 'from urllib.request import urlopen; assert b"Setup password" in urlopen("http://127.0.0.1:8099/",timeout=1).read()' 2>/dev/null; then return 0; fi
        if [ "$(docker inspect -f '{{.State.Running}}' "$name")" != true ]; then docker logs "$name"; return 1; fi
        sleep 1
    done
    docker logs "$name"; return 1
}
start auto
wait_setup
[ "$(docker exec "$name" stat -c %a /data/setup_password)" = 600 ]
stop
# The explicit proxy mode never uses the OAuth secret or makes external requests.
start proxy
wait_tls
public="$fixture/public/com.tesla.3p.public-key.pem"
key_hash=$(sha256sum "$public" | cut -d' ' -f1)
cert_hash=$(sha256sum "$fixture/data/cert.pem" | cut -d' ' -f1)
stop
# Simulate a legacy token-bearing deployment (no setup_complete marker).
printf 'fixture' > "$fixture/data/access_token"
printf 'fixture' > "$fixture/data/refresh_token"
chmod 644 "$fixture/data/access_token" "$fixture/data/refresh_token"
rm "$public" "$fixture/ha/selfsigned.pem" "$fixture/data/setup_password"
start auto
wait_tls
[ "$(sha256sum "$public" | cut -d' ' -f1)" = "$key_hash" ]
[ "$(sha256sum "$fixture/data/cert.pem" | cut -d' ' -f1)" = "$cert_hash" ]
cmp "$fixture/data/cert.pem" "$fixture/ha/selfsigned.pem"
[ "$(docker exec "$name" stat -c %a /data/refresh_token)" = 600 ]
stop
# An unrelated public key must fail without rotating the actual signing key.
docker run --rm --network none --entrypoint /bin/ash -v "$fixture/public:/share/nginx" "$image" -c 'openssl ecparam -name prime256v1 -genkey -noout | openssl pkey -pubout > /share/nginx/com.tesla.3p.public-key.pem'
start auto
for attempt in $(seq 1 15); do
    [ "$(docker inspect -f '{{.State.Running}}' "$name")" = false ] && break
    sleep 1
done
[ "$(docker inspect -f '{{.State.ExitCode}}' "$name")" != 0 ]
docker logs "$name" 2>&1 | grep 'Published key differs from the signing key'
stop
rm "$public"
start auto
wait_tls
[ "$(sha256sum "$public" | cut -d' ' -f1)" = "$key_hash" ]
[ "$(sha256sum "$fixture/data/cert.pem" | cut -d' ' -f1)" = "$cert_hash" ]
echo 'Fresh initialization, legacy restart, key recovery, TLS preservation and mismatch rejection passed.'

if [ -n "$legacy_image" ]; then
    stop
    mkdir -p "$fixture/legacy/data" "$fixture/legacy/public" "$fixture/legacy/ha"
    cp "$fixture/data/config.sh" "$fixture/legacy/data/config.sh"
    printf 'fixture' > "$fixture/legacy/data/access_token"
    # Use the previous image to create old-format GPG and CN-only certificate data.
    old_fixture=$fixture
    image_new=$image
    fixture=$fixture/legacy
    image=$legacy_image
    start auto
    wait_tls
    public="$fixture/public/com.tesla.3p.public-key.pem"
    key_hash=$(sha256sum "$public" | cut -d' ' -f1)
    cert_hash=$(sha256sum "$fixture/data/cert.pem" | cut -d' ' -f1)
    stop
    image=$image_new
    start auto
    wait_tls
    [ "$(sha256sum "$public" | cut -d' ' -f1)" = "$key_hash" ]
    [ "$(sha256sum "$fixture/data/cert.pem" | cut -d' ' -f1)" = "$cert_hash" ]
    echo 'Previous-image data upgrade and legacy certificate preservation passed.'
    fixture=$old_fixture
fi

# Reuse a file-backed signing key, including a path containing spaces.
stop
mkdir -p "$fixture/file-key/data" "$fixture/file-key/public" "$fixture/file-key/ha"
cp "$fixture/data/config.sh" "$fixture/file-key/data/config.sh"
fixture="$fixture/file-key"
printf "\nTESLA_KEY_FILE='/data/signing key.pem'\n" >> "$fixture/data/config.sh"
docker run --rm --network none --entrypoint /bin/ash -v "$fixture/data:/data" "$image" -c 'umask 077; openssl ecparam -name prime256v1 -genkey -noout -out "/data/signing key.pem"'
start setup
wait_setup
stop
public="$fixture/public/com.tesla.3p.public-key.pem"
key_hash=$(sha256sum "$public" | cut -d' ' -f1)
start proxy
wait_tls
[ "$(sha256sum "$public" | cut -d' ' -f1)" = "$key_hash" ]
[ ! -d "$fixture/data/password-store" ]
stop
docker run --rm --network none --entrypoint /bin/ash -v "$fixture/data:/data" "$image" -c 'umask 077; openssl ecparam -name secp256k1 -genkey -noout -out "/data/signing key.pem"'
start proxy
for attempt in $(seq 1 15); do
    [ "$(docker inspect -f '{{.State.Running}}' "$name")" = false ] && break
    sleep 1
done
[ "$(docker inspect -f '{{.State.ExitCode}}' "$name")" != 0 ]
docker logs "$name" 2>&1 | grep 'Signing key must contain an EC P-256 key'
[ "$(sha256sum "$public" | cut -d' ' -f1)" = "$key_hash" ]
echo 'File-backed setup, proxy startup, key preservation and rejection of secp256k1 passed.'
