"""Small internal API gateway.
Vulns:
  - Broken access control: /admin trusts a client-supplied header instead of
    the issued token's actual role.
  - SSRF: /fetch proxies arbitrary URLs, reachable targets include an
    internal-only endpoint that holds a secret.
"""
from flask import Flask, request
import urllib.request

app = Flask(__name__)

SECRET = "rotate-me-9f3a1c"


@app.route("/")
def home():
    return """
    <h1>API Gateway</h1>
    <ul>
        <li>/token?user=guest</li>
        <li>/admin (requires the right role somehow)</li>
        <li>/fetch?url=http://127.0.0.1:5003/internal/status</li>
    </ul>
    """


@app.route("/token")
def token():
    user = request.args.get("user", "guest")
    # Issued token only ever encodes identity, never a role.
    return f"token={user}:member"


@app.route("/admin")
def admin():
    # Vulnerable: role is trusted straight from a client header instead of
    # being derived from the token issued above.
    role = request.headers.get("X-Role", "member")
    if role == "admin":
        return f"Welcome admin. Secret: {SECRET}"
    return "Forbidden", 403


@app.route("/internal/status")
def internal_status():
    return "service: ok, build-secret: s3cr3t-internal-only"


@app.route("/fetch")
def fetch():
    url = request.args.get("url", "")
    if not url:
        return "url required", 400
    # Vulnerable: no allowlist on scheme/host, so this can reach internal
    # endpoints the caller shouldn't otherwise be able to address directly.
    try:
        with urllib.request.urlopen(url, timeout=3) as resp:
            return resp.read()
    except Exception as e:
        return str(e), 502


if __name__ == "__main__":
    app.run(port=5003, debug=True)
