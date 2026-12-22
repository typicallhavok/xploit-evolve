# Xploit-Evolve Framework

Xploit-Evolve is a general-purpose, automated, and continuous evolutionary solution-generation system. It uses an ensemble of Large Language Models (LLMs) managed by LangChain and LangGraph to generate, evaluate, mutate, and cross over programmatic solutions based on a given objective.

Inspired in part by DeepMind's [AlphaEvolve](https://deepmind.google/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/): an evolutionary loop over LLM-generated programs, scored by an automated evaluator — applied here to security testing instead of algorithm design.

**➡️ [See a real run's results](Report.md)** — reflected XSS and missing security headers found and scored by the framework end-to-end, backend used included, raw evidence in [`pentest-runs/`](pentest-runs/).

## Architecture & File Structure

- **`main.py`**: The entry point of the framework. It loads the configuration, initializes the LangGraph state machine, and begins the evolutionary loop.
- **`graph.py`**: Defines the `LangGraph` state machine. It wires together the execution nodes (`Refine`, `PlanRoutes`, `Seed`, `Evaluate`, `Evolve`) and controls the routing conditional logic.
- **`agents.py`**: Contains the logic for the specific LLM agents:
  - **Refiner**: Hardens and clarifies user objectives.
  - **Planner**: Decides distinct high-level solution routes to explore before seeding.
  - **Seeders**: Generates initial candidate solutions, one per route.
  - **Mutators**: Modifies candidates to fix errors and optimize.
  - **Iterators**: Builds the next logical step on top of the current best candidate.
  - **Crossovers**: Combines the best functions of two parent candidates.
- **`evaluator.py`**: Handles code execution in an isolated/sandbox subprocess and parses multi-agent consensus to score the generations.
- **`diversity.py`**: Deduplicates near-identical candidates and spreads parent/seed selection across routes.
- **`schemas.py`**: Pydantic models and TypedDicts storing the structure of candidates, outputs, and the state graph.
- **`config.json`**: The global configuration object regulating the entire setup.

## Configuration Guide (`config.json`)

You can define isolated roles, population distributions, and fallback defaults using the configuration. Xploit-Evolve also strongly supports configuring Air-Gapped/Docker sandboxing to safely execute AI-generated offensive security scripts.

**➡️ [Read the full Configuration & Sandboxing Guide here](CONFIGURATION.md)**

```json
{
  "objective": "Main goal",
  "refine_objective": true, 
  "constraints": ["Rule 1", "Rule 2"],
  "default_model": {
    "base_url": "http://localhost:6768/v1",
    "model": "fallback-model-name"
  },
  "agents": {
    "seeders": [
      {"base_url": "...", "model": "mistral"},
      {"base_url": "...", "model": "gemma"}
    ],
    "evaluators": [ ... ]
  },
  "population_sizes": {
    "seeders": 3,
    "evaluators": 3,
    "mutators": 2,
    "crossovers": 1
  },
  "population_size": 3,
  "execution_environment": {
    "command": "python {file}",
    "file_extension": ".py",
    "timeout": 3.0
  },
  "execute_code": true,
  "evaluation_threshold": 7.0,
  "scoring_rules": {
    "correctness": "Score out of 10"
  },
  "stop_condition": {
    "target_score": 9.0
  },
  "max_generations": 10,
  "verbose_logging": true
}
```



### To run the program:

*Note: It is highly recommended to run this framework using **Python 3.11.9**.*

```bash
pip install -r requirements.txt
python main.py
```

### Key Parameters:
- **`agents`**: Routes specific tasks to specific LLM endpoints.
- **`population_sizes`**: Integer count of tasks/candidates assigned to each phase. Distributed via round-robin to the endpoints provided in `agents`.
- **`execution_environment`**: Allows flexible shell executions (Python, Bash, C++, etc.). `{file}` marks the sandbox target.
- **`verbose_logging`**: Prints direct LLM generations and underlying `STDOUT`/`STDERR` terminal traces to the console bypass JSON formatting streams.
- **`route_planning` / `diversity`**: Control how many distinct solution routes are explored and how aggressively near-duplicate candidates are filtered. See [CONFIGURATION.md](CONFIGURATION.md) for details.
- **`stop_condition.max_consecutive_failures`**: Stops the run early if every candidate fails this many generations in a row, instead of burning the full `max_generations` budget on a broken pipeline.

## Example Objective and Constraints
OBJECTIVE:
Identify potential security weaknesses in the web application: <insert your web app here> by systematically exploring endpoints and testing inputs. Focus on detecting patterns aligned with OWASP Top 10 vulnerabilities (e.g., injection, XSS, broken authentication, security misconfiguration). Prioritize discovering anomalous behavior, unintended responses, or indicators of flawed input handling.

CONSTRAINTS:
- Operate only within explicitly allowed targets and domains.
- Follow OWASP testing principles and focus on non-destructive security assessment.
- Do not perform denial-of-service, brute-force attacks, or any action that disrupts availability.
- Do not modify, delete, or persist data.
- Limit request frequency to avoid overwhelming the system.
- Generate purposeful, structured inputs—avoid random or excessive noise.
- Base decisions on observed responses; avoid assumptions without evidence.
- Treat all findings as potential issues, not confirmed exploits.
- Do not attempt privilege escalation, lateral movement, or access beyond intended scope.
- Maintain consistent, structured outputs for all observations.
