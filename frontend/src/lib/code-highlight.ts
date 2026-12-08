import DOMPurify from 'dompurify'
import hljs from 'highlight.js/lib/core'
import { HIGHLIGHT_GRAMMARS } from './highlight-grammars'
import { HIGHLIGHT_MAX_CHARS } from './workspace-files'

// Source highlighting for a workspace file viewer, shared by both consoles.
// Registered once, in the viewer's own chunk, on the shared highlight.js core
// (the web console's chat Markdown registers its few there too; the desktop
// chat has an instance of its own). The output is class-named spans only:
// each console styles `.hljs-*` itself.

for (const [name, language] of Object.entries(HIGHLIGHT_GRAMMARS)) {
  if (!hljs.getLanguage(name)) hljs.registerLanguage(name, language)
}

function escapeHtml(text: string): string {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

/**
 * Source as highlighted HTML, or escaped text when the language is unknown
 * or the file is too long to colour without stalling the page. hljs escapes
 * the text and adds only its own spans; the sanitizer holds it to exactly
 * that, so a file can never put markup on the page.
 */
export function highlightSource(text: string, language: string | undefined): string {
  if (!language || !hljs.getLanguage(language) || text.length > HIGHLIGHT_MAX_CHARS) {
    return escapeHtml(text)
  }
  try {
    const html = hljs.highlight(text, { language, ignoreIllegals: true }).value
    return String(DOMPurify.sanitize(html, { ALLOWED_TAGS: ['span'], ALLOWED_ATTR: ['class'] }))
  } catch {
    return escapeHtml(text)
  }
}
