import asyncio
import os
import sys
import subprocess
import tempfile
from typing import Dict, Any, List
from schemas import Candidate
from agents import get_llm, get_agent_configs, distribute_tasks
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import JsonOutputParser
from pydantic import BaseModel, Field
import json
import re
import ast

class LLMScore(BaseModel):
    explanation: str = Field(description="Step by step reasoning for the assigned score based on STDOUT, STDERR, and Constraints. If the STDOUT indicates a vulnerability was found, you MUST explicitly explain the vulnerability, how it works, and what it affects.")
    score: float = Field(description="Score between 0.0 and 10.0 based on constraints and objectives.", ge=0.0, le=10.0)

def _install_dependencies(content: str, verbose: bool = False):
    try:
        tree = ast.parse(content)
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.add(alias.name.split('.')[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imports.add(node.module.split('.')[0])
                    
        stdlib = set(sys.stdlib_module_names) if hasattr(sys, 'stdlib_module_names') else set()
        
        # Package name mapping
        package_map = {
            "bs4": "beautifulsoup4",
            "sklearn": "scikit-learn",
            "yaml": "pyyaml",
            "PIL": "Pillow",
            "cv2": "opencv-python",
            "dotenv": "python-dotenv"
        }
        
        to_install = []
        for mod in imports:
            if mod not in stdlib and not mod.startswith('_'):
                pkg = package_map.get(mod, mod)
                to_install.append(pkg)
                
        if to_install:
            if verbose:
                print(f"[Evaluator Pre-execution] Checking/Installing dependencies: {', '.join(to_install)}")
            for pkg in to_install:
                try:
                    subprocess.run([sys.executable, "-m", "pip", "install", pkg], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except Exception:
                    pass
    except Exception as e:
        if verbose:
            print(f"[Evaluator Pre-execution] Dependency extraction warning: {e}")

async def _execute_code(content: str, config: Dict[str, Any]) -> tuple[str, str]:
    ext = config.get("execution_environment", {}).get("file_extension", ".py")
    
    # Force use of the active environment's Python executable for .py files
    cmd_template = f"{sys.executable} {{file}}" if ext == ".py" else config.get("execution_environment", {}).get("command", f"{sys.executable} {{file}}")
    
    timeout = config.get("execution_environment", {}).get("timeout", 155.0)

    # Extract code from markdown block if present to remove explanatory text
    code_match = re.search(r"```(?:python|py)?\s*\n(.*?)```", content, re.DOTALL | re.IGNORECASE)
    if code_match:
        content = code_match.group(1).strip()
    elif "```" in content:
        code_match = re.search(r"```(.*?)```", content, re.DOTALL)
        if code_match:
            content = code_match.group(1).strip()

    os.makedirs(".temp", exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False, mode="w", dir=".temp") as f:
        # If it's python, we can sneak in the import sys. If not, just write content.
        if ext == ".py":
            await asyncio.to_thread(_install_dependencies, content, config.get("verbose_logging", False))
            f.write("import sys\n# User content\n" + content)
        else:
            f.write(content)
        temp_name = f.name
        
    # Replace {file} with the actual temp file path
    cmd = cmd_template.replace("{file}", temp_name)
    
    if config.get("verbose_logging"):
        print(f"\n[Evaluator Execution] Running command: {cmd}")
        
    try:
        proc = await asyncio.create_subprocess_shell(
            cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            out_str, err_str = stdout.decode(), stderr.decode()
            if config.get("verbose_logging"):
                print(f"[Evaluator Execution] STDOUT:\n{out_str}\nSTDERR:\n{err_str}")
            return out_str, err_str
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                pass
            await proc.communicate()
            if config.get("verbose_logging"):
                print(f"[Evaluator Execution] Timeout after {timeout}s")
            return "", f"Timeout during execution ({timeout}s)"
    except Exception as e:
        if config.get("verbose_logging"):
            print(f"[Evaluator Execution] Error: {str(e)}")
        return "", str(e)
    finally:
        os.unlink(temp_name)

async def _single_eval(llm_config, candidate: Candidate, config: Dict[str, Any]) -> float:
    try:
        llm = get_llm(llm_config)
        parser = JsonOutputParser(pydantic_object=LLMScore)
        prompt = ChatPromptTemplate.from_messages([
            ("system", "You are an automated code evaluator scoring code out of 10.\n"
                       "CRITICAL RULES:\n"
                       "1. If Execution STDERR contains 'SyntaxError', 'Traceback', or fatal errors, the score MUST BE 0.0. Plain text that fails to compile is worth 0.0.\n"
                       "2. If the code executes correctly and STDOUT is present, be lenient and score based on how close it is to the objective. If the output indicates ANY vulnerability was found, your explanation MUST explicitly detail the exact vulnerability, why it occurs, and its impact.\n"
                       "3. Do not use assert statements for evaluation.\n"
                       "You must output ONLY valid JSON containing 'explanation' and 'score'. Do not wrap in markdown."),
            ("user", "Objective: {obj}\nConstraints: {constr}\n\nCode Content:\n{content}\n\nExecution STDOUT:\n{stdout}\n\nExecution STDERR / Errors:\n{stderr}\n\nFirst provide an explanation, then score this out of 10. Format details: {fmt}")
        ])
        chain = prompt | llm
        
        raw_res = await chain.ainvoke({
            "obj": config.get("objective"),
            "constr": "\n".join(config.get("constraints", [])),
            "content": candidate.content,
            "stdout": candidate.execution_result or "None",
            "stderr": candidate.execution_error or "None",
            "fmt": parser.get_format_instructions()
        })
        if config.get("verbose_logging"):
            print(f"[Evaluator] Raw LLM output:\n{raw_res.content}\n")
        
        # Clean up possible markdown code blocks manually to prevent parse issues
        clean_content = raw_res.content.strip()
        if clean_content.startswith("```json"):
            clean_content = clean_content[7:]
        if clean_content.endswith("```"):
            clean_content = clean_content[:-3]
        
        # Parse the result carefully depending on LLM return format
        try:
            res = json.loads(clean_content.strip())
        except json.JSONDecodeError:
            try:
                res = parser.invoke(raw_res)
            except Exception:
                res = {"score": 0.0, "explanation": "Failed to parse JSON explanation."}
        
        if isinstance(res, dict):
            return float(res.get("score", 0.0)), res.get("explanation", "No reasoning provided.")
        elif isinstance(res, (int, float)):
            return float(res), "No reasoning provided."
        elif isinstance(res, str):
            # Sometimes models return a string containing the float number
            try:
                return float(res.strip()), "No reasoning provided."
            except ValueError:
                pass
                
        return 0.0, "Failed to parse reasoning."
        
    except Exception as e:
        if config.get("verbose_logging"):
            print(f"[Evaluator] LLM Error: {e}")
        return 0.0, str(e)

async def evaluate_candidate(candidate: Candidate, llm_configs: List[Dict[str, Any]], config: Dict[str, Any]) -> float:
    if config.get("execute_code"):
        out, err = await _execute_code(candidate.content, config)
        candidate.execution_result = out
        candidate.execution_error = err
    
    tasks = [_single_eval(c, candidate, config) for c in llm_configs]
    results = await asyncio.gather(*tasks)
    
    ensemble_score = 0.0
    worst_score = float("inf")
    worst_explanation = "No reasoning provided."
    
    for idx, (s, expl) in enumerate(results):
        candidate.ensemble_scores[f"llm_{idx}"] = s
        ensemble_score += s
        if s < worst_score:
            worst_score = s
            worst_explanation = expl
            
    candidate.metadata["evaluation_explanation"] = worst_explanation
        
    threshold = config.get("evaluation_threshold", 0.0)
    if any(s < threshold for (s, expl) in results):
        return 0.0 
        
    return ensemble_score / len(results) if results else 0.0

async def evaluate_population(population: List[Candidate], config: Dict[str, Any]) -> Dict[str, float]:
    ensemble = get_agent_configs(config, "evaluators")
    
    # All evaluators evaluate each candidate
    tasks = []
    for cand in population:
        tasks.append(evaluate_candidate(cand, ensemble, config))
        
    scores = await asyncio.gather(*tasks)
    return {cand.id: score for cand, score in zip(population, scores)}
