"""Validate actual equality keys and row multiplication across a join tree."""

from collections import defaultdict

from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from app.modules.query.execution.query_checks import conjuncts, mismatch


def reject(message, tid=None):
    mismatch(message, table=tid, tool="get_relation_info")


def source_info(source, ids):
    """Trace simple key projections and prove uniqueness only at an exact GROUP BY grain."""
    if isinstance(source, exp.Table):
        return ids.get(source.name.lower()), None, set()
    query = source.expression
    if not isinstance(query, exp.Select) or len(source.selected_sources) != 1:
        reject("无法核对中间结果的关联键，请分别按原表关联键汇总后再关联。")
    _, table = next(iter(source.selected_sources.values()))
    if not isinstance(table, exp.Table) or source.outer_columns:
        reject("请直接保留原表的关联字段，再进行跨表统计。")
    names = {}
    for projection in query.selects:
        col = projection.unalias()
        if isinstance(col, exp.Column):
            names[projection.alias_or_name.lower()] = col.name.lower()
    group = query.args.get("group")
    unique = set()
    if (
        group
        and not any(group.args.get(k) for k in ("rollup", "cube", "grouping_sets"))
        and all(isinstance(c, exp.Column) for c in group.expressions)
    ):
        unique = {c.name.lower() for c in group.expressions}
    return ids.get(table.name.lower()), names, unique


def relation_pairs(rel, ctx):
    pairs = set()
    for key in rel.get("join_keys", []):
        fields = [
            ctx.allowed_fields_by_id.get(str(key.get(side)))
            for side in ("left_field_id", "right_field_id")
        ]
        if not all(fields):
            return set()
        pairs.add(frozenset((str(f["table_id"]), f["physical_name"].lower()) for f in fields))
    return pairs


def check_outer_grain(scope, repeated):
    """Carry repeated projections through CTEs so an outer SUM cannot count them twice."""
    inherited = {
        alias.lower(): repeated[src]
        for alias, src in scope.sources.items()
        if not isinstance(src, exp.Table) and src in repeated
    }
    if not inherited:
        return

    def unsafe(col):
        return any(
            (not col.table or col.table.lower() == alias)
            and ("*" in fields or col.name.lower() in fields)
            for alias, fields in inherited.items()
        )

    for agg in scope.expression.find_all(exp.Sum, exp.Avg, exp.Count):
        if agg.find_ancestor(exp.Select) is not scope.expression:
            continue
        if isinstance(agg, exp.Count) and isinstance(agg.this, exp.Distinct):
            continue
        if any(unsafe(c) for c in agg.find_all(exp.Column)):
            reject("中间结果中的值可能重复计算，请先按明细表关联键汇总。")
    repeated[scope] = {
        p.alias_or_name.lower() or "*"
        for p in scope.expression.selects
        if p.is_star or any(unsafe(c) for c in p.find_all(exp.Column))
    }


def validate_joins(root, ctx):
    ids = {t.physical_name.lower(): tid for tid, t in ctx.tables_by_id.items()}
    approved = [(relation_pairs(r, ctx), rid) for rid, r in ctx.relations_by_id.items()]
    used_relations = []
    repeated = {}
    for scope in traverse_scope(root):
        check_outer_grain(scope, repeated)
        joins = scope.expression.args.get("joins") or []
        if not joins:
            continue
        sources = {
            a.lower(): source_info(src, ids) for a, (_, src) in scope.selected_sources.items()
        }
        tables = {a: data[0] for a, data in sources.items()}
        if None in tables.values() or len(tables) != len(joins) + 1:
            reject("请使用明确的表别名和已确认的关联字段。")
        graph = defaultdict(list)
        joined = set(tables) - {j.this.alias_or_name.lower() for j in joins}
        base = next(iter(joined), None)
        for join in joins:
            alias = join.this.alias_or_name.lower()
            pairs, peers = set(), set()
            for eq in conjuncts(join.args.get("on")):
                if not isinstance(eq, exp.EQ) or not all(
                    isinstance(c, exp.Column) for c in (eq.left, eq.right)
                ):
                    if len({c.table.lower() for c in eq.find_all(exp.Column)}) > 1:
                        reject("请使用完整的等值关联条件。")
                    continue
                cols = (eq.left, eq.right)
                aliases = {c.table.lower() for c in cols}
                if alias not in aliases or len(aliases) != 2 or not aliases & joined:
                    reject("关联条件需要明确指定两张表及其字段。")
                peers.update(aliases - {alias})
                pair = []
                for c in cols:
                    tid, names, _ = sources[c.table.lower()]
                    name = c.name.lower()
                    pair.append((tid, names.get(name) if names is not None else name))
                pairs.add(frozenset(pair))
            matches = [r for keys, r in approved if keys and keys == pairs]
            if len(matches) != 1 or len(peers) != 1:
                reject("关联键与已确认关系不一致，请核对表关系和完整关联字段。", tables.get(alias))
            peer = peers.pop()
            used_relations.append(matches[0])
            rel = ctx.relations_by_id[matches[0]]
            card = rel.get("cardinality")
            for start, end in ((alias, peer), (peer, alias)):
                left = tables[start] == str(rel["left_table_id"])
                many = card in ("N:M", "M:N", "1:N" if left else "N:1")
                keys = {name for pair in pairs for tid, name in pair if tid == tables[end]}
                unique = sources[end][2]
                graph[start].append((end, many and not (unique and unique <= keys)))
            joined.add(alias)

        # Traversing toward a many side repeats all measures upstream, including siblings.
        risk = set()
        for start in tables:
            pending = [(start, None)]
            while pending:
                node, parent = pending.pop()
                for other, many in graph[node]:
                    if other == parent:
                        continue
                    if many:
                        risk.add(start)
                    pending.append((other, node))
        if not risk:
            continue
        repeated[scope] = {
            p.alias_or_name.lower() or "*"
            for p in scope.expression.selects
            if p.is_star
            or any(
                (not c.table or c.table.lower() in risk) and not c.find_ancestor(exp.AggFunc)
                for c in p.find_all(exp.Column)
            )
        }
        for agg in scope.expression.find_all(exp.Sum, exp.Avg, exp.Count):
            if agg.find_ancestor(exp.Select) is not scope.expression:
                continue
            if isinstance(agg, exp.Count) and isinstance(agg.this, exp.Distinct):
                continue
            columns = list(agg.find_all(exp.Column))
            used = set() if columns else {base}
            for column in columns:
                if column.table:
                    used.add(column.table.lower())
                else:
                    used.update(
                        a
                        for a, tid in tables.items()
                        if sources[a][1] is not None
                        or any(
                            f["physical_name"].lower() == column.name.lower()
                            for f in ctx.allowed_fields_by_table.get(tid, [])
                        )
                    )
            if used & risk:
                reject(
                    "关联会导致重复计算。请按实体唯一键去重计数，或先将明细按完整关联键汇总后再关联。",
                    tables[min(used & risk)],
                )
    return tuple(dict.fromkeys(used_relations))
