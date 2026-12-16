import { create } from 'zustand'

/**
 * Asks the mounted agent switcher to open (the command palette's "Switch
 * agent…"). A counter, not a flag: each request is one opening.
 */
export const useAgentSwitcherRequest = create<{ nonce: number; request(): void }>((set) => ({
  nonce: 0,
  request: () => set((s) => ({ nonce: s.nonce + 1 })),
}))
