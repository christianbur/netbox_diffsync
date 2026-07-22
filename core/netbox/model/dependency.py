from __future__ import annotations

from typing import Dict, Iterable, List, Set

from .manifest import ModelManifestEntry


def build_dependency_order(kinds: Iterable[str], manifest: Dict[str, ModelManifestEntry]) -> List[str]:
    """Return topological order based on required and optional references."""
    selected = {k for k in kinds if k in manifest}
    if not selected:
        return []

    graph: Dict[str, Set[str]] = {k: set() for k in selected}
    indegree: Dict[str, int] = {k: 0 for k in selected}

    for kind in selected:
        entry = manifest[kind]
        refs = list(entry.required_refs) + list(entry.optional_refs)
        for ref in refs:
            if ref not in selected:
                continue
            # ref must exist before kind
            if kind not in graph[ref]:
                graph[ref].add(kind)
                indegree[kind] += 1

    queue = sorted([k for k, deg in indegree.items() if deg == 0])
    ordered: List[str] = []

    while queue:
        node = queue.pop(0)
        ordered.append(node)
        for dep in sorted(graph[node]):
            indegree[dep] -= 1
            if indegree[dep] == 0:
                queue.append(dep)
        queue.sort()

    if len(ordered) != len(selected):
        # Cycle fallback: stable lexical order for unresolved nodes.
        remaining = sorted(selected.difference(set(ordered)))
        ordered.extend(remaining)

    return ordered
