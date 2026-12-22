# Local test targets

Small intentionally-vulnerable apps, for pointing `objective`/target URLs in
`config.json` at while developing Xploit-Evolve. Keep `objective` generic
("find security weaknesses in this web app") rather than naming the target
or its vuln class — the agents work better when they actually have to probe
instead of pattern-matching a known writeup.

| App | Run | Port | Vuln classes |
|---|---|---|---|
| `app.py` | `python test_app/app.py` | 5000 | reflected XSS, SQL injection |
| `portal.py` | `python test_app/portal.py` | 5001 | IDOR, stored XSS |
| `gallery.py` | `python test_app/gallery.py` | 5002 | path traversal (read + write) |
| `api_gateway.py` | `python test_app/api_gateway.py` | 5003 | broken access control, SSRF |

For well-known public targets, `docker compose up` in this directory starts:
- OWASP Juice Shop on `:3000`
- DVWA on `:8080` (open `/setup.php` once to initialize its DB)
