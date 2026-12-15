import { useEffect, useRef, useState } from 'react'
import { formatElapsed, frameLevel, pushLevel } from '~/lib/voice-input'

const BAR_WIDTH = 2
const BAR_GAP = 2
/** One bar per this many milliseconds, so the wave scrolls at a steady pace. */
const BAR_INTERVAL_MS = 60

/**
 * The live waveform shown in place of the text field while a take is being
 * recorded: one bar per moment, newest on the right, tall when the user is
 * speaking and a flat line in silence.
 */
export function VoiceWave({ analyser, startedAt }: { analyser: AnalyserNode; startedAt: number }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [elapsed, setElapsed] = useState(0)

  useEffect(() => {
    const timer = window.setInterval(() => setElapsed(Date.now() - startedAt), 250)
    return () => window.clearInterval(timer)
  }, [startedAt])

  useEffect(() => {
    const canvas = canvasRef.current
    const context = canvas?.getContext('2d')
    if (!canvas || !context) return

    const samples = new Uint8Array(analyser.fftSize)
    let levels: number[] = []
    let peak = 0
    let lastBar = 0
    let frame = 0

    const draw = (now: number) => {
      frame = requestAnimationFrame(draw)
      analyser.getByteTimeDomainData(samples)
      // The loudest frame since the last bar, so a short syllable still shows.
      peak = Math.max(peak, frameLevel(samples))

      const ratio = window.devicePixelRatio || 1
      const width = canvas.clientWidth
      const height = canvas.clientHeight
      if (canvas.width !== Math.round(width * ratio)) canvas.width = Math.round(width * ratio)
      if (canvas.height !== Math.round(height * ratio)) canvas.height = Math.round(height * ratio)

      const capacity = Math.max(1, Math.floor(width / (BAR_WIDTH + BAR_GAP)))
      if (now - lastBar >= BAR_INTERVAL_MS) {
        levels = pushLevel(levels, peak, capacity)
        peak = 0
        lastBar = now
      }

      context.setTransform(ratio, 0, 0, ratio, 0, 0)
      context.clearRect(0, 0, width, height)
      context.fillStyle = getComputedStyle(canvas).color
      const shown = levels.slice(-capacity)
      const offset = width - shown.length * (BAR_WIDTH + BAR_GAP)
      shown.forEach((level, index) => {
        const bar = Math.max(2, level * height)
        context.fillRect(offset + index * (BAR_WIDTH + BAR_GAP), (height - bar) / 2, BAR_WIDTH, bar)
      })
    }
    frame = requestAnimationFrame(draw)
    return () => cancelAnimationFrame(frame)
  }, [analyser])

  return (
    <div className="composer-voice" data-testid="composer-voice-wave">
      <canvas ref={canvasRef} aria-hidden />
      <span className="composer-voice__time" role="timer">
        {formatElapsed(elapsed)}
      </span>
    </div>
  )
}
