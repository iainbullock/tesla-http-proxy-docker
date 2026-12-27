"""Temporary, operator-authenticated Tesla registration and OAuth server."""
import argparse
import base64
import binascii
import hmac
import logging
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlencode

import requests
from flask import Flask, abort, redirect, render_template, request, session

AUTH_URL = "https://auth.tesla.com/oauth2/v3/authorize"
TOKEN_URL = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"
KEY_PATH = "/.well-known/appspecific/com.tesla.3p.public-key.pem"
DEFAULT_SCOPES = "openid offline_access vehicle_device_data vehicle_location vehicle_cmds vehicle_charging_cmds"
AUDIENCES = {
    "North America, Asia-Pacific": "https://fleet-api.prd.na.vn.cloud.tesla.com",
    "Europe, Middle East, Africa": "https://fleet-api.prd.eu.vn.cloud.tesla.com",
    "China": "https://fleet-api.prd.cn.vn.cloud.tesla.cn",
}
# DER SubjectPublicKeyInfo prefix for an uncompressed P-256 point.
P256_PREFIX = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")
logger = logging.getLogger("tesla_setup")


class SetupError(Exception):
    pass


def private_write(path, value):
    """Replace a private file atomically, including existing world-readable files."""
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".setup-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def openssl_public(data, *, pem=False, private=False):
    command = ["openssl", "pkey"]
    if private:
        command.extend(["-passin", "pass:", "-pubout"])
    else:
        command.append("-pubin")
        if not pem:
            command.extend(["-inform", "DER"])
    command.extend(["-outform", "DER"])
    try:
        result = subprocess.run(command, input=data, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SetupError("Invalid public key or inaccessible signing key") from exc
    if len(result) != 91 or not result.startswith(P256_PREFIX):
        raise SetupError("Expected an EC P-256 public key")
    return result


def canonical_public_key(data):
    if b"-----BEGIN PUBLIC KEY-----" in data:
        if not re.fullmatch(rb"\s*-----BEGIN PUBLIC KEY-----\s+[A-Za-z0-9+/=\s]+-----END PUBLIC KEY-----\s*", data):
            raise SetupError("Expected exactly one public key PEM block")
        return openssl_public(data, pem=True)
    try:
        decoded = bytes.fromhex(data.decode()) if len(data) in (130, 182) else base64.b64decode(data, validate=True)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise SetupError("Unrecognized Tesla public key encoding") from exc
    if len(decoded) == 65 and decoded[0] == 4:
        decoded = P256_PREFIX + decoded
    return openssl_public(decoded)


def signing_public_key(key_file=None):
    if key_file:
        try:
            return openssl_public(Path(key_file).read_bytes(), private=True)
        except OSError as exc:
            raise SetupError("Could not read the configured signing key") from exc
    try:
        exported = subprocess.run(
            ["tesla-keygen", "-keyring-type", "pass", "-key-name", "myself", "export"],
            capture_output=True, check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SetupError("Could not read the existing signing key") from exc
    return openssl_public(exported, private=True)


def checked_json(response, operation):
    if not 200 <= response.status_code < 300:
        raise SetupError(f"{operation} failed (HTTP {response.status_code})")
    try:
        payload = response.json()
    except ValueError as exc:
        raise SetupError(f"{operation} returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise SetupError(f"{operation} returned an unexpected response")
    return payload


def token_exchange(fields):
    return checked_json(requests.post(TOKEN_URL, data=fields, timeout=30, allow_redirects=False), "Token exchange")


def verify_public_endpoint(domain, public_path, key_file=None):
    local = canonical_public_key(public_path.read_bytes())
    if not hmac.compare_digest(local, signing_public_key(key_file)):
        raise SetupError("Local public key does not match the signing key")
    response = requests.get(f"https://{domain}{KEY_PATH}", timeout=20, allow_redirects=False)
    if response.status_code != 200 or len(response.content) > 4096:
        raise SetupError(f"Public key endpoint failed (HTTP {response.status_code})")
    if not hmac.compare_digest(local, canonical_public_key(response.content)):
        raise SetupError("Public endpoint serves a different key")
    return local


def register_partner(args, public_path, key_file=None):
    local = verify_public_endpoint(args.domain, public_path, key_file)
    audience = AUDIENCES[args.region]
    token = token_exchange({"grant_type": "client_credentials", "client_id": args.client_id,
                            "client_secret": args.client_secret, "scope": args.scopes, "audience": audience})
    if not token.get("access_token"):
        raise SetupError("Partner token response is missing an access token")
    headers = {"Authorization": "Bearer " + token["access_token"]}
    lookup_url = audience + "/api/1/partner_accounts/public_key"
    def lookup():
        return requests.get(lookup_url, headers=headers, params={"domain": args.domain}, timeout=30, allow_redirects=False)
    def verify(response):
        payload = checked_json(response, "Public key lookup").get("response")
        if not isinstance(payload, dict) or not isinstance(payload.get("public_key"), str):
            raise SetupError("Public key lookup returned no key")
        if not hmac.compare_digest(local, canonical_public_key(payload["public_key"].encode())):
            raise SetupError("Tesla has registered a different key for this domain")
    existing = lookup()
    if existing.status_code == 200:
        verify(existing)
        return
    if existing.status_code not in (400, 404, 422):
        checked_json(existing, "Public key lookup")
    result = requests.post(audience + "/api/1/partner_accounts", headers=headers,
                           json={"domain": args.domain}, timeout=30, allow_redirects=False)
    if not 200 <= result.status_code < 300 and result.status_code != 422:
        checked_json(result, "Partner registration")
    # A previously registered matching key is acceptable, a conflict is not.
    verify(lookup())


def create_app(args, data_dir=Path("/data"), public_path=Path("/share/nginx/com.tesla.3p.public-key.pem"), shutdown=None):
    app = Flask(__name__)
    app.config.update(SECRET_KEY=secrets.token_bytes(32), SESSION_COOKIE_SECURE=True,
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      MAX_CONTENT_LENGTH=4096)
    setup_password = secrets.token_urlsafe(32)
    private_write(data_dir / "setup_password", setup_password)
    pending = {}
    lock = threading.Lock()
    progress = {"registered": False, "authorized": False}
    if shutdown is None:
        shutdown = lambda: os._exit(0)

    def operator_required():
        if not session.get("operator"):
            abort(403)
        if request.method == "POST" and not hmac.compare_digest(session.get("csrf", "!").encode(), request.form.get("csrf", "").encode()):
            abort(403)

    @app.after_request
    def protect_response(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.errorhandler(SetupError)
    def setup_error(exc):
        logger.warning("Setup operation failed: %s", exc)
        return str(exc), 400

    @app.errorhandler(requests.RequestException)
    def network_error(_exc):
        logger.warning("Tesla or public endpoint request failed")
        return "Network request failed. Check endpoint connectivity and try again.", 502

    @app.get("/")
    def index():
        return render_template("index.html", domain=args.domain, operator=session.get("operator", False),
                               csrf=session.get("csrf"), progress=progress, mode=args.mode)

    @app.post("/login")
    def login():
        if not hmac.compare_digest(request.form.get("password", "").encode(), setup_password.encode()):
            abort(403)
        session.clear()
        session.update(operator=True, csrf=secrets.token_urlsafe(32))
        return redirect("/")

    @app.post("/register-partner-account")
    def register():
        operator_required()
        with lock:
            register_partner(args, public_path, getattr(args, "key_file", None))
            progress["registered"] = True
        logger.info("Verified partner registration and public key")
        return redirect("/")

    @app.post("/authorize")
    def authorize():
        operator_required()
        if args.mode != "reauth" and not progress["registered"]:
            raise SetupError("Verify partner registration before authorizing")
        state = secrets.token_urlsafe(32)
        with lock:
            pending.clear()
            pending[state] = time.monotonic() + 1800
        session["oauth_state"] = state
        return redirect(AUTH_URL + "?" + urlencode({
            "client_id": args.client_id, "redirect_uri": f"https://{args.domain}/callback",
            "response_type": "code", "scope": args.scopes, "state": state,
            "prompt_missing_scopes": "true", "require_requested_scopes": "true",
        }))

    @app.get("/callback")
    def callback():
        state = request.args.get("state", "")
        expected = session.get("oauth_state", "!")
        if not session.get("operator") or not state or not hmac.compare_digest(state.encode(), expected.encode()):
            abort(400)
        with lock:
            expires = pending.pop(state, 0)
            session.pop("oauth_state", None)
            if expires < time.monotonic() or not request.args.get("code") or request.args.get("error"):
                abort(400)
            payload = token_exchange({"grant_type": "authorization_code", "client_id": args.client_id,
                                      "client_secret": args.client_secret, "code": request.args["code"],
                                      "audience": AUDIENCES[args.region], "redirect_uri": f"https://{args.domain}/callback"})
            if not all(isinstance(payload.get(key), str) and payload[key] for key in ("access_token", "refresh_token")):
                raise SetupError("Tesla returned an incomplete token response")
            private_write(data_dir / "refresh_token", payload["refresh_token"])
            private_write(data_dir / "access_token", payload["access_token"])
            progress["authorized"] = True
        logger.info("OAuth authorization completed; tokens saved privately")
        return render_template("callback.html")

    @app.post("/shutdown")
    def finish():
        operator_required()
        with lock:
            if not progress["authorized"] or (args.mode != "reauth" and not progress["registered"]):
                raise SetupError("Complete the required setup steps first")
            private_write(data_dir / "setup_complete", "1\n")
            (data_dir / "setup_password").unlink(missing_ok=True)
        response = "Setup complete. The proxy is starting."
        threading.Timer(1, shutdown).start()
        return response

    return app


def main():
    parser = argparse.ArgumentParser()
    for name in ("client-id", "client-secret", "domain", "proxy-host"):
        parser.add_argument("--" + name, default=os.environ.get(name.upper().replace("-", "_")))
    parser.add_argument("--region", choices=AUDIENCES, default=os.environ.get("REGION"))
    parser.add_argument("--scopes", default=os.environ.get("SCOPES", DEFAULT_SCOPES))
    parser.add_argument("--key-file", default=os.environ.get("TESLA_KEY_FILE"))
    parser.add_argument("--mode", choices=("setup", "reauth"), default="setup")
    args = parser.parse_args()
    if not all((args.client_id, args.client_secret, args.domain, args.proxy_host, args.region)):
        parser.error("Missing required configuration")
    if not re.fullmatch(r"(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z][a-zA-Z0-9-]*", args.domain):
        parser.error("DOMAIN must be a fully qualified hostname without a scheme or port")
    if not {"openid", "offline_access"}.issubset(args.scopes.split()):
        parser.error("SCOPES must include openid and offline_access")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    # Werkzeug access logs contain callback query strings (authorization codes).
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    logger.info("Setup server starting. Read /data/setup_password privately to sign in.")
    if args.key_file and not Path(args.key_file).is_file():
        parser.error("TESLA_KEY_FILE must reference a readable private signing key")
    create_app(args).run(port=8099, debug=False, host="0.0.0.0")


if __name__ == "__main__":
    main()
