import asyncio
import os
import sys
import subprocess
import tempfile
from typing import Dict, Any, List
from schemas import Candidate
from agents import get_llm
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import JsonOutputParser
from pydantic import BaseModel, Field

class LLMScore(BaseModel):
    score: float = Field(description="Score between 0.0 and 10.0 based on constraints and objectives.", ge=0.0, le=10.0)

async def _execute_code(content: str) -> tuple[str, str]:
    with tempfile.NamedTemporaryFile(suffix=".py", delete=False, mode="w") as f:
        f.write("import sys\n# User content\n" + content)
        temp_name = f.name
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, temp_name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=3.0)
        return stdout.decode(), stderr.decode()
    except asyncio.TimeoutError:
        return "", "Timeout during execution"
    except Exception as e:
        return "", str(e)
    finally:
        os.unlink(temp_name)

async def _single_eval(llm_config, candidate: Candidate, config: Dict[str, Any]) -> float:
    try:
        llm = get_llm(llm_config)
        parser = JsonOutputParser(pydantic_object=LLMScore)
        prompt = ChatPromptTemplate.from_messages([
            ("system", "You are an evaluator scoring solutions based on correctness out of 10. Output EXACTLY as JSON."),
            ("user", "Objective: {obj}\nConstraints: {constr}\nContent:\n{content}\nScore this out of 10. Format details: {fmt}")
        ])
        chain = prompt | llm | parser
        res = await chain.ainvoke({
            "obj": config.get("objective"),
            "constr": "\n".join(config.get("constraints", [])),
            "content": candidate.content,
            "fmt": parser.get_format_instructions()
        })
        return res.get("score", 0.0)
    except Exception:
        return 0.0

async def evaluate_candidate(candidate: Candidate, config: Dict[str, Any]) -> float:
    llms = config.get("llms", [{"base_url": os.getenv("LLM_BASE_URL"), "model": os.getenv("LLM_MODEL_NAME")}])
    
    if config.get("execute_code"):
        out, err = await _execute_code(candidate.content)
        candidate.execution_result = out
        candidate.execution_error = err
    
    tasks = [_single_eval(c, candidate, config) for c in llms]
    scores = await asyncio.gather(*tasks)
    
    ensemble_score = 0.0
    for idx, s in enumerate(scores):
        candidate.ensemble_scores[f"llm_{idx}"] = s
        ensemble_score += s
        
    threshold = config.get("evaluation_threshold", 0.0)
    if any(s < threshold for s in scores):
        return 0.0 
        
    return ensemble_score / len(scores) if scores else 0.0

async def evaluate_population(population: List[Candidate], config: Dict[str, Any]) -> Dict[str, float]:
    tasks = [evaluate_candidate(cand, config) for cand in population]
    scores = await asyncio.gather(*tasks)
    return {cand.id: score for cand, score in zip(population, scores)}
