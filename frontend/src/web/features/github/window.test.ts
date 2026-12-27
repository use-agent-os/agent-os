// The paged list under a busy source: no row twice, none lost, no more reads
// than what is on screen needs.
import { describe, expect, it } from 'vitest'
import { MAX_PAGE, readAgain, readOlder, SPARE_PAGES, type Page, type Reading } from './window'

interface Row {
  id: string
  at: number
  note?: string
}

function source(count: number) {
  const rows: Row[] = Array.from({ length: count }, (_, i) => ({ id: `r${i}`, at: i }))
  const calls: (string | null)[] = []
  const reading = (size: number, settled: boolean): Reading<Row> => ({
    size,
    settled,
    idOf: (row) => row.id,
    timeOf: (row) => row.at,
    read: async (cursor, limit) => {
      calls.push(cursor)
      // Ordered by time, then by the order they were stored in, as the gateway does.
      const all = rows
        .map((row, seq) => ({ row, seq }))
        .sort((a, b) => b.row.at - a.row.at || b.seq - a.seq)
      const from = cursor === null ? 0 : all.findIndex((x) => below(x, cursor))
      const found = from < 0 ? [] : all.slice(from, from + limit + 1)
      const last = found[limit - 1]
      return {
        rows: found.slice(0, limit).map((x) => ({ ...x.row })),
        next: found.length > limit && last ? `${last.row.at}:${last.seq}` : null,
      }
    },
  })
  return { rows, calls, reading }
}

function below(x: { row: Row; seq: number }, cursor: string): boolean {
  const [at, seq] = cursor.split(':').map(Number) as [number, number]
  return x.row.at < at || (x.row.at === at && x.seq < seq)
}

const ids = (page: Page<Row>) => page.rows.map((row) => row.id)
const range = (from: number, to: number) =>
  Array.from({ length: from - to + 1 }, (_, i) => `r${from - i}`)

for (const settled of [true, false]) {
  describe(settled ? 'rows that never change' : 'rows that change in place', () => {
    it('keeps every row and repeats none while new ones arrive between the pages', async () => {
      const { rows, reading } = source(30)
      const r = reading(10, settled)
      let page = await r.read(null, 10)
      expect(ids(page)).toEqual(range(29, 20))
      rows.push({ id: 'r30', at: 30 })
      page = await readOlder(page, r)
      rows.push({ id: 'r31', at: 31 })
      page = await readAgain(page, r)
      expect(ids(page)).toEqual(range(31, 10))
      page = await readOlder(page, r)
      expect(ids(page)).toEqual(range(31, 0))
      expect(page.next).toBeNull()
      rows.push({ id: 'r32', at: 32 })
      page = await readAgain(page, r)
      expect(ids(page)).toEqual(range(32, 0))
      expect(page.next).toBeNull()
    })

    it('reads no more for the hundredth change than for the first', async () => {
      const { calls, reading } = source(60)
      const r = reading(20, settled)
      let page = await readOlder(await r.read(null, 20), r)
      for (let i = 0; i < 100; i++) {
        calls.length = 0
        page = await readAgain(page, r)
        expect(calls).toEqual([null])
      }
      expect(ids(page)).toEqual(range(59, 20))
    })

    it('starts again from the top when too much came to join up', async () => {
      const { rows, calls, reading } = source(20)
      const r = reading(10, settled)
      const page = await r.read(null, 10)
      const many = MAX_PAGE * (SPARE_PAGES + 2)
      for (let i = 20; i < 20 + many; i++) rows.push({ id: `r${i}`, at: i })
      calls.length = 0
      const again = await readAgain(page, r)
      expect(calls.length).toBeLessThanOrEqual(SPARE_PAGES + 1)
      expect(ids(again)[0]).toBe(`r${19 + many}`)
      expect(new Set(ids(again)).size).toBe(again.rows.length)
      // No gap: what comes next is the row right after the last one listed.
      const last = Number(ids(again).at(-1)!.slice(1))
      expect(ids(await readOlder(again, r))[again.rows.length]).toBe(`r${last - 1}`)
    })
  })
}

describe('rows that change in place', () => {
  it('shows what changed on every row that is loaded', async () => {
    const { rows, reading } = source(30)
    const r = reading(10, false)
    const page = await readOlder(await r.read(null, 10), r)
    rows[10]!.note = 'changed'
    expect((await readAgain(page, r)).rows.at(-1)).toEqual({ id: 'r10', at: 10, note: 'changed' })
  })

  it('keeps its place when the oldest row loaded left the list', async () => {
    const { rows, reading } = source(30)
    const r = reading(10, false)
    let page = await r.read(null, 10)
    rows[20] = { id: 'moved', at: -1 }
    page = await readAgain(page, r)
    expect(ids(page)).toEqual(range(29, 21))
    expect(ids(await readOlder(page, r))).toEqual([...range(29, 21), ...range(19, 10)])
  })

  it('takes in a row that enters below the last one of a list loaded to its end', async () => {
    const { rows, reading } = source(3)
    const r = reading(10, false)
    const page = await r.read(null, 10)
    rows.unshift({ id: 'old', at: -5 })
    expect(ids(await readAgain(page, r))).toEqual(['r2', 'r1', 'r0', 'old'])
  })

  it('does not list rows of one time twice', async () => {
    const { rows, reading } = source(0)
    for (let i = 0; i < 12; i++) rows.push({ id: `s${i}`, at: 5 })
    const r = reading(5, false)
    let page = await r.read(null, 5)
    // Its oldest row leaves: the cursor now points between rows of the same time.
    rows[7] = { id: 'gone', at: -1 }
    page = await readOlder(await readAgain(page, r), r)
    page = await readOlder(page, r)
    expect(new Set(ids(page)).size).toBe(page.rows.length)
  })
})
