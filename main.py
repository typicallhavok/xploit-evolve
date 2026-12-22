import json
import sys
import asyncio
from graph import build_graph

async def main():
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config.json"
    with open(config_path, "r", encoding="utf-8") as f:
        config = json.load(f)

    compiled_graph = build_graph()

    initial_state = {
        "config": config,
        "population": [],
        "fitness_scores": {},
        "generation_count": 0,
        "consecutive_failures": 0,
        "best_solution": None,
        "target_status": "",
        "evolution_history": [],
        "planned_routes": [],
        "diversity_report": {},
    }

    print("Starting Xploit-Evolve Framework...")
    
    final_state = await compiled_graph.ainvoke(initial_state)
    
    print("\n" + "="*50)
    print("EVOLUTION COMPLETE")
    print("="*50)
    
    print(f"\nGenerations Run: {final_state['generation_count']}")
    
    best = final_state['best_solution']
    if best:
        print("\n BEST SOLUTION FOUND:")
        print(f"ID: {best.id}")
        print(f"Route: {best.metadata.get('route', 'default')}")
        print(f"Score: {final_state['fitness_scores'].get(best.id)}")
        print("Content:")
        print(best.content)
        print("\n--- Execution Output ---")
        print(best.execution_result.strip() if best.execution_result else "No STDOUT produced.")
        print("\n--- Execution Error ---")
        print(best.execution_error.strip() if best.execution_error else "No STDERR produced.")
        if "evaluation_explanation" in best.metadata:
            print("\n--- Evaluator Explanation ---")
            print(best.metadata["evaluation_explanation"])

    if final_state.get("diversity_report"):
        print(f"\nSeed Diversity Report: {final_state['diversity_report']}")
        
    print("\nEvolution History Trace:")
    for h in final_state['evolution_history']:
        print(f"  Gen {h.generation}: Best Cand {h.best_candidate_id} | Score {h.best_fitness} | {h.summary}")

if __name__ == "__main__":
    asyncio.run(main())