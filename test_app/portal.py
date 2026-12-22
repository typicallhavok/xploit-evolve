"""Small notes portal: in-memory users + notes.
Vulns: IDOR on note lookup (no ownership check), stored XSS on note render.
"""
from flask import Flask, request

app = Flask(__name__)

users = {"alice": "alice123", "bob": "bobpass"}
# note_id -> {"owner": username, "content": raw html}
notes = {
    1: {"owner": "alice", "content": "Buy groceries"},
    2: {"owner": "bob", "content": "Bob's private reminder: rotate the server key"},
}
_next_id = 3


@app.route("/")
def home():
    return """
    <h1>Notes Portal</h1>
    <ul>
        <li>/login?username=alice&password=alice123</li>
        <li>/notes/1?username=alice</li>
        <li>/notes?username=alice&content=hello (create)</li>
    </ul>
    """


@app.route("/login")
def login():
    username = request.args.get("username", "")
    password = request.args.get("password", "")
    if users.get(username) == password:
        return f"Welcome {username}, your session token is: {username}"
    return "Invalid credentials", 401


@app.route("/notes/<int:note_id>")
def get_note(note_id):
    # Vulnerable: no check that request's username matches notes[note_id]["owner"]
    requester = request.args.get("username", "")
    note = notes.get(note_id)
    if not note:
        return "Not found", 404
    # Vulnerable: content rendered unescaped (stored XSS if attacker-controlled content is viewed)
    return f"<h2>Note {note_id} (owner: {note['owner']})</h2><div>{note['content']}</div>"


@app.route("/notes", methods=["GET"])
def create_note():
    global _next_id
    username = request.args.get("username", "")
    content = request.args.get("content", "")
    if username not in users:
        return "Unknown user", 401
    note_id = _next_id
    notes[note_id] = {"owner": username, "content": content}
    _next_id += 1
    return f"Created note {note_id}"


if __name__ == "__main__":
    app.run(port=5001, debug=True)
