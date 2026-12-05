import { useMemo, useState } from 'react'
import { api } from '../../api/client'
import type {
  BeatAnalysis,
  StemSet,
  TranscriptionExportFormat,
  TranscriptionInstrument,
  TranscriptionMethod,
} from '../../api/types'
import { errorMessage } from '../../lib/format'
import type { TabLaneData } from './TabLane'
import { type TranscribableStem, defaultMethod, methodsFor, transcribableStems } from './tab'
import {
  type TranscriptionJob,
  useTranscription,
  useTranscriptionOverview,
} from './useTranscription'

const METHOD_STORAGE_KEY = 'music-trainer:transcription-methods'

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
  job: TranscriptionJob
  /** What the lane shows; null while off. */
  lane: TabLaneData | null
  /** The method list could not be loaded. */
  overviewError: string | null
  exporting: TranscriptionExportFormat | null
  exportError: string | null
  /** Download the transcription as a file, its bars on the user's beat grid. */
  exportFile: (format: TranscriptionExportFormat) => void
  /** Export needs the beats and a finished transcription. */
  canExport: boolean
}

function storedMethods(): Partial<Record<TranscriptionInstrument, string>> {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(METHOD_STORAGE_KEY) ?? '{}')
    return typeof value === 'object' && value !== null ? value : {}
  } catch {
    return {}
  }
}

function storeMethod(instrument: TranscriptionInstrument, method: string): void {
  try {
    localStorage.setItem(
      METHOD_STORAGE_KEY,
      JSON.stringify({ ...storedMethods(), [instrument]: method }),
    )
  } catch {
    // private mode or full: the choice is just not remembered
  }
}

/**
 * The tab of one stem: which stem and method, the transcription job, and export.
 * Off until the user switches it on; the last method per instrument is remembered.
 */
export function useTab(
  videoId: string,
  separated: StemSet | null,
  beats: BeatAnalysis | null,
): Tab {
  const [enabled, setEnabled] = useState(false)
  const [sourceName, setSourceName] = useState<string | null>(null)
  const [methodId, setMethodId] = useState<string | null>(null)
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
    const remembered = storedMethods()[source.instrument]
    const id =
      methods.find((m) => m.id === remembered && m.available)?.id ??
      defaultMethod(overview, source.instrument)
    method = methods.find((m) => m.id === id) ?? null
  }

  const job = useTranscription(
    videoId,
    source?.name ?? null,
    method?.id ?? null,
    enabled && separated !== null,
  )
  const lane: TabLaneData | null =
    enabled && source && method ? { job, sourceLabel: source.label, methodName: method.name } : null
  const canExport = job.status.kind === 'ready' && beats !== null && beats.beats.length >= 2

  const exportFile = (format: TranscriptionExportFormat) => {
    if (!source || !method || !canExport) return
    setExporting(format)
    setExportError(null)
    api
      .exportTranscription(videoId, source.name, method.id, format, beats?.hints ?? null)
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
      if (source) storeMethod(source.instrument, id)
    },
    job,
    lane,
    overviewError,
    exporting,
    exportError,
    exportFile,
    canExport,
  }
}
