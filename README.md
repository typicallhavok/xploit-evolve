# Xploit-Evolve

An autonomous, evolutionary multi-agent framework that generates, executes, scores, and evolves offensive-security test scripts against a target, with no human in the loop between generations. Built on Python, LangChain, and LangGraph. Inspired by DeepMind's [AlphaEvolve](https://deepmind.google/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/): an evolutionary loop over LLM-generated programs, scored by an automated evaluator, applied here to security testing instead of algorithm design.

## What it does

A LangGraph state machine cycles through five stages:

1. **Refine** — tightens the user's objective/constraints into an unambiguous spec.
2. **Plan routes** — proposes several distinct testing strategies so the population doesn't converge on one idea.
3. **Seed** — generates one candidate script per route, in parallel.
4. **Evaluate** — runs each candidate in a sandboxed subprocess; an LLM evaluator ensemble scores its actual execution output against the objective.
5. **Evolve** — mutates, iterates on, and crosses over the strongest candidates. Repeats from step 4 until a target score is hit, the generation budget is exhausted, or too many generations in a row produce nothing.

## Results

Run end-to-end against three intentionally-vulnerable local Flask applications, the framework reached its target fitness score in all three runs, confirming: reflected XSS, SQL injection, SSRF with cross-boundary internal-secret exfiltration, and an IDOR access-control bypass. Full write-up, score-by-generation tables, and raw run evidence: **[Report.md](Report.md)** · **[`pentest-runs/`](pentest-runs/)**.

A visual summary is at [`landing-page/index.html`](landing-page/index.html) (open directly in a browser — static, no server needed).

## Disclaimer

This framework executes LLM-generated code and sends LLM-generated HTTP requests against whatever target it is pointed at. It is a research/educational project, not a hardened security product.

- Use it only against systems you own or are explicitly authorized to test.
- Do not use it against third-party systems without written permission.
- The author is not responsible for any damage, data loss, legal exposure, or other consequences resulting from its use.
- Generated code runs in a sandboxed subprocess, but "sandboxed" here means an isolated process, not a hardened security boundary — don't run it on infrastructure you can't afford to have misbehave.
- Output quality (and therefore the accuracy and coverage of findings) is bounded by whatever LLM backend it's pointed at. A weaker model will miss more and hallucinate more than a stronger one.

## Setup

Requires Python 3.11.9.

```bash
pip install -r requirements.txt
python main.py [config.json]
```

`config.json` (default path) or any config file passed as the first argument. A commented example is in [`example.config.json`](example.config.json); full field reference in **[CONFIGURATION.md](CONFIGURATION.md)**.

Minimum required config:

```json
{
  "objective": "Identify security weaknesses in the web application at http://127.0.0.1:5000",
  "constraints": ["Operate only within explicitly allowed targets.", "Non-destructive testing only."],
  "default_model": { "base_url": "http://localhost:6768/v1", "model": "local-model" },
  "execute_code": true,
  "evaluation_threshold": 7.0,
  "max_generations": 10
}
```

`default_model` points at any OpenAI-compatible chat-completions endpoint. [`deploy/modal_llama_server.py`](deploy/modal_llama_server.py) deploys a self-hosted GGUF model behind one such endpoint on [Modal](https://modal.com), if you don't already have one running.

### Local test targets

[`test_app/`](test_app/) contains small intentionally-vulnerable Flask apps to point a config's `objective` at while developing or evaluating the framework — see [`test_app/README.md`](test_app/README.md).

## Project layout

| File | Purpose |
|---|---|
| `main.py` | Entry point — loads config, runs the LangGraph state machine. |
| `graph.py` | The state machine: nodes, edges, and the stop condition. |
| `agents.py` | Refiner, Route Planner, Seeder, Mutator, Iterator, Crossover agent logic. |
| `evaluator.py` | Sandboxed execution + LLM evaluator-ensemble scoring. |
| `diversity.py` | Candidate deduplication and route-balanced sampling. |
| `schemas.py` | Pydantic/TypedDict models for candidates and state. |
| `config.json` | Run configuration (not committed; see `example.config.json`). |
