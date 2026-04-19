import random
import asyncio
from langgraph.graph import StateGraph, END
from schemas import EvolutionState, GenerationHistory
from agents import seed_population, mutate_candidate, crossover_candidates, iterate_candidate, refine_objective, get_agent_configs, get_population_size, distribute_tasks, gather_research
from evaluator import evaluate_population

async def node_refine(state: EvolutionState):
    config = state["config"].copy()
    if config.get("refine_objective", False):
        print("Refining objective and constraints...")
        obj, constr = await refine_objective(config)
        print(f"Refined Objective: {obj}")
        config["objective"] = obj
        config["constraints"] = constr
    return {"config": config}

async def node_seed(state: EvolutionState):
    config = state["config"]
    population = await seed_population(config)
    return {"population": population, "generation_count": 0, "consecutive_failures": 0, "evolution_history": [], "fitness_scores": {}}

async def node_evaluate(state: EvolutionState):
    population = state["population"]
    config = state["config"]
    scores = await evaluate_population(population, config)
    
    # Filter candidates based on evaluator pool threshold (0 means dropped by at least one evaluator)
    valid_candidates = [c for c in population if scores[c.id] > 0]
    
    if valid_candidates:
        best_cand = max(valid_candidates, key=lambda c: scores[c.id])
        best_score = scores[best_cand.id]
    elif population:
        # Fallback if everyone was dropped to keep loop alive
        best_cand = population[0]
        best_score = 0.0
    else:
        return {"target_status": "WIN"} # Empty pop

    history = state.get("evolution_history", [])
    history.append(GenerationHistory(
        generation=state["generation_count"],
        best_fitness=best_score,
        best_candidate_id=best_cand.id,
        summary=f"Evaluated {len(population)} cands. Kept {len(valid_candidates)}. Best score: {best_score:.2f}"
    ))
    
    target = config.get("stop_condition", {}).get("target_score", 9.0)
    failures = state.get("consecutive_failures", 0)
    
    if not valid_candidates:
        failures += 1
        # Everyone was dropped by evaluators (no one beat threshold)
        if failures >= config.get("research_threshold", 6):
            print(f"\n[!] Failed {failures} times consecutively. Triggering RESEARCH next.")
            status = "RESEARCH"
            failures = 0  # reset after researching
        else:
            print(f"\n[!] All candidate failed. Consecutive failures: {failures}/{config.get('research_threshold', 6)}")
            status = "CONTINUE"
    else:
        status = "WIN" if best_score >= target else "CONTINUE"
        failures = 0
        
    return {
        "fitness_scores": scores,
        "best_solution": best_cand,
        "target_status": status,
        "evolution_history": history,
        "consecutive_failures": failures
    }

async def node_research(state: EvolutionState):
    config = state["config"].copy()
    print(f"\n[!] All evaluators scored candidates below threshold. Triggering Web Researcher agent...")
    best_failing = state["best_solution"]
    context = await gather_research(config, best_failing)
    config["research_context"] = context
    if config.get("verbose_logging"):
        print(f"[Research] Retrieved Context:\n{context}\n")
    return {"config": config}

async def node_evolve(state: EvolutionState):
    population = state["population"]
    scores = state["fitness_scores"]
    config = state["config"]
    
    sorted_pop = sorted(population, key=lambda c: scores[c.id], reverse=True)
    parents = sorted_pop[:2] 
    
    new_population = [parents[0]] 
    tasks = []
    
    # Process Mutators
    mutator_ensemble = get_agent_configs(config, "mutators")
    mutator_count = get_population_size(config, "mutators")
    if mutator_count > 0:
        for llm_config, count in distribute_tasks(mutator_ensemble, mutator_count):
            for _ in range(count):
                tasks.append(mutate_candidate(random.choice(parents), llm_config, config))
                
    # Process Iterators
    iterator_ensemble = get_agent_configs(config, "iterators")
    iterator_count = get_population_size(config, "iterators")
    if iterator_count > 0:
        for llm_config, count in distribute_tasks(iterator_ensemble, iterator_count):
            for _ in range(count):
                # Iteration usually builds directly on the single best candidate
                tasks.append(iterate_candidate(parents[0], llm_config, config))
            
    # Process Crossovers (only execute if we have 2 parents)
    crossover_ensemble = get_agent_configs(config, "crossovers")
    crossover_count = get_population_size(config, "crossovers") if len(parents) >= 2 else 0
    if crossover_count > 0:
        for llm_config, count in distribute_tasks(crossover_ensemble, crossover_count):
            for _ in range(count):
                tasks.append(crossover_candidates(parents[0], parents[1], llm_config, config))
            
    new_inds = await asyncio.gather(*tasks)
    new_population.extend(new_inds)
    
    return {
        "population": new_population,
        "generation_count": state["generation_count"] + 1
    }

def condition_stop(state: EvolutionState):
    if state["target_status"] == "WIN":
        return "stop"
        
    config = state["config"]
    if state["generation_count"] >= config.get("max_generations", 10):
        return "stop"
        
    if state["target_status"] == "RESEARCH":
        return "research"
            
    return "continue"

def build_graph():
    graph = StateGraph(EvolutionState)
    
    graph.add_node("Refine", node_refine)
    graph.add_node("Seed", node_seed)
    graph.add_node("Evaluate", node_evaluate)
    graph.add_node("Research", node_research)
    graph.add_node("Evolve", node_evolve)
    
    graph.set_entry_point("Refine")
    
    graph.add_edge("Refine", "Seed")
    graph.add_edge("Seed", "Evaluate")
    graph.add_conditional_edges(
        "Evaluate",
        condition_stop,
        {
            "continue": "Evolve",
            "research": "Research",
            "stop": END
        }
    )
    graph.add_edge("Research", "Evolve")
    graph.add_edge("Evolve", "Evaluate")
    
    return graph.compile()