import uuid
import os
import random
import asyncio
from typing import Dict, Any, List
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import JsonOutputParser
from pydantic import BaseModel, Field
from langchain_community.chat_models import ChatOllama
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import ChatOpenAI
from langchain_community.tools import DuckDuckGoSearchRun
from schemas import Candidate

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
        
    return ChatOpenAI(
        base_url=base_url,
        model=model,
        openai_api_key="not-needed-for-local",
        temperature=0.7
    )

class RefineOutput(BaseModel):
    refined_objective: str = Field(description="The heavily refined, incredibly unambiguous, and clear objective for generation.")
    refined_constraints: List[str] = Field(description="The updated list of strict programmatic code generation constraints.")

class SeedOutput(BaseModel):
    candidates: List[str] = Field(description="List of Python code strings. Each item MUST be a fully executable Python script, NOT a description.")

class ResearchOutput(BaseModel):
    research_context: str = Field(description="Deep expert insights, RAG-like simulated internet facts, or helpful hints to overcome the current failure state.")

class SearchQueryOutput(BaseModel):
    search_query: str = Field(description="A concise and highly effective search engine query to find a solution or fix for the code bugs online.")

class MutateOutput(BaseModel):
    mutated_content: str = Field(description="The heavily modified/refined Python script. Must be valid executable Python code.")

class CrossoverOutput(BaseModel):
    crossed_content: str = Field(description="The combined Python script taking the best parts of both parents.")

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

async def gather_research(config: Dict[str, Any], best_failing: Candidate) -> str:
    ensemble = get_agent_configs(config, "researchers")
    llm_config = ensemble[0] if ensemble else None
    llm = get_llm(llm_config)
    
    # 1. Generate Search Query
    query_parser = JsonOutputParser(pydantic_object=SearchQueryOutput)
    query_prompt = ChatPromptTemplate.from_messages([
        ("system", "You are an expert at writing search engine queries. We failed to solve an objective. Write a single, highly effective search query to find tutorials, documentation, or code snippets to fix the current error. Output EXACTLY as JSON."),
        ("user", "Objective: {objective}\nConstraints: {constraints}\n\nCurrent error/issue:\n{errors}\n\nFormat instructions: {format_instructions}")
    ])
    
    try:
        q_res_raw = await (query_prompt | llm).ainvoke({
            "objective": config.get("objective"),
            "constraints": "\n".join(config.get("constraints", [])),
            "errors": best_failing.execution_error or "Semantic/logic failure without stack trace",
            "format_instructions": query_parser.get_format_instructions()
        })
        query_val = query_parser.invoke(q_res_raw)["search_query"]
    except Exception as e:
        if config.get("verbose_logging"): print(f"[Research] Search query generation failed: {e}")
        query_val = config.get("objective") # fallback query
        
    if config.get("verbose_logging"):
        print(f"[Research] Searching the web for: '{query_val}'")
        
    # 2. Execute DuckDuckGo Search
    try:
        from langchain_community.tools import DuckDuckGoSearchRun
        ddg = DuckDuckGoSearchRun()
        # In an async context, prefer running blocking I/O in executor, but simple run() works for demo
        search_results = await asyncio.to_thread(ddg.run, query_val)
    except Exception as e:
        search_results = f"Search disabled or failed: {e}"
        
    if config.get("verbose_logging"):
        print(f"[Research] Search Results retrieved: {search_results[:200]}...")

    # 3. Compile final context
    parser = JsonOutputParser(pydantic_object=ResearchOutput)
    prompt = ChatPromptTemplate.from_messages([
        ("system", "You are an expert problem solver acting as a RAG/internet-browsing assistant. Our agents have failed multiple times to solve the objective. Review the best failing solution, its execution errors, and the latest Web Search Results. Provide deep, expert-level technical context, hints, and correct approaches to unblock the agents. Output EXACTLY as JSON."),
        ("user", "Objective: {objective}\nConstraints: {constraints}\n\nBest Failing Solution so far:\n{content}\nErrors:\n{errors}\n\nWeb Search Results:\n{search_results}\n\nFormat instructions: {format_instructions}")
    ])
    
    chain = prompt | llm
    try:
        raw_res = await chain.ainvoke({
            "objective": config.get("objective"),
            "constraints": "\n".join(config.get("constraints", [])),
            "content": best_failing.content,
            "errors": best_failing.execution_error,
            "search_results": search_results,
            "format_instructions": parser.get_format_instructions()
        })
        if config.get("verbose_logging"):
            print(f"[Research] Raw LLM output:\n{raw_res.content}\n")
        res = parser.invoke(raw_res)
        return res["research_context"]
    except Exception as e:
        if config.get("verbose_logging"):
            print(f"[Research] LLM Error: {e}")
        return "Failed to generate research context. Try simpler implementations."

async def seed_population(config: Dict[str, Any]) -> List[Candidate]:
    ensemble = get_agent_configs(config, "seeders")
    pop_size = get_population_size(config, "seeders")
    
    samplers = [
        "You are an expert reconnaissance and security engineer. Your FIRST script must strictly focus on observing, crawling, and mapping the target website. Discover endpoints, forms, parameters, and HTTP headers. You MUST print the detailed results, including HTTP status codes, HTML response bodies, and the raw output of any tests performed to STDOUT so the next iteration can exploit them. You MUST write ONLY valid executable Python code. Do not output plain text.",
        "You are a red team recon specialist. Your initial goal is to map the attack surface. Write a Python script to comprehensively crawl the target, extracting links, request methods, inputs, and server info. Print all your findings, explicitly including the raw output of the server's responses to your test requests, to STDOUT. You MUST write ONLY valid executable Python code. Never output markdown.",
        "You are an automated vulnerability scanner architect. Begin by writing a Python script that observes and catalogs the target URL's structure (endpoints, methods, hidden paths, parameters). Print all discovered attack vectors, test results, and raw server response text to STDOUT. You MUST write ONLY valid Python code without descriptions."
    ]
    
    research_ctx = config.get("research_context", "")
    if research_ctx:
        samplers = [s + f" Additional Expert Research Context to leverage: {research_ctx}" for s in samplers]
        
    tasks = []
    # Distribute requested population size among the configured seeder agents
    for idx, (llm_config, amount) in enumerate(distribute_tasks(ensemble, pop_size)):
        llm = get_llm(llm_config)
        prompt_style = samplers[idx % len(samplers)]
        
        prompt = ChatPromptTemplate.from_messages([
            ("system", f"{prompt_style} Generate a full Python script. Output ONLY the raw Python code. Do not wrap in backticks or markdown or JSON."),
            ("user", "Objective: {objective}\nConstraints: {constraints}")
        ])
        
        async def _seed_task(prompt_tpl, llm_model):
            chain = prompt_tpl | llm_model
            raw_res = await chain.ainvoke({
                "objective": config.get("objective"),
                "constraints": "\n".join(config.get("constraints", []))
            })
            if config.get("verbose_logging"):
                print(f"[Seed] Raw LLM output:\n{raw_res.content}\n")
            return raw_res.content

        # Since it generates 1 script per call, just call it `amount` times.
        for _ in range(amount):
            tasks.append(_seed_task(prompt, llm))
    
    results = await asyncio.gather(*tasks, return_exceptions=True)
    
    candidates = []
    for res in results:
        if isinstance(res, Exception):
            print(f"Error during seed generation: {res}")
            continue
        if config.get("verbose_logging"):
            print(f"[Seed] Agent output:\n{res}")
        if not isinstance(res, str):
            continue
        c_text = res.strip()
        candidates.append(Candidate(id=str(uuid.uuid4()), content=c_text))
            
    if not candidates:
        print("Warning: Failed to generate any initial candidates.")
            
    return candidates

async def mutate_candidate(candidate: Candidate, llm_config: Dict[str, Any], config: Dict[str, Any]) -> Candidate:
    llm = get_llm(llm_config)
    parser = JsonOutputParser(pydantic_object=MutateOutput)
    
    feedback = f"\nExecution Output:\n{candidate.execution_result}\nErrors:\n{candidate.execution_error}" if config.get("execute_code") else ""
    
    worst_evaluator = candidate.metadata.get("evaluation_explanation")
    if worst_evaluator:
        feedback += f"\n\nEvaluator Feedback on previous attempt:\n{worst_evaluator}"
        
    research_ctx = config.get("research_context", "")
    if research_ctx:
        feedback += f"\n\n[CRITICAL! EXPERT HINTS TO INCORPORATE:]\n{research_ctx}"
    
    prompt = ChatPromptTemplate.from_messages([
        ("system", "You are an expert mutation agent and Python developer. Modify the Python code solution to improve it and fix errors if any. The output MUST BE ONLY valid executable Python code. Do not output plain text descriptions or markdown wrappers. Do NOT wrap in JSON. Output raw Python code directly."),
        ("user", "Objective: {objective}\nConstraints: {constraints}\n\nCurrent Python Code Solution:\n{content}{feedback}")
    ])
    
    chain = prompt | llm
    
    try:
        raw_res = await chain.ainvoke({
            "objective": config.get("objective"),
            "constraints": "\n".join(config.get("constraints", [])),
            "content": candidate.content,
            "feedback": feedback
        })
        if config.get("verbose_logging"):
            print(f"[Mutate] Raw LLM output:\n{raw_res.content}\n")
        new_content = raw_res.content.strip()
    except Exception as e:
        if config.get("verbose_logging"):
            print(f"[Mutate] LLM Error: {e}")
        new_content = candidate.content # fallback on fail
    
    return Candidate(
        id=str(uuid.uuid4()), 
        content=new_content, 
        metadata={"parent": candidate.id, "type": "mutation", "research_applied": bool(config.get("research_context"))}
    )

async def iterate_candidate(candidate: Candidate, llm_config: Dict[str, Any], config: Dict[str, Any]) -> Candidate:
    llm = get_llm(llm_config)
    
    feedback = candidate.metadata.get("evaluation_explanation", "No feedback provided.")
    research_ctx = config.get("research_context", "")
    if research_ctx:
        feedback += f"\n\n[CRITICAL! EXPERT HINTS TO INCORPORATE:]\n{research_ctx}"
    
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
        raw_res = await chain.ainvoke({
            "objective": config.get("objective"),
            "constraints": "\n".join(config.get("constraints", [])),
            "previous_script": candidate.content,
            "stdout": candidate.execution_result or "None",
            "stderr": candidate.execution_error or "None",
            "feedback": feedback
        })
        if config.get("verbose_logging"):
            print(f"[Iterate] Raw LLM output:\n{raw_res.content}\n")
        new_content = raw_res.content.strip()
    except Exception as e:
        if config.get("verbose_logging"):
            print(f"[Iterate] LLM Error: {e}")
        new_content = candidate.content # fallback on fail
    
    return Candidate(
        id=str(uuid.uuid4()), 
        content=new_content, 
        metadata={"parent": candidate.id, "type": "iteration", "research_applied": bool(config.get("research_context"))}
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
        raw_res = await chain.ainvoke({
            "objective": config.get("objective"),
            "constraints": "\n".join(config.get("constraints", [])),
            "parent1": parent1.content,
            "p1_feedback": p1_feedback,
            "parent2": parent2.content,
            "p2_feedback": p2_feedback
        })
        if config.get("verbose_logging"):
            print(f"[Crossover] Raw LLM output:\n{raw_res.content}\n")
        content = raw_res.content.strip()
    except Exception as e:
        if config.get("verbose_logging"):
            print(f"[Crossover] LLM Error: {e}\n")
        # fallback to picking one parent
        content = parent1.content
    
    return Candidate(
        id=str(uuid.uuid4()),
        content=content,
        metadata={"parent1": parent1.id, "parent2": parent2.id, "type": "crossover"}
    )