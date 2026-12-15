"""Shortest paths over the current dataset's approved relationships."""

from collections import defaultdict, deque


def paths_from(base, relations):
    edges = defaultdict(list)
    for rid, rel in relations.items():
        left, right = str(rel["left_table_id"]), str(rel["right_table_id"])
        edges[left].append((right, rid))
        edges[right].append((left, rid))
    distance = {base: 0}
    parents = defaultdict(list)
    queue = deque([base])
    while queue:
        node = queue.popleft()
        for other, rid in edges[node]:
            depth = distance[node] + 1
            if other not in distance:
                distance[other] = depth
                queue.append(other)
            if distance[other] == depth:
                parents[other].append((node, rid))
    return parents


def unique_path(base, target, parents):
    path = []
    while target != base:
        choices = parents.get(target, ())
        if len(choices) != 1:
            return None
        target, rid = choices[0]
        path.append(rid)
    return path[::-1]


def include_bridges(selected, relations):
    """Retain tied candidates for the model. Never choose a tie by row order."""
    keep = set(selected)
    remaining = set(selected)
    while remaining:
        base = min(remaining)
        remaining.remove(base)
        parents = paths_from(base, relations)
        pending = list(remaining.intersection(parents))
        remaining.difference_update(pending)
        visited = set()
        while pending:
            node = pending.pop()
            if node in visited:
                continue
            visited.add(node)
            keep.add(node)
            pending.extend(parent for parent, _ in parents.get(node, ()))
    return keep
