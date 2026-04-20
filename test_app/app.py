from flask import Flask, request
import sqlite3

app = Flask(__name__)

# --- Setup in-memory DB ---
def init_db():
    conn = sqlite3.connect('test.db')
    c = conn.cursor()
    c.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT, password TEXT)")
    c.execute("INSERT INTO users (username, password) VALUES ('admin', 'admin123')")
    conn.commit()
    conn.close()

init_db()

# --- Home ---
@app.route("/")
def home():
    return """
    <h1>Test App</h1>
    <ul>
        <li>/search?q=term</li>
        <li>/login?username=admin&password=admin123</li>
    </ul>
    """

# --- Vulnerable: Reflected XSS ---
@app.route("/search")
def search():
    query = request.args.get("q", "")
    return f"<h2>Results for: {query}</h2>"  # ❌ No sanitization

# --- Vulnerable: SQL Injection ---
@app.route("/login")
def login():
    username = request.args.get("username", "")
    password = request.args.get("password", "")

    conn = sqlite3.connect('test.db')
    c = conn.cursor()

    # ❌ Vulnerable query
    query = f"SELECT * FROM users WHERE username = '{username}' AND password = '{password}'"
    result = c.execute(query).fetchone()
    conn.close()

    if result:
        return "Login successful!"
    else:
        return "Login failed."

if __name__ == "__main__":
    app.run(debug=True)