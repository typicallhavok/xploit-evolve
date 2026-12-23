import uuid
import os
import random
import asyncio
from typing import Dict, Any, List, Optional, Tuple
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import JsonOutputParser
from pydantic import BaseModel, Field
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import ChatOpenAI
from schemas import Candidate
from diversity import (
    enforce_diversity,
    extract_code_block,
    get_diversity_config,
    normalize_route,
)

def get_concurrency_limit(config: Dict[str, Any]) -> int:
    return max(1, int(config.get("max_concurrency", 10)))

async def bounded_gather(coros, limit: int, return_exceptions: bool = False):
    """asyncio.gather, but caps how many of the given coroutines run at once
    so a large population doesn't fire off dozens of simultaneous LLM calls
    or subprocesses at once."""
    sem = asyncio.Semaphore(limit)

    async def _run(coro):
        async with sem:
            return await coro

    return await asyncio.gather(*(_run(c) for c in coros), return_exceptions=return_exceptions)

async def _ainvoke_with_retry(chain, params: Dict[str, Any], retries: int = 1):
    """Retry a chain invocation a couple times before giving up, so a single
    transient LLM error doesn't fall back to silently duplicating a parent
    candidate."""
    last_exc: Optional[Exception] = None
    for _ in range(retries + 1):
        try:
            return await chain.ainvoke(params)
        except Exception as e:
            last_exc = e
    raise last_exc

def get_agent_configs(config: Dict[str, Any], role: str) -> List[Dict[str, Any]]:
    agents = config.get("agents", {})
    role_configs = agents.get(role, [])
    if not role_configs:
        default = config.get("default_model")
        if default:
            role_configs = [default]
        else:
            role_configs = [{"base_url": "http://localhost:6768/v1", 
                             "model": "local-model"}]
    return role_configs

def get_population_size(config: Dict[str, Any], role: str) -> int:
    pop_sizes = config.get("population_sizes", {})
    if role in pop_sizes:
        return pop_sizes[role]
    return config.get("population_size", 3)

def distribute_tasks(endpoints: List[Any], total_tasks: int) -> List[tuple[Any, int]]:
    """Splits an integer number of tasks as evenly as possible across a list of endpoints."""
    if not endpoints or total_tasks <= 0:
        return []
    base = total_tasks // len(endpoints)
    remainder = total_tasks % len(endpoints)
    
    distribution = []
    for i, ep in enumerate(endpoints):
        tasks = base + (1 if i < remainder else 0)
        if tasks > 0:
            distribution.append((ep, tasks))
    return distribution

def get_llm(llm_config=None) -> BaseChatModel:
    llm_config = llm_config or {}
    base_url = llm_config.get("base_url", "http://localhost:6768/v1")
    model = llm_config.get("model", "local-model")
    temperature = float(llm_config.get("temperature", 0.7))
    # ponytail: a reasoning model with no cap can burn/bill forever without
    # ever reaching a stop token. A reasoning model can spend most of this on
    # reasoning_content before emitting the actual answer, so this needs to
    # comfortably exceed typical reasoning length, not just "code" length.
    # Must also stay under the server's per-slot context window or every
    # call gets truncated before producing real content. Raise per-role via
    # llm_config if a task still comes back empty.
    max_tokens = int(llm_config.get("max_tokens", 7680))

    api_key = llm_config.get("api_key")
    if not api_key and llm_config.get("api_key_env"):
        api_key = os.getenv(llm_config["api_key_env"])
    if not api_key:
        api_key = os.getenv("OPENAI_API_KEY", "not-needed-for-local")

    return ChatOpenAI(
        base_url=base_url,
        model=model,
        openai_api_key=api_key,
        temperature=temperature,
        max_tokens=max_tokens,
        # ponytail: a dropped/hung backend connection (seen on Modal cold-start
        # churn) otherwise blocks forever with no exception for the retry logic
        # to catch. Generous cap since legitimate calls here take minutes.
        timeout=float(llm_config.get("timeout", 600)),
    )

class RefineOutput(BaseModel):
    refined_objective: str = Field(description="The refined, unambiguous, and clear objective for generation.")
    refined_constraints: List[str] = Field(description="The updated list of programmatic code generation constraints.")

class RouteSpec(BaseModel):
    name: str = Field(description="Short snake_case identifier for this distinct route/strategy.")
    description: str = Field(description="Brief high-level description of how this route differs from the others.")

class RoutePlanOutput(BaseModel):
    route_count: int = Field(description="Number of distinct routes chosen within the configured min/max range.")
    routes: List[RouteSpec] = Field(description="List of distinct high-level solution routes to explore.")

DEFAULT_ROUTE_PLANNING_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "auto_count": True,
    "min_routes": 2,
    "max_routes": 6,
}

def get_route_planning_config(config: Dict[str, Any]) -> Dict[str, Any]:
    merged = DEFAULT_ROUTE_PLANNING_CONFIG.copy()
    user_cfg = config.get("route_planning", {})
    if isinstance(user_cfg, dict):
        merged.update(user_cfg)
    min_r = max(1, int(merged.get("min_routes", 2)))
    max_r = max(min_r, int(merged.get("max_routes", 6)))
    merged["min_routes"] = min_r
    merged["max_routes"] = max_r
    return merged

def _fallback_routes(min_routes: int) -> List[Dict[str, str]]:
    defaults = [
        {
            "name": "baseline_surface_mapping",
            "description": "Start by cataloging observable structure, interfaces, and baseline responses.",
        },
        {
            "name": "input_validation_analysis",
            "description": "Focus on how inputs, parameters, and state transitions are parsed and validated.",
        },
        {
            "name": "configuration_and_headers_review",
            "description": "Examine configuration posture, metadata, and defensive controls.",
        },
        {
            "name": "logic_and_flow_inspection",
            "description": "Trace control flow, authentication/session boundaries, and error handling paths.",
        },
    ]
    return defaults[:max(1, min_routes)]

async def plan_routes(config: Dict[str, Any]) -> List[Dict[str, str]]:
    rp_cfg = get_route_planning_config(config)
    if not rp_cfg["enabled"]:
        return []

    min_r = rp_cfg["min_routes"]
    max_r = rp_cfg["max_routes"]

    ensemble = get_agent_configs(config, "planners")
    llm_config = random.choice(ensemble) if ensemble else None
    llm = get_llm(llm_config)
    parser = JsonOutputParser(pydantic_object=RoutePlanOutput)

    prompt = ChatPromptTemplate.from_messages([
        (
            "system",
            "You are a strategy planner for an evolutionary evaluation framework. "
            "Given an objective and constraints, decide how many distinct high-level analytical "
            "or implementation routes make sense (between {min_routes} and {max_routes}), and define each route. "
            "Each route must be conceptually distinct to avoid duplicate candidates. "
            "Keep descriptions high-level and conceptual. Output ONLY valid JSON without markdown wrapping.",
        ),
        (
            "user",
            "Objective: {objective}\nConstraints: {constraints}\n\nFormat instructions: {format_instructions}",
        ),
    ])

    chain = prompt | llm
    try:
        raw_res = await chain.ainvoke({
            "min_routes": min_r,
            "max_routes": max_r,
            "objective": config.get("objective", ""),
            "constraints": "\n".join(config.get("constraints", [])),
            "format_instructions": parser.get_format_instructions(),
        })
        if config.get("verbose_logging"):
            print(f"[PlanRoutes] Raw LLM output:\n{raw_res.content}\n")
        res = parser.invoke(raw_res)
        raw_routes = res.get("routes", []) if isinstance(res, dict) else []

        seen_names = set()
        routes: List[Dict[str, str]] = []
        for item in raw_routes:
            if not isinstance(item, dict):
                continue
            name = normalize_route(item.get("name", ""))
            desc = str(item.get("description", "")).strip()
            if name in seen_names or not desc:
                continue
            seen_names.add(name)
            routes.append({"name": name, "description": desc})
            if len(routes) >= max_r:
                break

        if len(routes) < min_r:
            for fb in _fallback_routes(min_r):
                if fb["name"] not in seen_names:
                    routes.append(fb)
                    seen_names.add(fb["name"])
                if len(routes) >= min_r:
                    break
        return routes
    except Exception as e:
        if config.get("verbose_logging"):
            print(f"[PlanRoutes] Planning failed ({e}), using fallback routes.")
        return _fallback_routes(min_r)

async def refine_objective(config: Dict[str, Any]) -> tuple[str, List[str]]:
    ensemble = get_agent_configs(config, "refiners")
    llm_config = random.choice(ensemble) if ensemble else None
    llm = get_llm(llm_config)
    parser = JsonOutputParser(pydantic_object=RefineOutput)
    
    prompt = ChatPromptTemplate.from_messages([
        ("system", "You are an expert prompt and task engineer. Your goal is to take a given objective and list of constraints and turn them into an unambiguous, strict, extremely clear set of technical requirements for AI code generation models. If the user provided no constraints, you must generate comprehensive, strict, programmatic constraints yourself based on best practices. Never change the ultimate goal, only improve the clarity and rigor. Format your answer ONLY as raw valid JSON without markdown wrapping."),
        ("user", "Objective: {objective}\nConstraints: {constraints}\n\nFormat instructions: {format_instructions}")
    ])
    
    chain = prompt | llm
    
    try:
        raw_res = await chain.ainvoke({
            "objective": config.get("objective"),
            "constraints": "\n".join(config.get("constraints", [])),
            "format_instructions": parser.get_format_instructions()
        })
        if config.get("verbose_logging"):
            print(f"[Refine] Raw LLM output:\n{raw_res.content}\n")
        res = parser.invoke(raw_res)
        return res["refined_objective"], res["refined_constraints"]
    except Exception:
        print("Warning: Objective refinement failed, falling back to original.")
        return config.get("objective", ""), config.get("constraints", [])

async def _generate_seed_candidate(
    llm_config: Dict[str, Any],
    route: Dict[str, str],
    config: Dict[str, Any],
    avoid_routes: Optional[List[str]] = None,
) -> Optional[Candidate]:
    llm = get_llm(llm_config)
    avoid_note = ""
    if avoid_routes:
        avoid_note = (
            f"\nIMPORTANT: The following routes have reached their diversity cap and MUST NOT be duplicated: "
            f"{', '.join(avoid_routes)}. Follow your assigned route distinctly."
        )

    prompt = ChatPromptTemplate.from_messages([
        (
            "system",
            "You are an automated Python engineering agent operating in an evolutionary evaluation framework. "
            "Follow your assigned high-level route strictly so your solution explores a distinct approach. "
            "Assigned Route: {route_name}\n"
            "Route Focus: {route_description}\n"
            "{avoid_note}\n"
            "Print structured observations and results to STDOUT. "
            "Output ONLY raw executable Python code without markdown wrappers or JSON.",
        ),
        ("user", "Objective: {objective}\nConstraints: {constraints}"),
    ])

    chain = prompt | llm
    raw_res = await chain.ainvoke({
        "route_name": route["name"],
        "route_description": route["description"],
        "avoid_note": avoid_note,
        "objective": config.get("objective", ""),
        "constraints": "\n".join(config.get("constraints", [])),
    })
    if config.get("verbose_logging"):
        print(f"[Seed:{route['name']}] Raw LLM output:\n{raw_res.content}\n")
    if not isinstance(raw_res.content, str):
        return None
    cleaned = extract_code_block(raw_res.content)
    if not cleaned:
        return None
    return Candidate(
        id=str(uuid.uuid4()),
        content=cleaned,
        metadata={
            "route": normalize_route(route["name"]),
            "route_description": route["description"],
            "type": "seed",
        },
    )

async def seed_population_with_report(
    config: Dict[str, Any],
    planned_routes: Optional[List[Dict[str, str]]] = None,
) -> Tuple[List[Candidate], Dict[str, Any]]:
    ensemble = get_agent_configs(config, "seeders")
    rp_cfg = get_route_planning_config(config)
    div_cfg = get_diversity_config(config)
    configured_pop = get_population_size(config, "seeders")

    routes = planned_routes or _fallback_routes(rp_cfg["min_routes"])
    if rp_cfg["enabled"] and rp_cfg.get("auto_count", True):
        # Expand population to cover planned routes while keeping user-defined minimum
        pop_size = max(configured_pop, len(routes))
    else:
        pop_size = configured_pop

    # Build round-robin endpoint pool matching pop_size so each candidate index maps cleanly
    endpoint_slots: List[Dict[str, Any]] = []
    for ep, amount in distribute_tasks(ensemble, pop_size):
        endpoint_slots.extend([ep] * amount)

    # Assign routes by candidate index (not endpoint index) for diversity even with 1 endpoint
    tasks = []
    for i, ep in enumerate(endpoint_slots):
        route = routes[i % len(routes)]
        tasks.append(_generate_seed_candidate(ep, route, config))

    results = await bounded_gather(tasks, get_concurrency_limit(config), return_exceptions=True)
    raw_candidates: List[Candidate] = []
    for res in results:
        if isinstance(res, Exception):
            print(f"Error during seed generation: {res}")
            continue
        if isinstance(res, Candidate):
            raw_candidates.append(res)

    if not div_cfg["enabled"] or not div_cfg.get("enforce_on_seed", True):
        kept, report = raw_candidates, {
            "enabled": False,
            "input_count": len(raw_candidates),
            "kept_count": len(raw_candidates),
            "dropped_count": 0,
            "route_counts": {},
        }
    else:
        kept, report = enforce_diversity(raw_candidates, config)
        resample_round = 0
        while len(kept) < pop_size and resample_round < div_cfg["max_resample_attempts"]:
            resample_round += 1
            needed = pop_size - len(kept)
            saturated = set(report.get("saturated_routes", []))
            available_routes = [r for r in routes if normalize_route(r["name"]) not in saturated]
            if not available_routes:
                # All planned routes reached cap; stop resampling rather than violating cap
                break
            if config.get("verbose_logging"):
                print(
                    f"[Diversity] Resampling round {resample_round}: need {needed} distinct candidate(s). "
                    f"Saturated routes: {sorted(saturated)}"
                )
            retry_tasks = []
            for j in range(needed):
                ep = endpoint_slots[j % len(endpoint_slots)]
                route = available_routes[j % len(available_routes)]
                retry_tasks.append(_generate_seed_candidate(ep, route, config, avoid_routes=sorted(saturated)))
            retry_results = await bounded_gather(retry_tasks, get_concurrency_limit(config), return_exceptions=True)
            for res in retry_results:
                if isinstance(res, Candidate):
                    kept.append(res)
            kept, report = enforce_diversity(kept, config)
        report["resample_rounds"] = resample_round

    if not kept:
        print("Warning: Failed to generate any initial candidates.")

    return kept, report

async def seed_population(
    config: Dict[str, Any],
    planned_routes: Optional[List[Dict[str, str]]] = None,
) -> List[Candidate]:
    candidates, _ = await seed_population_with_report(config, planned_routes=planned_routes)
    return candidates

async def mutate_candidate(candidate: Candidate, llm_config: Dict[str, Any], config: Dict[str, Any]) -> Candidate:
    llm = get_llm(llm_config)

    feedback = f"\nExecution Output:\n{candidate.execution_result}\nErrors:\n{candidate.execution_error}" if config.get("execute_code") else ""

    worst_evaluator = candidate.metadata.get("evaluation_explanation")
    if worst_evaluator:
        feedback += f"\n\nEvaluator Feedback on previous attempt:\n{worst_evaluator}"

    prompt = ChatPromptTemplate.from_messages([
        ("system", "You are an expert mutation agent and Python developer. Modify the Python code solution to improve it and fix errors if any. The output MUST BE ONLY valid executable Python code. Do not output plain text descriptions or markdown wrappers. Do NOT wrap in JSON. Output raw Python code directly."),
        ("user", "Objective: {objective}\nConstraints: {constraints}\n\nCurrent Python Code Solution:\n{content}{feedback}")
    ])

    chain = prompt | llm

    try:
        raw_res = await _ainvoke_with_retry(chain, {
            "objective": config.get("objective"),
            "constraints": "\n".join(config.get("constraints", [])),
            "content": candidate.content,
            "feedback": feedback
        }, retries=config.get("llm_retries", 1))
        if config.get("verbose_logging"):
            print(f"[Mutate] Raw LLM output:\n{raw_res.content}\n")
        new_content = extract_code_block(raw_res.content)
    except Exception as e:
        if config.get("verbose_logging"):
            print(f"[Mutate] LLM Error: {e}")
        new_content = candidate.content # fallback on fail

    return Candidate(
        id=str(uuid.uuid4()),
        content=new_content,
        metadata={
            "parent": candidate.id,
            "type": "mutation",
            "route": candidate.metadata.get("route", "default"),
        },
    )

async def iterate_candidate(candidate: Candidate, llm_config: Dict[str, Any], config: Dict[str, Any]) -> Candidate:
    llm = get_llm(llm_config)
    
    feedback = candidate.metadata.get("evaluation_explanation", "No feedback provided.")
    
    prompt = ChatPromptTemplate.from_messages([
        ("system", "You are an expert Python iterative continuity agent. Your goal is to write a NEW Python script that performs the NEXT logical step in achieving the overall objective.\n"
                   "CRITICAL INSTRUCTIONS:\n"
                   "1. Look at the Execution Output (STDOUT) and Feedback. If a specific vulnerability, misconfiguration, or new endpoint was found, YOUR NEW SCRIPT MUST focus exclusively on investigating, exploiting, or verifying THAT specific finding.\n"
                   "2. DO NOT repeat the same baseline checks! Drop old boilerplate tests that already ran successfully.\n"
                   "3. Write targeted code that advances the attack state to the next phase (e.g., if basic XSS is found, try to bypass WAF or steal cookies; if headers are missing, write a script to exploit the missing headers).\n"
                   "The output MUST BE ONLY valid executable Python code. Do not output plain text descriptions. Do NOT wrap in JSON or Markdown. Output raw Python code directly."),
        ("user", "Objective: {objective}\nConstraints: {constraints}\n\nPrevious Script:\n{previous_script}\n\nExecution Output:\n{stdout}\n\nExecution Errors:\n{stderr}\n\nEvaluator Feedback:\n{feedback}\n\nWrite the highly targeted NEXT step script:")
    ])
    
    chain = prompt | llm
    
    try:
        raw_res = await _ainvoke_with_retry(chain, {
            "objective": config.get("objective"),
            "constraints": "\n".join(config.get("constraints", [])),
            "previous_script": candidate.content,
            "stdout": candidate.execution_result or "None",
            "stderr": candidate.execution_error or "None",
            "feedback": feedback
        }, retries=config.get("llm_retries", 1))
        if config.get("verbose_logging"):
            print(f"[Iterate] Raw LLM output:\n{raw_res.content}\n")
        new_content = extract_code_block(raw_res.content)
    except Exception as e:
        if config.get("verbose_logging"):
            print(f"[Iterate] LLM Error: {e}")
        new_content = candidate.content # fallback on fail

    return Candidate(
        id=str(uuid.uuid4()),
        content=new_content,
        metadata={
            "parent": candidate.id,
            "type": "iteration",
            "route": candidate.metadata.get("route", "default"),
        },
    )

async def crossover_candidates(parent1: Candidate, parent2: Candidate, llm_config: Dict[str, Any], config: Dict[str, Any]) -> Candidate:
    llm = get_llm(llm_config)
    
    p1_feedback = f"\nParent 1 Execution Errors:\n{parent1.execution_error}" if config.get("execute_code") and parent1.execution_error else ""
    p2_feedback = f"\nParent 2 Execution Errors:\n{parent2.execution_error}" if config.get("execute_code") and parent2.execution_error else ""
    
    if parent1.metadata.get("evaluation_explanation"):
        p1_feedback += f"\nParent 1 Evaluator Feedback:\n{parent1.metadata['evaluation_explanation']}"
    if parent2.metadata.get("evaluation_explanation"):
        p2_feedback += f"\nParent 2 Evaluator Feedback:\n{parent2.metadata['evaluation_explanation']}"

    prompt = ChatPromptTemplate.from_messages([
        ("system", "You are an expert Python crossover agent. Merge the best qualities of two parent Python scripts into a single new solution, ensuring you fix the errors and address the evaluator feedback from both parents. The output MUST BE ONLY valid executable Python code. Do not output plain text descriptions or markdown wrappers. Do NOT wrap in JSON. Output raw Python code directly."),
        ("user", "Objective: {objective}\nConstraints: {constraints}\n\nParent 1 Python Code:\n{parent1}{p1_feedback}\n\nParent 2 Python Code:\n{parent2}{p2_feedback}")
    ])
    
    chain = prompt | llm
    
    try:
        raw_res = await _ainvoke_with_retry(chain, {
            "objective": config.get("objective"),
            "constraints": "\n".join(config.get("constraints", [])),
            "parent1": parent1.content,
            "p1_feedback": p1_feedback,
            "parent2": parent2.content,
            "p2_feedback": p2_feedback
        }, retries=config.get("llm_retries", 1))
        if config.get("verbose_logging"):
            print(f"[Crossover] Raw LLM output:\n{raw_res.content}\n")
        content = extract_code_block(raw_res.content)
    except Exception as e:
        if config.get("verbose_logging"):
            print(f"[Crossover] LLM Error: {e}\n")
        # fallback to picking one parent
        content = parent1.content

    p1_route = parent1.metadata.get("route", "default")
    p2_route = parent2.metadata.get("route", "default")
    merged_route = p1_route if p1_route == p2_route else f"{p1_route}+{p2_route}"

    return Candidate(
        id=str(uuid.uuid4()),
        content=content,
        metadata={"parent1": parent1.id, "parent2": parent2.id, "type": "crossover", "route": merged_route},
    )