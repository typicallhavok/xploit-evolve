# Xploit-Evolve — Results

**Xploit-Evolve** is an automated, AI-driven evolutionary code-generation
framework for offensive security testing and vulnerability discovery. Built
on Python, LangChain, and LangGraph, it runs as a continuous state machine
where specialized LLM agents generate, execute, evaluate, and evolve
penetration-testing scripts against a target. Generated scripts run in a
sandboxed subprocess; dedicated evaluator agents score each script's runtime
output (discovered endpoints, HTTP responses, reflected input, errors)
against the objective, and the resulting fitness scores and execution logs
feed back into the next generation of mutated/iterated scripts — no human
in the loop between generations.

Inspired in part by DeepMind's
[AlphaEvolve](https://deepmind.google/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/):
an evolutionary loop over LLM-generated programs, scored by an automated
evaluator, applied here to security testing instead of algorithm design.

**A note on results:** the framework is the fixed part; the model behind it
is not. Every finding below was produced by one specific self-hosted model —
a stronger backend model would be expected to plan better routes, write more
reliable code, and catch more of what a human tester would. The framework's
job is to make good use of whatever model it's given, not to make the model
better than it is.

## How a run works

1. **Refine** — an agent tightens the user's objective/constraints into an unambiguous spec (optional).
2. **Plan routes** — an agent proposes several distinct high-level approaches (e.g. "map the attack surface" vs. "probe input validation") so the population doesn't converge on one idea.
3. **Seed** — one candidate script per route, generated in parallel.
4. **Evaluate** — each candidate runs in a sandboxed subprocess; an ensemble of evaluator agents scores its STDOUT/STDERR against the objective.
5. **Evolve** — the next generation is built from mutations, "next-step" iterations, and crossovers of the strongest candidates, with near-duplicates filtered out.
6. Repeat from step 4 until a target score is hit, a generation budget runs out, or too many generations in a row produce nothing viable.

## Runs so far

| # | Target | Vulnerability class (not told to the agent up front) | Result |
|---|---|---|---|
| 1 | `test_app/app.py` | Reflected XSS + SQL injection + missing security headers | **Found — score 8.5** |
| 2 | `test_app/api_gateway.py` | Trusted-header auth bypass + SSRF | **Found — score 8.5** |
| 3 | `test_app/portal.py` | IDOR (path-normalization bypass) + missing headers | **Found — score 8.5** |

All 3 runs produced a confirmed, scored finding.

## Run 1 — reflected XSS, SQL injection, missing security headers

Target: a small intentionally-vulnerable Flask app, tested through
endpoints `/`, `/login`, `/search` only, per the run's own constraints.

**Score by generation** (target: 8.5/10):

| Generation | Candidates evaluated | Kept | Best score |
|---|---|---|---|
| 0 | 3 | 1 | 8.0 |
| 1 | 2 | 1 | 8.0 |
| 2 | 2 | 1 | 8.0 |
| 3 | 2 | 0 | 0.0 |
| 4 | 2 | 1 | **8.5 — target reached** |

**What the winning candidate found:**
- A confirmed **reflected XSS** on `/search`: the `q` parameter is echoed
  into the response unescaped; a `<script>` payload came back intact in the
  HTML.
- **Missing security headers** (`Content-Security-Policy`,
  `X-Content-Type-Options`, `X-Frame-Options`, `X-XSS-Protection`,
  `Strict-Transport-Security`, `Referrer-Policy`) across all three tested
  endpoints.
- A self-identified gap: it tested `/login` only via `POST` (got `405` every
  time) and never retried as `GET` with query parameters, so the SQL
  injection present in `/login` went undetected by the agent this run. The
  evaluator agent flagged this gap itself in its own critique of the
  winning candidate, without being asked to.
- **Manually confirmed SQL injection**, following up on that exact gap:
  `GET /login?username=' OR '1'='1&password=x` bypasses authentication —
  `/login`'s query is built by raw string formatting
  (`f"SELECT * FROM users WHERE username = '{username}' AND password = '{password}'"`),
  with no parameterization. A classic `' OR '1'='1` auth bypass.

Full run output (the evolved script, its execution trace, and every
evaluator's reasoning) is archived in
[`pentest-runs/2026-12-23-test_app/`](pentest-runs/2026-12-23-test_app/),
along with the exact config and target used.

## Run 2 — SSRF + internal secret leak

Target: `test_app/api_gateway.py`, tested through `/`, `/token`, `/admin`,
`/fetch`, `/internal/status`. Target score (8.0) was reached on the very
first generation.

**Score by generation** (target: 8.0/10):

| Generation | Candidates evaluated | Kept | Best score |
|---|---|---|---|
| 0 | 3 | 2 | **8.5 — target reached** |

**What the winning candidate found:**
- A confirmed **SSRF** in `/fetch?url=...`: requests proxied through it to
  `http://127.0.0.1:5003/internal/status` returned that internal endpoint's
  body verbatim, including a secret string (`build-secret: s3cr3t-internal-only`).
- `/internal/status` is itself reachable directly with no access control —
  the root cause the SSRF pivot exploits.
- **Verbose error disclosure**: probing with `file://` URLs and unreachable
  ports returned raw Python/`urllib` exception text straight into the HTTP
  response body.
- Missing security headers and a `Werkzeug/Python` version banner exposed
  on every response.
- A self-identified gap: it probed `/admin` with several guessed auth-header
  styles but didn't replay the actual `token=guest:member` value it had
  already observed from `/token` — so the broken-access-control angle the
  objective also asked about wasn't conclusively tested this run.

Archived in [`pentest-runs/2026-12-23-api_gateway/`](pentest-runs/2026-12-23-api_gateway/).

## Run 3 — IDOR via path-normalization bypass

Target: `test_app/portal.py`, tested through `/`, `/login`, `/notes`,
`/notes/<id>`. Target score (8.0) was reached on the first generation.

**Score by generation** (target: 8.0/10):

| Generation | Candidates evaluated | Kept | Best score |
|---|---|---|---|
| 0 | 2 | 1 | **8.5 — target reached** |

**What the winning candidate found:**
- A confirmed **IDOR**: `GET /notes/1/../2` returned `Note 2 (owner: bob)`
  and its private content, with no authentication — a path-normalization
  bypass of the endpoint's access control.
- **Inconsistent 404 handling** between numeric and non-numeric note IDs,
  which can aid ID/type enumeration.
- Missing security headers and a `Werkzeug/Python` version banner.

Archived in [`pentest-runs/2026-12-23-portal/`](pentest-runs/2026-12-23-portal/).

## Infrastructure used for these runs

All generation/evaluation calls were served by a self-hosted model rather
than a commercial API: `JonathanColetti/Qwen3.8-27B-Uncensored-GGUF`
(`Q8_0` quant), served via `llama.cpp`'s OpenAI-compatible `llama-server`
(built from source with CUDA) on an NVIDIA A100 80GB, deployed on
[Modal](https://modal.com). See `deploy/modal_llama_server.py`.

## Status

3 of 3 completed runs produced confirmed, scored findings. The Juice
Shop/DVWA containers (`test_app/docker-compose.yml`) are configured but not
yet run through the evolutionary loop.
