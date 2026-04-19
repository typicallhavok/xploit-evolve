import random
import asyncio
from langgraph.graph import StateGraph, END
from schemas import EvolutionState, GenerationHistory
from agents import seed_population, mutate_candidate, crossover_candidates
from evaluator import evaluate_population

async def node_seed(state: EvolutionState):
    config = state["config"]
    population = await seed_population(config)
    return {"population": population, "generation_count": 0, "evolution_history": [], "fitness_scores": {}}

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
    status = "WIN" if best_score >= target else "CONTINUE"
    
    return {
        "fitness_scores": scores,
        "best_solution": best_cand,
        "target_status": status,
        "evolution_history": history
    }

async def node_evolve(state: EvolutionState):
    population = state["population"]
    scores = state["fitness_scores"]
    config = state["config"]
    pop_size = config.get("population_size", 3)
    
    sorted_pop = sorted(population, key=lambda c: scores[c.id], reverse=True)
    parents = sorted_pop[:2] 
    
    new_population = [parents[0]] 
    
    tasks = []
    while len(new_population) + len(tasks) < pop_size:
        if random.random() < 0.3 and len(parents) == 2:
            tasks.append(crossover_candidates(parents[0], parents[1], config))
        else:
            tasks.append(mutate_candidate(random.choice(parents), config))
            
    new_inds = await asyncio.gather(*tasks)
    new_population.extend(new_inds)
    
    return {
        "population": new_population,
        "generation_count": state["generation_count"] + 1
    }

def condition_stop(state: EvolutionState):
    if state["target_status"] == "WIN":
        return "stop"
    if state["generation_count"] >= state["config"].get("max_generations", 3):
        return "stop"
    return "continue"

def build_graph():
    graph = StateGraph(EvolutionState)
    
    graph.add_node("Seed", node_seed)
    graph.add_node("Evaluate", node_evaluate)
    graph.add_node("Evolve", node_evolve)
    
    graph.set_entry_point("Seed")
    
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