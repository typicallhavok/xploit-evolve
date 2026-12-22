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

## How a run works

1. **Refine** — an agent tightens the user's objective/constraints into an unambiguous spec (optional).
2. **Plan routes** — an agent proposes several distinct high-level approaches (e.g. "map the attack surface" vs. "probe input validation") so the population doesn't converge on one idea.
3. **Seed** — one candidate script per route, generated in parallel.
4. **Evaluate** — each candidate runs in a sandboxed subprocess; an ensemble of evaluator agents scores its STDOUT/STDERR against the objective.
5. **Evolve** — the next generation is built from mutations, "next-step" iterations, and crossovers of the strongest candidates, with near-duplicates filtered out.
6. Repeat from step 4 until a target score is hit, a generation budget runs out, or too many generations in a row produce nothing viable.

## Run 1 — reflected XSS + missing security headers

Target: a small intentionally-vulnerable Flask app (reflected XSS in
`/search`, SQL injection in `/login`), tested through endpoints `/`,
`/login`, `/search` only, per the run's own constraints.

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
  time) and never retried as `GET` with query parameters — so the SQL
  injection actually present in `/login` went undetected this run. The
  evaluator agent flagged this gap itself in its own critique of the
  winning candidate, without being asked to.

Full run output (the evolved script, its execution trace, and every
evaluator's reasoning) is archived in
[`pentest-runs/2026-12-23-test_app/`](pentest-runs/2026-12-23-test_app/),
along with the exact config and target used.

## Infrastructure used for this run

All generation/evaluation calls were served by a self-hosted model rather
than a commercial API: `JonathanColetti/Qwen3.8-27B-Uncensored-GGUF`
(`Q8_0` quant), served via `llama.cpp`'s OpenAI-compatible `llama-server`
(built from source with CUDA) on an NVIDIA A100 80GB, deployed on
[Modal](https://modal.com). See `deploy/modal_llama_server.py`.

## Status

One target has been run end-to-end so far. `test_app/portal.py`,
`gallery.py`, `api_gateway.py`, and the Juice Shop/DVWA containers
(`test_app/docker-compose.yml`) are built and confirmed vulnerable, but not
yet run through the evolutionary loop.
