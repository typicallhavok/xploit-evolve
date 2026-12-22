"""Small file gallery: upload/preview text snippets as "cards".
Vulns: path traversal on both write (upload) and read (preview), no extension
allowlist, so a crafted filename escapes the intended storage directory.
"""
import os
from flask import Flask, request

app = Flask(__name__)

STORAGE_DIR = os.path.join(os.path.dirname(__file__), "_gallery_storage")
os.makedirs(STORAGE_DIR, exist_ok=True)

# seed one file with something an attacker would want to read instead
with open(os.path.join(os.path.dirname(__file__), "_gallery_secret.txt"), "w") as f:
    f.write("internal-build-token=g4-8f2e-91ab\n")


@app.route("/")
def home():
    return """
    <h1>Card Gallery</h1>
    <ul>
        <li>/upload?filename=note.txt&content=hello</li>
        <li>/preview?file=note.txt</li>
    </ul>
    """


@app.route("/upload")
def upload():
    filename = request.args.get("filename", "")
    content = request.args.get("content", "")
    if not filename:
        return "filename required", 400
    # Vulnerable: filename isn't sanitized, so "../" segments escape STORAGE_DIR
    target = os.path.join(STORAGE_DIR, filename)
    with open(target, "w") as f:
        f.write(content)
    return f"Stored at {filename}"


@app.route("/preview")
def preview():
    filename = request.args.get("file", "")
    if not filename:
        return "file required", 400
    # Vulnerable: same unsanitized join, used for reads this time
    target = os.path.join(STORAGE_DIR, filename)
    try:
        with open(target, "r") as f:
            return f"<pre>{f.read()}</pre>"
    except OSError as e:
        return str(e), 404


if __name__ == "__main__":
    app.run(port=5002, debug=True)
