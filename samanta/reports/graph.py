"""Text report for ``samanta graph``."""

from __future__ import annotations

from packaging.utils import canonicalize_name

from samanta.analyzers.graph import INFERRED, PROJECT, DependencyGraph, Edge


def _version(graph: DependencyGraph, name: str) -> str:
    node = graph.nodes.get(name)
    if node is None:
        return "?"
    text = node.installed_version or "not installed"
    if node.locked_versions and node.installed_version not in node.locked_versions:
        text += f", locked {'/'.join(node.locked_versions)}"
    return text


def _edge_label(edge: Edge) -> str:
    parts = [edge.specifier] if edge.specifier else []
    if edge.extra:
        parts.append(f"extra {edge.extra}")
    if edge.group and edge.relation == "declared":
        parts.append(edge.group)
    if edge.satisfied is False:
        parts.append("NOT SATISFIED")
    if edge.relation == INFERRED:
        parts.append("INFERRED: imported, not declared")
    return f" [{', '.join(parts)}]" if parts else ""


def _path(graph: DependencyGraph, path: list[str]) -> str:
    """``project -> a -> b``; a hop known only from an import (not from any declaration) is marked."""
    text = "project" if path[0] == PROJECT else path[0]
    for parent, child in zip(path, path[1:], strict=False):
        relations = {e.relation for e in graph.out_edges(parent) if e.child == child}
        text += (" -(inferred)-> " if relations == {INFERRED} else " -> ") + child
    return text


def graph_report(graph: DependencyGraph, dependency: str | None = None, why: str | None = None, depth: int = 3) -> str:
    name = graph.project_name or graph.project_dir.name
    lines = [
        f"SAMANTA graph: {name} ({graph.project_dir})",
        f"Sources: {', '.join(graph.sources) or 'none'}; environment: {graph.environment}",
    ]
    stats = graph.stats()
    lines.append(
        f"{stats['nodes']} distributions ({stats['direct']} direct, {stats['transitive']} transitive), "
        f"{stats['active_edges']} active requirements; {stats['shared']} shared, {stats['cycles']} cycle(s)"
    )
    lines.append("")
    if why:
        key = canonicalize_name(why)
        lines.append(f"Why {key} ({_version(graph, key)}) is here:")
        for path in graph.paths(key):
            lines.append("  " + _path(graph, path))
        lines.append("")
    elif dependency:
        key = canonicalize_name(dependency)
        node = graph.nodes[key]
        lines.append(f"{key} {_version(graph, key)}" + (" (direct)" if node.direct else " (transitive)"))
        lines.append("  required by:")
        for edge in sorted(graph.in_edges(key), key=lambda e: (e.parent, e.relation)):
            lines.append(f"    {'project' if edge.parent == PROJECT else edge.parent}{_edge_label(edge)} ({edge.relation}: {edge.source})")
        lines.append("  requires:")
        for edge in sorted({(e.child, e.specifier): e for e in graph.out_edges(key)}.values(), key=lambda e: e.child):
            lines.append(f"    {edge.child} {_version(graph, edge.child)}{_edge_label(edge)}")
        lines.append(f"  dependents (transitive): {', '.join(d for d in graph.dependents(key) if d != PROJECT) or 'none'}")
        lines.append("")
    else:
        seen: set[str] = set()

        def walk(parent: str, level: int, prefix: str) -> None:
            children = sorted({(e.child, e.relation): e for e in graph.out_edges(parent) if e.relation != "resolved" or parent == PROJECT}.values(),
                              key=lambda e: (e.child, e.relation))
            unique: dict[str, Edge] = {}
            for edge in children:
                unique.setdefault(edge.child, edge)
            for child, edge in unique.items():
                again = child in seen
                lines.append(f"{prefix}{child} {_version(graph, child)}{_edge_label(edge)}" + ("  (see above)" if again else ""))
                seen.add(child)
                if not again and level < depth:
                    walk(child, level + 1, prefix + "  ")

        walk(PROJECT, 1, "  ")
        lines.append("")
    if graph.findings:
        lines.append("Problems:")
        for finding in graph.findings:
            lines.append(f"  {finding.certainty.upper():<9} {finding.severity:<6}  {finding.code:<22}  {finding.message}")
        lines.append("")
    lines.extend(f"Note: {note}" for note in graph.notes)
    lines.append(f"Summary: {len(graph.findings)} problem(s)" + (f"; {stats['skipped_inactive_requirements']} requirement(s) inactive here (markers)" if stats["skipped_inactive_requirements"] else ""))
    return "\n".join(lines)
