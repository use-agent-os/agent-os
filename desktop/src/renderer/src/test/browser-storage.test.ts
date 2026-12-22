import { expect, it } from 'vitest'

it('uses independent browser stores with the renderer Storage prototype', () => {
  const key = 'test-storage-realm'
  expect(localStorage).toBeInstanceOf(Storage)
  expect(sessionStorage).toBeInstanceOf(Storage)
  localStorage.setItem(key, 'local')
  sessionStorage.setItem(key, 'session')
  expect(localStorage.getItem(key)).toBe('local')
  expect(sessionStorage.getItem(key)).toBe('session')
  localStorage.removeItem(key)
  sessionStorage.removeItem(key)
})
