import { memo, useEffect, useRef, useState } from 'react'
import type { TranscribedNote, Transcription } from '../../api/types'
import type { TimeView } from '../player/timelineView'
import {
  MAX_LABELLED_NOTES,
  PAD,
  ROLL_HEIGHT,
  ROW,
  fretLabels,
  laneHeight,
  noteLabel,
  notesAt,
  notesInView,
  pitchName,
  pitchRange,
  stringNames,
} from './tab'
import type { TranscriptionJob } from './useTranscription'
import styles from './TabLane.module.css'

export interface TabLaneData {
  job: TranscriptionJob
  /** e.g. 'Guitar', 'Guitar (centre)'. */
  sourceLabel: string
  /** e.g. 'Guitab'. */
  methodName: string
  /** The notes to show (the surest ones, if the user chose so); null until transcribed. */
  notes: readonly TranscribedNote[] | null
  /** Write frets or note names on the notes. */
  labels: 'frets' | 'notes'
  /** The tuning, unless standard (e.g. 'Drop D (D A D G B E)'). */
  tuningName: string | null
}

function isTab(transcription: Transcription): boolean {
  return transcription.tuning.length > 0
}

function ready(data: TabLaneData): Transcription | null {
  return data.job.status.kind === 'ready' ? data.job.status.transcription : null
}

/** Left column of the tab lane: what it shows, by which method, and the string names. */
export function TabLaneHeader({ data }: { data: TabLaneData }) {
  const transcription = ready(data)
  const height = laneHeight(transcription)
  const tab = transcription && isTab(transcription)
  return (
    <div className={styles.header} style={{ height }}>
      <span className={styles.titles}>
        <span className={styles.title}>{tab || !transcription ? 'Tab' : 'Notes'}</span>
        <span className={styles.source}>{data.sourceLabel}</span>
        <span className={styles.method}>{data.methodName}</span>
        {tab && data.tuningName && (
          <span className={styles.method} title={data.tuningName}>
            {data.tuningName.split(' (')[0]}
          </span>
        )}
      </span>
      {tab && (
        <span className={styles.strings} aria-hidden="true">
          {stringNames(transcription.tuning).map((name, row) => (
            <span key={row} style={{ top: PAD + row * ROW + ROW / 2 }}>
              {name}
            </span>
          ))}
        </span>
      )}
    </div>
  )
}

interface TabLaneProps {
  data: TabLaneData
  view: TimeView
  currentTime: number
}

/** The transcription along the shown part of the song: a tab, or a piano roll for other stems. */
export function TabLane({ data, view, currentTime }: TabLaneProps) {
  const { status } = data.job
  const transcription = ready(data)
  const height = laneHeight(transcription)
  const laneRef = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  const measured = status.kind === 'ready'

  useEffect(() => {
    const lane = laneRef.current
    if (!lane) return
    const observer = new ResizeObserver(([entry]) => setWidth(Math.round(entry.contentRect.width)))
    observer.observe(lane)
    return () => observer.disconnect()
  }, [measured])

  if (status.kind !== 'ready') {
    return (
      <div className={styles.lane} style={{ height }}>
        <LaneMessage data={data} />
      </div>
    )
  }
  const notes = data.notes ?? status.transcription.notes
  return (
    <div
      ref={laneRef}
      className={styles.lane}
      style={{ height }}
      aria-label={`${data.sourceLabel} transcribed by ${data.methodName}`}
    >
      {isTab(status.transcription) ? (
        <>
          <StringLines strings={status.transcription.tuning.length} />
          <TabNotes
            notes={notes}
            start={view.start}
            end={view.end}
            width={width}
            labels={data.labels}
          />
          <TabNotes
            notes={notesAt(notes, currentTime)}
            start={view.start}
            end={view.end}
            width={width}
            labels={data.labels}
            playing
          />
        </>
      ) : (
        <RollNotes notes={notes} start={view.start} end={view.end} currentTime={currentTime} />
      )}
      {notes.length === 0 && (
        <span className={styles.message}>
          {status.transcription.notes.length === 0 ? 'No notes found' : 'No notes this sure'}
        </span>
      )}
    </div>
  )
}

function LaneMessage({ data }: { data: TabLaneData }) {
  const { status, retry } = data.job
  switch (status.kind) {
    case 'off':
    case 'starting':
      return <span className={styles.message}>Asking for the notes…</span>
    case 'running':
      return (
        <span className={styles.message} role="status">
          {status.progress === null
            ? `Waiting to transcribe${status.queuePosition ? ` (${status.queuePosition} ahead)` : ''}…`
            : `Transcribing ${data.sourceLabel.toLowerCase()} with ${data.methodName}… ${Math.round(status.progress * 100)} %`}
        </span>
      )
    case 'failed':
      return (
        <span className={styles.error} role="alert">
          Notes not available: {status.error}
          <button
            type="button"
            className="button button-small"
            onClick={retry}
            onPointerDown={(event) => event.stopPropagation()} // not a seek
          >
            Try again
          </button>
        </span>
      )
    case 'ready':
      return null
  }
}

function StringLines({ strings }: { strings: number }) {
  return (
    <>
      {Array.from({ length: strings }, (_, row) => (
        <span key={row} className={styles.string} style={{ top: PAD + row * ROW + ROW / 2 }} />
      ))}
    </>
  )
}

interface NotesProps {
  notes: readonly TranscribedNote[]
  start: number
  end: number
}

interface TabNotesProps extends NotesProps {
  /** The lane's width in pixels: decides which labels fit. */
  width: number
  labels: 'frets' | 'notes'
  /** The notes sounding now: drawn over the others, lit, all numbered. */
  playing?: boolean
}

/** Fret numbers on their strings, with a bar as long as the note rings. */
const TabNotes = memo(function TabNotes({
  notes,
  start,
  end,
  width,
  labels,
  playing = false,
}: TabNotesProps) {
  const length = end - start
  if (length <= 0) return null
  const shown = notesInView(notes, start, end)
  const labelled = playing
    ? shown.map((note) => note.start >= start)
    : shown.length <= MAX_LABELLED_NOTES && width > 0
      ? fretLabels(shown, start, width / length, labels)
      : shown.map(() => false)
  const hidden = labelled.some((on, i) => !on && shown[i].start >= start)
  const percent = (time: number) => ((time - start) / length) * 100
  return (
    <>
      {hidden && !playing && <span className={styles.hint}>Zoom in to read every note</span>}
      {shown.map((note, i) => {
        if (note.string === null || note.fret === null) return null
        const top = PAD + (note.string - 1) * ROW + ROW / 2
        const left = Math.max(0, percent(note.start))
        const right = Math.min(100, percent(note.end))
        const title = noteTitle(note)
        return (
          <span
            key={`${note.start}:${note.string}`}
            className={styles.note}
            data-playing={playing}
            style={{ top, opacity: playing ? 1 : 0.45 + 0.55 * note.confidence }}
            title={title}
          >
            <span
              className={styles.sustain}
              style={{ left: `${left}%`, width: `${Math.max(0, right - left)}%` }}
            />
            {labelled[i] && (
              <span className={styles.fret} style={{ left: `${percent(note.start)}%` }}>
                {noteLabel(note, labels)}
              </span>
            )}
          </span>
        )
      })}
    </>
  )
})

function percentText(value: number): string {
  return `${Math.round(value * 100)} %`
}

/** A note's tooltip: what, where, and how sure. */
function noteTitle(note: TranscribedNote): string {
  const string =
    note.stringConfidence === null ? '' : ` (string ${percentText(note.stringConfidence)} sure)`
  return (
    `${pitchName(note.pitch)}: string ${note.string}, fret ${note.fret}${string}; ` +
    `${note.start.toFixed(2)} s, ${percentText(note.confidence)} sure`
  )
}

/** Other stems: each note a bar at its pitch, the ones sounding now lit. */
function RollNotes({ notes, start, end, currentTime }: NotesProps & { currentTime: number }) {
  const length = end - start
  if (length <= 0) return null
  const { low, high } = pitchRange(notes)
  const rowHeight = (ROLL_HEIGHT - 2 * PAD) / (high - low + 1)
  const percent = (time: number) => ((time - start) / length) * 100
  return (
    <>
      {notesInView(notes, start, end).map((note) => {
        const left = Math.max(0, percent(note.start))
        const right = Math.min(100, percent(note.end))
        const playing = note.start <= currentTime && currentTime < note.end
        return (
          <span
            key={`${note.start}:${note.pitch}`}
            className={styles.rollNote}
            data-playing={playing}
            style={{
              left: `${left}%`,
              width: `${Math.max(0.2, right - left)}%`,
              top: PAD + (high - note.pitch) * rowHeight,
              height: Math.max(2, rowHeight - 1),
              opacity: playing ? 1 : 0.45 + 0.55 * note.confidence,
            }}
            title={`${pitchName(note.pitch)}: ${note.start.toFixed(2)} s, ${percentText(note.confidence)} sure`}
          />
        )
      })}
    </>
  )
}
