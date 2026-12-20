import { useEffect, useState } from 'react'
import { api } from '../../api/client'
import type { Transcription, TranscriptionOverview } from '../../api/types'
import { errorMessage } from '../../lib/format'

const POLL_INTERVAL_MS = 700

/** The methods the server offers (asked once per video while `enabled`). */
export function useTranscriptionOverview(
  videoId: string,
  enabled: boolean,
): { overview: TranscriptionOverview | null; error: string | null } {
  const [result, setResult] = useState<{
    videoId: string
    overview: TranscriptionOverview | null
    error: string | null
  } | null>(null)
  const loaded = result?.videoId === videoId

  useEffect(() => {
    if (!enabled || loaded) return
    const controller = new AbortController()
    api.getTranscriptions(videoId, controller.signal).then(
      (overview) => setResult({ videoId, overview, error: null }),
      (error: unknown) => {
        if (!controller.signal.aborted) {
          setResult({ videoId, overview: null, error: errorMessage(error) })
        }
      },
    )
    return () => controller.abort()
  }, [videoId, enabled, loaded])

  return loaded
    ? { overview: result.overview, error: result.error }
    : { overview: null, error: null }
}

export type TranscriptionStatus =
  | { kind: 'off' }
  | { kind: 'starting' }
  /** On the server; `progress` 0–1, or null while waiting its turn behind `queuePosition` others. */
  | { kind: 'running'; progress: number | null; queuePosition: number | null }
  | { kind: 'ready'; transcription: Transcription }
  | { kind: 'failed'; error: string }

export interface TranscriptionJob {
  status: TranscriptionStatus
  /** Ask again after a failure. */
  retry: () => void
  /** Transcribe again even though it was done (needs an account). */
  redo: () => void
}

/**
 * The notes of the stem `source` by `method`, while `enabled`: asking starts the
 * transcription on the server if it was not done (seconds to minutes), then it is polled.
 */
export function useTranscription(
  videoId: string,
  source: string | null,
  method: string | null,
  tuning: string,
  enabled: boolean,
): TranscriptionJob {
  const [attempt, setAttempt] = useState({ count: 0, force: false })
  const active = enabled && source !== null && method !== null
  const key = active ? `${videoId}:${source}:${method}:${tuning}:${attempt.count}` : ''
  const [result, setResult] = useState<{ key: string; status: TranscriptionStatus } | null>(null)

  useEffect(() => {
    if (!active || source === null || method === null) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: number | undefined
    const show = (status: TranscriptionStatus) => {
      if (!signal.aborted) setResult({ key, status })
    }
    const poll = async (first: boolean) => {
      try {
        const state = first
          ? await api.transcribe(videoId, source, method, { tuning, force: attempt.force, signal })
          : await api.getTranscription(videoId, source, method, tuning, signal)
        if (state.status === 'completed' && state.transcription) {
          show({ kind: 'ready', transcription: state.transcription })
        } else if (state.status === 'failed') {
          show({ kind: 'failed', error: state.error ?? 'Transcription failed' })
        } else if (state.status === 'not_started') {
          show({ kind: 'failed', error: 'The transcription was lost; try again' })
        } else if (!signal.aborted) {
          show({
            kind: 'running',
            progress: state.status === 'analyzing' ? (state.progress ?? 0) : null,
            queuePosition: state.queuePosition,
          })
          timer = window.setTimeout(() => void poll(false), POLL_INTERVAL_MS)
        }
      } catch (error) {
        show({ kind: 'failed', error: errorMessage(error) })
      }
    }
    void poll(true)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [videoId, source, method, tuning, active, key, attempt.force])

  let status: TranscriptionStatus = { kind: 'off' }
  if (active) status = result?.key === key ? result.status : { kind: 'starting' }
  return {
    status,
    retry: () => setAttempt(({ count }) => ({ count: count + 1, force: false })),
    redo: () => setAttempt(({ count }) => ({ count: count + 1, force: true })),
  }
}
