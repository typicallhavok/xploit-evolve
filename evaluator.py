import asyncio
import os
import sys
import subprocess
import tempfile
from typing import Dict, Any, List, Tuple
from schemas import Candidate
from agents import get_llm, get_agent_configs, get_concurrency_limit, bounded_gather
from diversity import code_fingerprint, extract_code_block
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import JsonOutputParser
from pydantic import BaseModel, Field
import json
import ast
import shlex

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

async def _execute_code(content: str, config: Dict[str, Any]) -> Tuple[str, str]:
    exec_env = config.get("execution_environment", {})
    ext = exec_env.get("file_extension", ".py")
    raw_cmd = exec_env.get("command", f"{sys.executable} {{file}}").strip()

    # Only swap in sys.executable for default local python invocations so Docker commands stay intact
    if ext == ".py" and raw_cmd in ("python {file}", "python3 {file}"):
        cmd_template = f"{subprocess.list2cmdline([sys.executable])} {{file}}"
    else:
        cmd_template = raw_cmd

    timeout = float(exec_env.get("timeout", 155.0))
    auto_install = bool(exec_env.get("auto_install_deps", False))

    content = extract_code_block(content)

    os.makedirs(".temp", exist_ok=True)
    temp_name = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False, mode="w", encoding="utf-8", dir=".temp") as f:
            if ext == ".py":
                if auto_install:
                    await asyncio.to_thread(_install_dependencies, content, config.get("verbose_logging", False))
                f.write("import sys\n# User content\n" + content)
            else:
                f.write(content)
            temp_name = f.name

        quoted_file = subprocess.list2cmdline([temp_name]) if os.name == "nt" else shlex.quote(temp_name)
        cmd = cmd_template.replace("{file}", quoted_file)

        if config.get("verbose_logging"):
            print(f"\n[Evaluator Execution] Running command: {cmd}")

        # Force UTF-8 stdout/stderr in the child regardless of host locale —
        # on Windows the default codepage (cp1252) crashes on any non-ASCII
        # character a generated script prints, scoring an otherwise-valid
        # candidate 0.0 for an unrelated encoding error.
        child_env = os.environ.copy()
        child_env["PYTHONIOENCODING"] = "utf-8"
        child_env["PYTHONUTF8"] = "1"

        proc = await asyncio.create_subprocess_shell(
            cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=child_env,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            out_str = stdout.decode("utf-8", errors="replace")
            err_str = stderr.decode("utf-8", errors="replace")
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
        if temp_name and os.path.exists(temp_name):
            try:
                os.unlink(temp_name)
            except OSError:
                pass

def _truncate_for_prompt(text: str, max_chars: int, keep_tail: bool = False) -> str:
    """Cap prompt-bound text so a verbose script doesn't blow the server's
    per-slot context (observed: an 11985-token eval prompt against an
    8192-token slot scored every candidate 0.0 on a context-overflow error,
    not on the candidate's actual quality)."""
    if not text or len(text) <= max_chars:
        return text
    marker = "\n...[truncated]...\n"
    if keep_tail:
        return marker + text[-max_chars:]
    return text[:max_chars] + marker

async def _single_eval(llm_config, candidate: Candidate, config: Dict[str, Any]) -> Tuple[float, str]:
    try:
        llm = get_llm(llm_config)
        parser = JsonOutputParser(pydantic_object=LLMScore)
        scoring_rules = config.get("scoring_rules", {})
        rules_text = (
            "\n".join(f"- {k}: {v}" for k, v in scoring_rules.items())
            if isinstance(scoring_rules, dict) and scoring_rules
            else "No extra scoring rules specified."
        )
        prompt = ChatPromptTemplate.from_messages([
            ("system", "You are an automated code evaluator scoring code out of 10.\n"
                       "CRITICAL RULES:\n"
                       "1. If Execution STDERR contains 'SyntaxError', 'Traceback', or fatal errors, the score MUST BE 0.0. Plain text that fails to compile is worth 0.0.\n"
                       "2. Score strictly against the objective, constraints, and scoring rules.\n"
                       "3. Do not use assert statements for evaluation.\n"
                       "You must output ONLY valid JSON containing 'explanation' and 'score'. Do not wrap in markdown."),
            ("user", "Objective: {obj}\nConstraints: {constr}\n\nScoring Rules:\n{rules}\n\nCode Content:\n{content}\n\nExecution STDOUT:\n{stdout}\n\nExecution STDERR / Errors:\n{stderr}\n\nFirst provide an explanation, then score this out of 10. Format details: {fmt}")
        ])
        chain = prompt | llm

        raw_res = await chain.ainvoke({
            "obj": config.get("objective"),
            "constr": "\n".join(config.get("constraints", [])),
            "rules": rules_text,
            "content": _truncate_for_prompt(candidate.content, 4000),
            "stdout": _truncate_for_prompt(candidate.execution_result or "None", 6000, keep_tail=True),
            "stderr": _truncate_for_prompt(candidate.execution_error or "None", 2000, keep_tail=True),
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
    results = await bounded_gather(tasks, get_concurrency_limit(config))
    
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

    # Avoid re-running and re-scoring exact normalized duplicates within the same generation
    scores_by_fp: Dict[str, Tuple[float, Dict[str, float], str, Optional[str], Optional[str]]] = {}
    results: Dict[str, float] = {}

    unique_groups: Dict[str, List[Candidate]] = {}
    for cand in population:
        fp = code_fingerprint(cand.content)
        cand.metadata["content_hash"] = fp[:16]
        unique_groups.setdefault(fp, []).append(cand)

    fps = list(unique_groups.keys())
    reps = [unique_groups[fp][0] for fp in fps]
    rep_scores = await bounded_gather(
        (evaluate_candidate(rep, ensemble, config) for rep in reps),
        get_concurrency_limit(config),
    )

    for fp, rep, score in zip(fps, reps, rep_scores):
        scores_by_fp[fp] = (
            score,
            dict(rep.ensemble_scores),
            rep.metadata.get("evaluation_explanation", ""),
            rep.execution_result,
            rep.execution_error,
        )
        for cand in unique_groups[fp]:
            cand.ensemble_scores = dict(scores_by_fp[fp][1])
            cand.metadata["evaluation_explanation"] = scores_by_fp[fp][2]
            cand.execution_result = scores_by_fp[fp][3]
            cand.execution_error = scores_by_fp[fp][4]
            results[cand.id] = score

    return results
