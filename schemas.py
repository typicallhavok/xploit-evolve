from typing import TypedDict, List, Dict, Any, Optional
from pydantic import BaseModel, Field

class Candidate(BaseModel):
    id: str
    content: str
    execution_result: Optional[str] = None
    execution_error: Optional[str] = None
    ensemble_scores: Dict[str, float] = Field(default_factory=dict)
    metadata: Dict[str, Any] = Field(default_factory=dict)

class GenerationHistory(BaseModel):
    generation: int
    best_fitness: float
    best_candidate_id: str
    summary: str

class EvolutionState(TypedDict):
    population: List[Candidate]
    fitness_scores: Dict[str, float]
    generation_count: int
    consecutive_failures: int
    best_solution: Optional[Candidate]
    target_status: str
    evolution_history: List[GenerationHistory]
    planned_routes: List[Dict[str, str]]
    diversity_report: Dict[str, Any]
    config: Dict[str, Any]
