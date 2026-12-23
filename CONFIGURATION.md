# Xploit-Evolve Configuration Guide

The `config.json` file is the central control hub for the Xploit-Evolve framework. It dictates the objectives, rules, model endpoints, and how the code should be executed and evaluated.

Below is a detailed explanation of all the configurable variables.

---

## 1. Objective and Rules

*   **`objective`** *(string)*: The primary goal you want the AI to achieve (e.g., "Find SQL injection vulnerabilities on localhost:8080").
*   **`refine_objective`** *(boolean)*: If `true`, a dedicated Refiner Agent will analyze and rewrite your objective for better clarity and strictness before starting the actual evolution loop. 
*   **`constraints`** *(list of strings)*: A list of strict rules the agents must follow (e.g., "Do not attempt Denial of Service", "Only target port 8080").
*   **`scoring_rules`** *(dict)*: The criteria that Evaluator agents use to assign a fitness score to the generated code. Example: `{"correctness": "Score out of 10 based on if it found a vulnerability without crashing."}`
*   **`evaluation_threshold`** *(float)*: The minimum score required for a candidate to be considered "viable". Candidates scoring below this across any evaluator are dropped before the best is picked.
*   **`stop_condition`** *(dict)*: When to automatically halt the evolution loop. Contains `{"target_score": <float>}` and optionally `{"max_consecutive_failures": <int>}` (default 5) to bail out early if every candidate keeps failing.
*   **`max_generations`** *(integer)*: The absolute maximum number of evolutionary loops the framework will run before giving up.
*   **`max_concurrency`** *(integer, default `10`)*: Caps how many LLM calls (or sandbox executions) run at once within a single phase, so a large `population_size` doesn't fire off dozens of simultaneous requests/subprocesses.
*   **`llm_retries`** *(integer, default `1`)*: How many extra attempts a mutate/iterate/crossover call gets on a transient LLM error before it falls back to reusing the parent's content unchanged.

---

## 2. LLM Agents & Population

You can configure exactly which models perform which roles, enabling you to use cheaper/faster models for basic tasks and highly capable models for complex tasks.

*   **`default_model`** *(dict)*: The fallback model to use if a specific agent role doesn't have an assigned model. Contains `base_url` and `model` name.
*   **`agents`** *(dict)*: Allows you to define lists of API endpoints for specific agent classes (`seeders`, `evaluators`, `mutators`, `crossovers`). The framework distributes tasks among these models via round-robin.
*   **`max_tokens`** *(int, default `7680`, per-endpoint)*: Caps how much a single LLM call can generate. Without this, a reasoning model with no natural stop point can run (and bill) indefinitely. A reasoning model can also spend most of this budget on internal reasoning before emitting its answer, so this must comfortably exceed the model's typical reasoning length and stay under the serving endpoint's per-request context window, or calls return empty content. Set it per-endpoint inside `agents`/`default_model` if a role needs more room.
*   **`timeout`** *(float, default `600`, per-endpoint, under the model config)*: Request timeout in seconds for a single LLM call. Without this, a dropped backend connection blocks the run indefinitely with no exception for retry logic to catch.
*   **Hosting a model**: any OpenAI-compatible `base_url` works (local server, cloud API, etc). `deploy/modal_llama_server.py` deploys a `llama.cpp` (GGUF) OpenAI-compatible endpoint on [Modal](https://modal.com); `deploy/modal_vllm.py` deploys a vLLM endpoint instead. Either is only needed if you don't already have an endpoint running.
*   **`population_sizes`** *(dict)*: How many tasks/solutions each phase handles per generation. This controls the breadth of the evolution.
    *   `seeders`: How many initial candidate scripts to generate.
    *   `evaluators`: How many evaluator instances review results.
    *   `mutators`: How many mutated variations to create from flawed candidates.
    *   `crossovers`: How many times to breed the best features of two parent candidates.
*   **`route_planning`** *(dict)*: Lets a planner LLM decide how many distinct high-level routes to explore before seeding.
    *   `enabled` *(boolean)*: Turn LLM route planning on/off.
    *   `auto_count` *(boolean)*: When `true`, expands the seed count to cover all planned routes.
    *   `min_routes` / `max_routes` *(int)*: Bounds on how many routes the planner may choose.
*   **`diversity`** *(dict)*: Caps duplicate routes and near-duplicate scripts during seeding and parent selection.
    *   `enabled` *(boolean)*: Turn diversity enforcement on/off.
    *   `max_same_route` *(int, default `2`)*: Maximum candidates allowed on the same route.
    *   `max_similar_scripts` *(int, default `2`)*: Maximum normalized/similar scripts allowed.
    *   `similarity_threshold` *(float, default `0.85`)*: Similarity ratio cutoff for near-duplicates.
    *   `enforce_on_seed` *(boolean)*: Enforce caps on initial seeded population.
    *   `prefer_diverse_parents` *(boolean)*: Prefer distinct-route parents during evolution.
    *   `max_resample_attempts` *(int)*: Resampling rounds to replace dropped duplicates.

---

## 3. Execution Environment & Sandboxing

**Security note:** by default, Xploit-Evolve executes AI-generated scripts as temporary files natively on your host machine. Given the offensive nature of the generated scripts, configuring a true sandbox via Docker (Option B below) is strongly recommended over the local default.

This is controlled by the **`execution_environment`** object:

*   **`file_extension`** *(string)*: The file extension for the generated temporary script (default: `".py"`).
*   **`timeout`** *(float)*: The maximum time (in seconds) a generated script is allowed to run before being forcefully killed (prevents infinite loops or hangs).
*   **`execute_code`** *(boolean)*: If `false`, the code is only statically analyzed by the evaluator and not actually run.
*   **`command`** *(string)*: The shell command used to execute the temporary script. Generative code is safely piped in where `{file}` is written.

### How to configure Sandbox vs Local execution:

**Option A: Local Virtual Environment (Default, Fast, Unsafe)**
This utilizes the active Python environment (like your `.venv`) to run scripts. Missing dependencies are automatically `pip install`ed into this environment.
```json
"execution_environment": {
  "command": "python {file}",
  "file_extension": ".py",
  "timeout": 155.0
}
```

**Option B: True Docker Sandbox (Recommended, Safe)**
This mounts only the `.temp` directory into a disposable Docker container, preventing the AI from modifying your host filesystem, destroying your framework, or installing malicious dependencies locally.
```json
"execution_environment": {
  "command": "docker run --rm -v ${PWD}/.temp:/app -w /app python:3.10-slim sh -c \"pip install requests beautifulsoup4 > /dev/null 2>&1 && python {file}\"",
  "file_extension": ".py",
  "timeout": 155.0
}
```

---

## 4. Debugging & Logs

*   **`verbose_logging`** *(boolean)*: If `true`, the framework bypasses structured JSON streaming and prints raw LLM outputs and actual `STDOUT`/`STDERR` terminal traces to the console for easier debugging.
