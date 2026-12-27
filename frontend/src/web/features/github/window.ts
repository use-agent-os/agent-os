// A list that is read page by page from the newest row, and read again while
// new rows arrive.
//
// `work.tickets` and `work.events` order rows by a time that never changes, so
// a cursor keeps its place for good: new rows only ever come in above it. What
// is loaded is therefore one list and the cursor below it, not a row of pages.
// Reading again goes from the top down to the oldest row loaded and keeps the
// cursor: nothing is listed twice, nothing falls between two pages, and nothing
// on screen leaves because something new came.

export interface Page<T> {
  rows: T[]
  next: string | null
}

export interface Reading<T> {
  read: (cursor: string | null, limit: number) => Promise<Page<T>>
  idOf: (row: T) => string
  /** The time the gateway orders by. */
  timeOf: (row: T) => number
  /** Rows of the first page and of each "Show older". */
  size: number
  /**
   * Rows never change once written (events): reading again then stops at the
   * newest row loaded. Tickets change in place, so all that is loaded is read.
   */
  settled: boolean
}

/** The gateway's own limit for one page. */
export const MAX_PAGE = 100
/** Pages of news read past what is loaded; with more, the list starts again from the top. */
export const SPARE_PAGES = 2

/** The page after *page*, joined to it. */
export async function readOlder<T>(page: Page<T>, reading: Reading<T>): Promise<Page<T>> {
  if (!page.next) return page
  const older = await reading.read(page.next, reading.size)
  const seen = new Set(page.rows.map(reading.idOf))
  return {
    rows: [...page.rows, ...older.rows.filter((row) => !seen.has(reading.idOf(row)))],
    next: older.next,
  }
}

/** *loaded* read again, with whatever came since on top. */
export async function readAgain<T>(loaded: Page<T>, reading: Reading<T>): Promise<Page<T>> {
  if (!loaded.rows.length) return reading.read(null, reading.size)
  return reading.settled ? readNews(loaded, reading) : readAll(loaded, reading)
}

async function readNews<T>(loaded: Page<T>, reading: Reading<T>): Promise<Page<T>> {
  const known = reading.idOf(loaded.rows[0]!)
  const news: T[] = []
  let next: string | null = null
  for (let reads = 0; reads <= SPARE_PAGES; reads++) {
    const page = await reading.read(next, reading.size)
    const at = page.rows.findIndex((row) => reading.idOf(row) === known)
    if (at >= 0) {
      if (!news.length && at === 0) return loaded
      return { rows: [...news, ...page.rows.slice(0, at), ...loaded.rows], next: loaded.next }
    }
    news.push(...page.rows)
    next = page.next
    if (!next) break
  }
  return { rows: news, next }
}

async function readAll<T>(loaded: Page<T>, reading: Reading<T>): Promise<Page<T>> {
  const oldest = loaded.rows.at(-1)!
  const edge = reading.timeOf(oldest)
  const rows: T[] = []
  let next: string | null = null
  const most = Math.ceil(loaded.rows.length / MAX_PAGE) + SPARE_PAGES
  for (let reads = 0; reads < most; reads++) {
    const page = await reading.read(next, MAX_PAGE)
    rows.push(...page.rows)
    // A list that was loaded to its end is read to its end: a ticket that moves
    // to this stage takes its old place, which can be the last one.
    if (loaded.next !== null) {
      // The oldest row may have moved to another stage: go by its time as well.
      const end = rows.findIndex((row) => reading.timeOf(row) < edge)
      if (end >= 0) return { rows: rows.slice(0, end), next: loaded.next }
      const last = rows.at(-1)
      if (last && reading.idOf(last) === reading.idOf(oldest)) return { rows, next: loaded.next }
    }
    next = page.next
    if (!next) break
  }
  return { rows, next }
}
