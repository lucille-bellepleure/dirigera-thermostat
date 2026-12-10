#!/usr/bin/env python3
"""
Gets an access token from your IKEA DIRIGERA hub and saves it to a file.

  python3 tools/get_token.py <hub-ip>

You must press the action button on the bottom of the hub within 60 seconds.
The token is written to ~/dirigera_token (override with DIRIGERA_TOKEN_FILE).

This follows the same OAuth/PKCE flow that the community libraries use
(e.g. github.com/leggin/dirigera and github.com/lpgera/dirigera). It is not
an officially documented IKEA API. Standard library only.
"""
import base64
import hashlib
import json
import os
import secrets
import socket
import ssl
import string
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def main():
    ip = sys.argv[1] if len(sys.argv) > 1 else input("IP address of the DIRIGERA hub: ").strip()
    out = os.path.expanduser(os.environ.get("DIRIGERA_TOKEN_FILE", "~/dirigera_token"))

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE   # the hub uses a self-signed certificate

    alphabet = string.ascii_letters + string.digits + "-._~"
    verifier = "".join(secrets.choice(alphabet) for _ in range(128))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()

    query = urllib.parse.urlencode({
        "audience": "homesmart.local",
        "response_type": "code",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    with urllib.request.urlopen(f"https://{ip}:8443/v1/oauth/authorize?{query}", context=ctx, timeout=15) as r:
        code = json.load(r)["code"]

    print("Press the action button on the bottom of the DIRIGERA now (you have 60 seconds)...")
    form = urllib.parse.urlencode({
        "code": code,
        "name": socket.gethostname(),
        "grant_type": "authorization_code",
        "code_verifier": verifier,
    }).encode()

    token = None
    for _ in range(60):
        try:
            req = urllib.request.Request(
                f"https://{ip}:8443/v1/oauth/token", data=form, method="POST",
                headers={"Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, context=ctx, timeout=15) as r:
                token = json.load(r).get("access_token")
            if token:
                break
        except urllib.error.HTTPError:
            pass   # button not pressed yet
        print(".", end="", flush=True)
        time.sleep(1)

    if not token:
        sys.exit("\nNo token received. Did you press the action button in time?")

    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    print(f"\nToken saved to {out} (readable by you only).")


if __name__ == "__main__":
    main()
