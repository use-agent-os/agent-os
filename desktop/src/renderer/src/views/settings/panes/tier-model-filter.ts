/** What the search box reads off a model row. */
export interface SearchableOption {
  id: string
  name?: string
}

/**
 * A model list narrowed to what the search box holds: a case-insensitive
 * substring of the model id or its display name. An empty query keeps the
 * list as it came, in its order.
 */
export function filterModelOptions<T extends SearchableOption>(options: T[], query: string): T[] {
  const q = query.trim().toLowerCase()
  if (!q) return options
  return options.filter((o) => o.id.toLowerCase().includes(q) || o.name?.toLowerCase().includes(q))
}
