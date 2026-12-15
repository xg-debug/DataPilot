import type { MysqlAvailableTableDto } from '../api/datasets';

// Search only in the owner's connection picker. Unselected schema never goes to the model.
export function suggestTables(tables: MysqlAvailableTableDto[], existing: Set<string>, terms: string[]) {
  const normalize = (s: string) => s.toLowerCase().replace(/[\s_-]+/g, '');
  const hints = terms.map(normalize).filter(t => t.length >= 2);
  const neighbors = new Map(tables.map(t => [t.name, new Set<string>()]));
  for (const t of tables) {
    for (const fk of t.foreign_keys ?? []) {
      if (!neighbors.has(fk.target_table)) continue;
      neighbors.get(t.name)!.add(fk.target_table);
      neighbors.get(fk.target_table)!.add(t.name);
    }
  }
  const queue = [...existing];
  const depth = new Map(queue.map(name => [name, 0]));
  const parent = new Map<string, string>();
  const ambiguous = new Set<string>();
  for (const name of queue) {
    const next = depth.get(name)! + 1;
    for (const other of neighbors.get(name) ?? []) {
      if (depth.get(other) === next) ambiguous.add(other);
      if (depth.has(other)) continue;
      depth.set(other, next);
      parent.set(other, name);
      queue.push(other);
    }
  }
  return tables.filter(t => !existing.has(t.name)).map(t => {
    const fields = [t.name, t.comment, ...(t.columns ?? []).flatMap(c => [c.name, c.comment])]
      .filter((s): s is string => !!s).map(normalize);
    const hits = hints.filter(term => fields.some(f => f.length >= 2 &&
      (term.includes(f) || f.includes(term))));
    const path = [t.name];
    let current = t.name;
    while (parent.has(current) && !ambiguous.has(current)) {
      current = parent.get(current)!;
      path.unshift(current);
    }
    const linked = existing.has(current);
    const route = linked ? path : [];
    const reason = linked ? path.length === 2 ? '有外键关联' : '需中间表'
      : depth.has(t.name) ? '有多条路径' : '需配置关系';
    return {
      value: t.name, label: [t.name, t.comment, reason].filter(Boolean).join(' · '),
      route, hits: hits.length, distance: depth.get(t.name) ?? Infinity,
    };
  }).sort((a,b) => b.hits - a.hits || a.distance - b.distance || a.value.localeCompare(b.value));
}
