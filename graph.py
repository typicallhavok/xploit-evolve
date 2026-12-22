import random
from langgraph.graph import StateGraph, END
from schemas import EvolutionState, GenerationHistory
from agents import (
    seed_population_with_report,
    plan_routes,
    mutate_candidate,
    crossover_candidates,
    iterate_candidate,
    refine_objective,
    get_agent_configs,
    get_population_size,
    get_concurrency_limit,
    distribute_tasks,
    bounded_gather,
)
from diversity import select_diverse_parents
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

async def node_plan_routes(state: EvolutionState):
    config = state["config"]
    routes = await plan_routes(config)
    if routes:
        print(f"Planned {len(routes)} distinct routes: {[r['name'] for r in routes]}")
    return {"planned_routes": routes}

async def node_seed(state: EvolutionState):
    config = state["config"]
    routes = state.get("planned_routes", [])
    population, diversity_report = await seed_population_with_report(config, planned_routes=routes or None)
    if diversity_report.get("enabled"):
        print(
            f"[Diversity] Kept {diversity_report['kept_count']}/{diversity_report['input_count']} seed(s) "
            f"(dropped {diversity_report['dropped_count']}; routes: {diversity_report['route_counts']})"
        )
    return {
        "population": population,
        "diversity_report": diversity_report,
        "generation_count": 0,
        "consecutive_failures": 0,
        "evolution_history": [],
        "fitness_scores": {},
    }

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
        return {"target_status": "WIN"}

    history = list(state.get("evolution_history", []))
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
        print(f"\n[!] All candidate failed. Consecutive failures: {failures}")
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

async def node_evolve(state: EvolutionState):
    population = state["population"]
    scores = state["fitness_scores"]
    config = state["config"]
    
    if not population:
        return {"population": [], "generation_count": state["generation_count"] + 1}

    sorted_pop = sorted(population, key=lambda c: scores.get(c.id, 0.0), reverse=True)
    parents = select_diverse_parents(sorted_pop, count=2, config=config)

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
            
    new_inds = await bounded_gather(tasks, get_concurrency_limit(config))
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

    max_failures = config.get("stop_condition", {}).get("max_consecutive_failures", 5)
    if state.get("consecutive_failures", 0) >= max_failures:
        print(f"\n[!] Stopping early: {max_failures} consecutive generations with no viable candidate.")
        return "stop"

    return "continue"

def build_graph():
    graph = StateGraph(EvolutionState)

    graph.add_node("Refine", node_refine)
    graph.add_node("PlanRoutes", node_plan_routes)
    graph.add_node("Seed", node_seed)
    graph.add_node("Evaluate", node_evaluate)
    graph.add_node("Evolve", node_evolve)

    graph.set_entry_point("Refine")

    graph.add_edge("Refine", "PlanRoutes")
    graph.add_edge("PlanRoutes", "Seed")
    graph.add_edge("Seed", "Evaluate")
    graph.add_conditional_edges(
        "Evaluate",
        condition_stop,
        {
            "continue": "Evolve",
            "stop": END
        }
    )
    graph.add_edge("Evolve", "Evaluate")

    return graph.compile()