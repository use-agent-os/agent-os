import { describe, expect, it } from 'vitest'
import { SESSIONS_LIST_LIMIT } from '@/views/sessions/logic'
import { sessionsTotal } from './sessions-total'

describe('sessionsTotal', () => {
  it('counts the list itself below the limit, whatever was reported', () => {
    expect(sessionsTotal(3, 812)).toEqual({ truncated: false, total: 3, listed: 3 })
  })

  it('names the reported total once the list is full', () => {
    expect(sessionsTotal(SESSIONS_LIST_LIMIT, 812)).toEqual({
      truncated: true,
      total: 812,
      listed: SESSIONS_LIST_LIMIT,
    })
  })

  it('leaves the total unknown when a full list came without one', () => {
    expect(sessionsTotal(SESSIONS_LIST_LIMIT, null)).toEqual({
      truncated: true,
      total: null,
      listed: SESSIONS_LIST_LIMIT,
    })
  })

  it('is not truncated when pinned rows took the list past the reported total', () => {
    expect(sessionsTotal(SESSIONS_LIST_LIMIT + 2, SESSIONS_LIST_LIMIT + 2)).toEqual({
      truncated: false,
      total: SESSIONS_LIST_LIMIT + 2,
      listed: SESSIONS_LIST_LIMIT + 2,
    })
  })
})
