import { useVoiceWave } from '@/views/chat/useVoiceWave'

/**
 * The live waveform shown in place of the text field while a take is being
 * recorded. The drawing is shared with the web console; the markup is ours.
 */
export function VoiceWave({ analyser, startedAt }: { analyser: AnalyserNode; startedAt: number }) {
  const { canvasRef, elapsed } = useVoiceWave(analyser, startedAt)
  return (
    <div className="composer-voice" data-testid="composer-voice-wave">
      <canvas ref={canvasRef} aria-hidden />
      <span className="composer-voice__time" role="timer">
        {elapsed}
      </span>
    </div>
  )
}
