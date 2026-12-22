import ast
import difflib
import hashlib
import re
from collections import Counter
from typing import Any, Dict, List, Tuple

from schemas import Candidate


DEFAULT_DIVERSITY_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "max_same_route": 2,
    "max_similar_scripts": 2,
    "similarity_threshold": 0.85,
    "enforce_on_seed": True,
    "prefer_diverse_parents": True,
    "max_resample_attempts": 2,
}


def get_diversity_config(config: Dict[str, Any]) -> Dict[str, Any]:
    merged = DEFAULT_DIVERSITY_CONFIG.copy()
    user_cfg = config.get("diversity", {})
    if isinstance(user_cfg, dict):
        merged.update(user_cfg)
    # Guard against invalid values
    merged["max_same_route"] = max(1, int(merged.get("max_same_route", 2)))
    merged["max_similar_scripts"] = max(1, int(merged.get("max_similar_scripts", 2)))
    merged["similarity_threshold"] = min(1.0, max(0.1, float(merged.get("similarity_threshold", 0.85))))
    merged["max_resample_attempts"] = max(0, int(merged.get("max_resample_attempts", 2)))
    return merged


def extract_code_block(content: str) -> str:
    """Extract code from markdown fences if present, otherwise return trimmed text."""
    if not isinstance(content, str):
        return ""
    text = content.strip()
    match = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    if "```" in text:
        match = re.search(r"```(.*?)```", text, re.DOTALL)
        if match:
            return match.group(1).strip()
    return text


def normalize_route(route: str) -> str:
    """Normalize a route name for consistent deduplication counting."""
    if not route:
        return "default"
    cleaned = re.sub(r"[^a-z0-9]+", "_", route.strip().lower()).strip("_")
    return cleaned or "default"


def normalize_code(content: str) -> str:
    """Normalize code by stripping fences, comments, and extraneous whitespace."""
    code = extract_code_block(content)
    if not code:
        return ""
    # Try AST canonicalization for valid Python so formatting/comment changes match
    try:
        tree = ast.parse(code)
        return ast.dump(tree, annotate_fields=True, include_attributes=False)
    except SyntaxError:
        lines = []
        for line in code.splitlines():
            stripped = line.split("#", 1)[0].strip()
            if stripped:
                lines.append(re.sub(r"\s+", " ", stripped))
        return "\n".join(lines)


def code_fingerprint(content: str) -> str:
    """Return a SHA-256 fingerprint of normalized candidate code."""
    normalized = normalize_code(content)
    return hashlib.sha256(normalized.encode("utf-8", errors="replace")).hexdigest()


def code_similarity(norm_a: str, norm_b: str) -> float:
    """Return similarity ratio [0.0, 1.0] between two normalized code strings."""
    if not norm_a and not norm_b:
        return 1.0
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 1.0
    return difflib.SequenceMatcher(None, norm_a, norm_b).ratio()


def enforce_diversity(
    candidates: List[Candidate],
    config: Dict[str, Any],
) -> Tuple[List[Candidate], Dict[str, Any]]:
    """Filter candidates so at most max_same_route share a route or max_similar_scripts share logic."""
    div_cfg = get_diversity_config(config)
    if not div_cfg["enabled"]:
        route_counts = Counter(normalize_route(c.metadata.get("route", "default")) for c in candidates)
        return list(candidates), {
            "enabled": False,
            "input_count": len(candidates),
            "kept_count": len(candidates),
            "dropped_count": 0,
            "dropped_route_cap": 0,
            "dropped_similarity_cap": 0,
            "route_counts": dict(route_counts),
        }

    max_same_route = div_cfg["max_same_route"]
    max_similar = div_cfg["max_similar_scripts"]
    threshold = div_cfg["similarity_threshold"]

    kept: List[Candidate] = []
    kept_norms: List[str] = []
    route_counts: Counter = Counter()
    dropped_route_cap = 0
    dropped_similarity_cap = 0

    for cand in candidates:
        route = normalize_route(cand.metadata.get("route", "default"))
        cand.metadata["route"] = route
        norm = normalize_code(cand.content)
        fp = hashlib.sha256(norm.encode("utf-8", errors="replace")).hexdigest()
        cand.metadata["content_hash"] = fp[:16]

        if route_counts[route] >= max_same_route:
            dropped_route_cap += 1
            continue

        similar_matches = sum(1 for existing in kept_norms if code_similarity(norm, existing) >= threshold)
        if similar_matches >= max_similar:
            dropped_similarity_cap += 1
            continue

        kept.append(cand)
        kept_norms.append(norm)
        route_counts[route] += 1

    report = {
        "enabled": True,
        "max_same_route": max_same_route,
        "max_similar_scripts": max_similar,
        "similarity_threshold": threshold,
        "input_count": len(candidates),
        "kept_count": len(kept),
        "dropped_count": dropped_route_cap + dropped_similarity_cap,
        "dropped_route_cap": dropped_route_cap,
        "dropped_similarity_cap": dropped_similarity_cap,
        "route_counts": dict(route_counts),
        "saturated_routes": [r for r, count in route_counts.items() if count >= max_same_route],
    }
    return kept, report


def select_diverse_parents(
    sorted_population: List[Candidate],
    count: int = 2,
    config: Dict[str, Any] | None = None,
) -> List[Candidate]:
    """Pick top candidates while preferring distinct routes/scripts for diversity."""
    if not sorted_population or count <= 0:
        return []
    if len(sorted_population) <= 1 or count == 1:
        return sorted_population[:count]

    div_cfg = get_diversity_config(config or {})
    if not div_cfg["prefer_diverse_parents"]:
        return sorted_population[:count]

    threshold = div_cfg["similarity_threshold"]
    selected: List[Candidate] = [sorted_population[0]]
    selected_routes = {normalize_route(sorted_population[0].metadata.get("route", "default"))}
    selected_norms = [normalize_code(sorted_population[0].content)]

    # First pass: prefer candidates from a new route and below similarity threshold
    for cand in sorted_population[1:]:
        if len(selected) >= count:
            break
        route = normalize_route(cand.metadata.get("route", "default"))
        norm = normalize_code(cand.content)
        is_similar = any(code_similarity(norm, prev) >= threshold for prev in selected_norms)
        if route not in selected_routes and not is_similar:
            selected.append(cand)
            selected_routes.add(route)
            selected_norms.append(norm)

    # Fallback pass: fill remaining slots by rank order
    if len(selected) < count:
        selected_ids = {c.id for c in selected}
        for cand in sorted_population[1:]:
            if len(selected) >= count:
                break
            if cand.id not in selected_ids:
                selected.append(cand)
                selected_ids.add(cand.id)

    return selected
