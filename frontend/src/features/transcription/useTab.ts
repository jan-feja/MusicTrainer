import { useMemo, useState } from 'react'
import { api } from '../../api/client'
import type {
  BeatAnalysis,
  StemSet,
  TranscriptionExportFormat,
  TranscriptionMethod,
  Tuning,
} from '../../api/types'
import { errorMessage } from '../../lib/format'
import type { TabLaneData } from './TabLane'
import {
  type TranscribableStem,
  confidenceThreshold,
  defaultMethod,
  methodsFor,
  transcribableStems,
  tuningsFor,
} from './tab'
import {
  type TranscriptionJob,
  useTranscription,
  useTranscriptionOverview,
} from './useTranscription'

const METHOD_STORAGE_KEY = 'music-trainer:transcription-methods'
const VIEW_STORAGE_KEY = 'music-trainer:tab-view'
const tuningStorageKey = (videoId: string) => `music-trainer:tuning:${videoId}`

/** What the lane writes on each note: the fret, or the note's name (which needs no tuning). */
export type TabLabels = 'frets' | 'notes'

export interface Tab {
  enabled: boolean
  toggle: () => void
  stems: TranscribableStem[]
  source: TranscribableStem | null
  selectSource: (name: string) => void
  /** The methods for the chosen stem's instrument (unavailable ones too, to show why). */
  methods: TranscriptionMethod[]
  method: TranscriptionMethod | null
  selectMethod: (id: string) => void
  /** The tunings the stem can be written in; empty for stems without a tab. */
  tunings: Tuning[]
  tuning: Tuning | null
  /** How the song's guitar and bass are tuned; remembered per song. */
  selectTuning: (id: string) => void
  /** The share of the notes shown, the surest first (1: all). */
  sureShare: number
  setSureShare: (share: number) => void
  labels: TabLabels
  setLabels: (labels: TabLabels) => void
  job: TranscriptionJob
  /** How many notes are shown of how many, once transcribed. */
  shown: { notes: number; of: number } | null
  /** What the lane shows; null while off. */
  lane: TabLaneData | null
  /** The method list could not be loaded. */
  overviewError: string | null
  exporting: TranscriptionExportFormat | null
  exportError: string | null
  /** Download the shown notes as a file, its bars on the user's beat grid. */
  exportFile: (format: TranscriptionExportFormat) => void
  /** Export needs the beats and a finished transcription. */
  canExport: boolean
}

function readStorage<T>(key: string, fallback: T, valid: (value: unknown) => value is T): T {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(key) ?? 'null')
    return valid(value) ? value : fallback
  } catch {
    return fallback
  }
}

function writeStorage(key: string, value: unknown): void {
  try {
    localStorage.setItem(key, JSON.stringify(value))
  } catch {
    // private mode or full: the choice is just not remembered
  }
}

const isRecord = (value: unknown): value is Record<string, string> =>
  typeof value === 'object' && value !== null
const isString = (value: unknown): value is string => typeof value === 'string'
const isView = (value: unknown): value is { sureShare: number; labels: TabLabels } =>
  isRecord(value) &&
  typeof (value as { sureShare?: unknown }).sureShare === 'number' &&
  ['frets', 'notes'].includes((value as { labels?: unknown }).labels as string)

/**
 * The tab of one stem: which stem, method and tuning, which notes to show, the
 * transcription job, and export. Off until the user switches it on.
 */
export function useTab(
  videoId: string,
  separated: StemSet | null,
  beats: BeatAnalysis | null,
): Tab {
  const [enabled, setEnabled] = useState(false)
  const [sourceName, setSourceName] = useState<string | null>(null)
  const [methodId, setMethodId] = useState<string | null>(null)
  const [tuningId, setTuningId] = useState(() =>
    readStorage(tuningStorageKey(videoId), 'standard', isString),
  )
  const [view, setView] = useState(() =>
    readStorage(VIEW_STORAGE_KEY, { sureShare: 1, labels: 'frets' as TabLabels }, isView),
  )
  const [exporting, setExporting] = useState<TranscriptionExportFormat | null>(null)
  const [exportError, setExportError] = useState<string | null>(null)
  const { overview, error: overviewError } = useTranscriptionOverview(
    videoId,
    enabled && separated !== null,
  )

  const stems = useMemo(() => (separated ? transcribableStems(separated.stems) : []), [separated])
  const source = stems.find((stem) => stem.name === sourceName) ?? stems[0] ?? null
  const methods = overview && source ? methodsFor(overview, source.instrument) : []
  let method = methods.find((m) => m.id === methodId && m.available) ?? null
  if (!method && overview && source) {
    const remembered = readStorage(METHOD_STORAGE_KEY, {}, isRecord)[source.instrument]
    const id =
      methods.find((m) => m.id === remembered && m.available)?.id ??
      defaultMethod(overview, source.instrument)
    method = methods.find((m) => m.id === id) ?? null
  }
  const tunings = overview && source ? tuningsFor(overview, source.instrument) : []
  const tuning = tunings.find((t) => t.id === tuningId) ?? tunings[0] ?? null

  const job = useTranscription(
    videoId,
    source?.name ?? null,
    method?.id ?? null,
    tuning?.id ?? 'standard',
    enabled && separated !== null,
  )
  const notes = job.status.kind === 'ready' ? job.status.transcription.notes : null
  const minConfidence = useMemo(
    () => (notes ? confidenceThreshold(notes, view.sureShare) : 0),
    [notes, view.sureShare],
  )
  const shownNotes = useMemo(
    () => notes?.filter((note) => note.confidence >= minConfidence) ?? null,
    [notes, minConfidence],
  )
  const lane: TabLaneData | null =
    enabled && source && method
      ? {
          job,
          sourceLabel: source.label,
          methodName: method.name,
          notes: shownNotes,
          labels: view.labels,
          tuningName: tuning && tuning.id !== 'standard' ? tuning.name : null,
        }
      : null
  const canExport = job.status.kind === 'ready' && beats !== null && beats.beats.length >= 2

  const exportFile = (format: TranscriptionExportFormat) => {
    if (!source || !method || !canExport) return
    setExporting(format)
    setExportError(null)
    api
      .exportTranscription(videoId, source.name, method.id, format, beats?.hints ?? null, {
        tuning: tuning?.id ?? 'standard',
        minConfidence,
      })
      .then(({ blob, fileName }) => {
        const url = URL.createObjectURL(blob)
        const link = document.createElement('a')
        link.href = url
        link.download = fileName
        document.body.append(link)
        link.click()
        link.remove()
        window.setTimeout(() => URL.revokeObjectURL(url), 10_000)
      })
      .catch((error: unknown) => setExportError(errorMessage(error)))
      .finally(() => setExporting(null))
  }

  const changeView = (change: Partial<typeof view>) => {
    const next = { ...view, ...change }
    setView(next)
    writeStorage(VIEW_STORAGE_KEY, next)
  }

  return {
    enabled,
    toggle: () => setEnabled((on) => !on),
    stems,
    source,
    selectSource: (name) => {
      setSourceName(name)
      setMethodId(null) // the remembered method of the new stem's instrument
    },
    methods,
    method,
    selectMethod: (id) => {
      setMethodId(id)
      if (source) {
        const remembered = readStorage(METHOD_STORAGE_KEY, {}, isRecord)
        writeStorage(METHOD_STORAGE_KEY, { ...remembered, [source.instrument]: id })
      }
    },
    tunings,
    tuning,
    selectTuning: (id) => {
      setTuningId(id)
      writeStorage(tuningStorageKey(videoId), id)
    },
    sureShare: view.sureShare,
    setSureShare: (sureShare) => changeView({ sureShare }),
    labels: view.labels,
    setLabels: (labels) => changeView({ labels }),
    job,
    shown: notes && shownNotes ? { notes: shownNotes.length, of: notes.length } : null,
    lane,
    overviewError,
    exporting,
    exportError,
    exportFile,
    canExport,
  }
}
