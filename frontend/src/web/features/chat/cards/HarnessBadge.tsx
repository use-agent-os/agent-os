import anthropicMark from '@/assets/harness/anthropic.svg'
import geminiMark from '@/assets/harness/gemini.svg'
import openaiMark from '@/assets/harness/openai.svg'
import opencodeMark from '@/assets/harness/opencode.png'
import { harnessMonogram } from '@/views/chat/transcript/harness'

/**
 * Harness id → its brand mark, the ones the desktop's ACP cards draw
 * (desktop views/chat/acp.css). Monochrome marks are a CSS mask over the
 * harness tint; OpenCode's is a bitmap that fills the tile.
 */
const MASKS: Record<string, string> = {
  claude: anthropicMark,
  codex: openaiMark,
  gemini: geminiMark,
}
const RASTERS: Record<string, string> = {
  opencode: opencodeMark,
}

/** Whether `agentId` has a brand mark (else the badge is a monogram). */
export function hasHarnessMark(agentId: string): boolean {
  const id = agentId.trim().toLowerCase()
  return id in MASKS || id in RASTERS
}

/**
 * A coding harness's badge in a card's icon tile: its brand mark for the
 * harnesses we carry one for, a two-letter monogram otherwise. Decorative:
 * the card's title names the harness.
 */
export function HarnessBadge({ agentId, name }: { agentId: string; name: string }) {
  const id = agentId.trim().toLowerCase()
  const mask = MASKS[id]
  const raster = RASTERS[id]
  return (
    <span
      className="chat-tile chat-harness"
      data-acp-agent={id || 'unknown'}
      data-mark={mask ? 'mask' : raster ? 'raster' : 'mono'}
      aria-hidden
    >
      {mask ? (
        <span
          className="chat-harness-mark"
          style={{ maskImage: `url("${mask}")`, WebkitMaskImage: `url("${mask}")` }}
        />
      ) : raster ? (
        <img className="chat-harness-img" src={raster} alt="" draggable={false} />
      ) : (
        <span className="chat-harness-mono">{harnessMonogram(name || id || '?')}</span>
      )}
    </span>
  )
}
