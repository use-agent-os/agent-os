// Node's experimental Web Storage globals can shadow jsdom's stores.
// Use the same realm for storage instances and their prototype, including
// when a test spies on Storage.prototype. Main-process tests run in Node.
declare const jsdom: { window: Window & typeof globalThis }

if (typeof jsdom !== 'undefined') {
  for (const key of ['Storage', 'localStorage', 'sessionStorage'] as const) {
    Object.defineProperty(globalThis, key, {
      configurable: true,
      writable: true,
      value: jsdom.window[key],
    })
  }
}

export {}
