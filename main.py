import json
import asyncio
from dotenv import load_dotenv
load_dotenv() # Load before importing graph
from graph import build_graph
import os

async def main():
    with open("config.json", "r") as f:
        config = json.load(f)
        
    compiled_graph = build_graph()
    
    initial_state = {
        "config": config,
        "population": [],
        "fitness_scores": {},
        "generation_count": 0,
        "best_solution": None,
        "target_status": "",
        "evolution_history": []
    }
    
    print("Starting VulnEvolve Framework...")
    print(os.getenv("LLM_BASE_URL"))
    
    final_state = await compiled_graph.ainvoke(initial_state)
    
    print("\n" + "="*50)
    print("EVOLUTION COMPLETE")
    print("="*50)
    
    print(f"\nGenerations Run: {final_state['generation_count']}")
    
    best = final_state['best_solution']
    if best:
        print("\n🏆 BEST SOLUTION FOUND:")
        print(f"ID: {best.id}")
        print(f"Score: {final_state['fitness_scores'].get(best.id)}")
        print("Content:")
        print(best.content)
        
    print("\nEvolution History Trace:")
    for h in final_state['evolution_history']:
        print(f"  Gen {h.generation}: Best Cand {h.best_candidate_id} | Score {h.best_fitness} | {h.summary}")

if __name__ == "__main__":
    asyncio.run(main())