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
from schemas import Candidate

def get_llm(llm_config=None) -> BaseChatModel:
    if not llm_config:
        base_url = os.getenv("LLM_BASE_URL", "http://localhost:6768/v1")
        model = os.getenv("LLM_MODEL_NAME", "model")
    else:
        base_url = llm_config.get("base_url")
        model = llm_config.get("model")
        
    return ChatOpenAI(
        base_url=base_url,
        model=model,
        openai_api_key="not-needed-for-local",
        temperature=0.7
    )

class SeedOutput(BaseModel):
    candidates: List[str] = Field(description="List of initial candidate solutions")

class MutateOutput(BaseModel):
    mutated_content: str = Field(description="The heavily modified/refined solution")

class CrossoverOutput(BaseModel):
    crossed_content: str = Field(description="The combined solution taking best parts of parents")

async def seed_population(config: Dict[str, Any]) -> List[Candidate]:
    parser = JsonOutputParser(pydantic_object=SeedOutput)
    ensemble = config.get("llms", [{"base_url": os.getenv("LLM_BASE_URL"), "model": os.getenv("LLM_MODEL_NAME")}])
    
    samplers = [
        "You are an expert seed generator optimizing for raw performance.",
        "You are an expert seed generator optimizing for readability and simplicity.",
        "You are a creative problem solver providing unconventional but correct basic solutions."
    ]
    
    tasks = []
    for idx, llm_config in enumerate(ensemble):
        llm = get_llm(llm_config)
        prompt_style = samplers[idx % len(samplers)]
        
        prompt = ChatPromptTemplate.from_messages([
            ("system", f"{prompt_style} Generate {{pop_size}} diverse base solutions. Never use raw python markdown blocks, format EXACTLY as JSON."),
            ("user", "Objective: {objective}\nConstraints: {constraints}\n\nFormat instructions: {format_instructions}")
        ])
        chain = prompt | llm | parser
        tasks.append(chain.ainvoke({
            "pop_size": max(1, config.get("population_size", 3) // len(ensemble)),
            "objective": config.get("objective"),
            "constraints": "\n".join(config.get("constraints", [])),
            "format_instructions": parser.get_format_instructions()
        }))
    
    results = await asyncio.gather(*tasks, return_exceptions=True)
    
    candidates = []
    for res in results:
        if isinstance(res, Exception):
            print(f"Error during seed generation: {res}")
            continue
        if not isinstance(res, dict):
            continue
        for c_text in res.get("candidates", []):
            candidates.append(Candidate(id=str(uuid.uuid4()), content=c_text))
            
    if not candidates:
        print("Warning: Failed to generate any initial candidates.")
            
    return candidates

async def mutate_candidate(candidate: Candidate, config: Dict[str, Any]) -> Candidate:
    ensemble = config.get("llms", [None])
    llm_config = random.choice(ensemble)
    llm = get_llm(llm_config)
    parser = JsonOutputParser(pydantic_object=MutateOutput)
    
    feedback = f"\nExecution Output:\n{candidate.execution_result}\nErrors:\n{candidate.execution_error}" if config.get("execute_code") else ""
    
    prompt = ChatPromptTemplate.from_messages([
        ("system", "You are an expert mutation agent. Modify the solution to improve it and fix errors if any. Format output EXACTLY as JSON."),
        ("user", "Objective: {objective}\nConstraints: {constraints}\n\nCurrent Solution:\n{content}{feedback}\n\nFormat instructions: {format_instructions}")
    ])
    
    chain = prompt | llm | parser
    
    try:
        res = await chain.ainvoke({
            "objective": config.get("objective"),
            "constraints": "\n".join(config.get("constraints", [])),
            "content": candidate.content,
            "feedback": feedback,
            "format_instructions": parser.get_format_instructions()
        })
        new_content = res["mutated_content"]
    except Exception:
        new_content = candidate.content # fallback on fail
    
    return Candidate(
        id=str(uuid.uuid4()), 
        content=new_content, 
        metadata={"parent": candidate.id, "type": "mutation"}
    )

async def crossover_candidates(parent1: Candidate, parent2: Candidate, config: Dict[str, Any]) -> Candidate:
    ensemble = config.get("llms", [None])
    llm_config = random.choice(ensemble)
    llm = get_llm(llm_config)
    parser = JsonOutputParser(pydantic_object=CrossoverOutput)

    
    prompt = ChatPromptTemplate.from_messages([
        ("system", "You are an expert crossover agent. Merge the best qualities of two parent solutions into a single new solution. Format output EXACTLY as JSON."),
        ("user", "Objective: {objective}\nConstraints: {constraints}\n\nParent 1:\n{parent1}\n\nParent 2:\n{parent2}\n\nFormat instructions: {format_instructions}")
    ])
    
    chain = prompt | llm | parser
    
    res = await chain.ainvoke({
        "objective": config.get("objective"),
        "constraints": "\n".join(config.get("constraints", [])),
        "parent1": parent1.content,
        "parent2": parent2.content,
        "format_instructions": parser.get_format_instructions()
    })
    
    return Candidate(
        id=str(uuid.uuid4()), 
        content=res["crossed_content"], 
        metadata={"parents": [parent1.id, parent2.id], "type": "crossover"}
    )