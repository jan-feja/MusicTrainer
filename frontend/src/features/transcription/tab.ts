/**
 * Transcriptions shown as a tab (guitar, bass) or a piano roll (other stems):
 * pure helpers for the lane and its controls.
 */
import type {
  StemInfo,
  TranscribedNote,
  Transcription,
  TranscriptionInstrument,
  TranscriptionMethod,
  TranscriptionOverview,
  Tuning,
} from '../../api/types'
import { orderStems, quietStems, stemLabel } from '../stems/stems'

const PITCH_CLASSES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']

/** Stems without pitched notes to transcribe. */
const NOT_TRANSCRIBED = new Set(['drums'])

/** More notes than this in view: no labels at all, only where the notes are. */
export const MAX_LABELLED_NOTES = 1500

/** Lane layout in pixels: a tab row per string, padding above and below, a piano roll's height. */
export const ROW = 14
export const PAD = 6
export const ROLL_HEIGHT = 96
/** A strip under a tab's strings for the "zoom in" hint, so it covers no label. */
export const HINT_STRIP = 11

/** Height of the lane: one row per string for a tab (6 until the notes are there), else a piano roll. */
export function laneHeight(transcription: Transcription | null): number {
  const rows = transcription ? transcription.tuning.length : 6
  return rows > 0 ? rows * ROW + 2 * PAD + HINT_STRIP : ROLL_HEIGHT
}

/** What the server calls the stem's instrument (as in services/transcription.py). */
export function instrumentOf(stem: string): TranscriptionInstrument {
  if (stem.startsWith('guitar')) return 'guitar'
  if (stem.startsWith('bass')) return 'bass'
  return 'other'
}

/** 'C4', 'A#2', ... (MIDI 60 = C4). */
export function pitchName(pitch: number): string {
  return `${PITCH_CLASSES[pitch % 12]}${Math.floor(pitch / 12) - 1}`
}

/**
 * The open strings' names from the highest to the lowest, as a tab shows them:
 * standard guitar tuning gives e B G D A E (the high string lower-case).
 */
export function stringNames(tuning: readonly number[]): string[] {
  const names = [...tuning].reverse().map((pitch) => PITCH_CLASSES[pitch % 12])
  const lowest = names[names.length - 1]
  if (names.length > 1 && names[0] === lowest) names[0] = names[0].toLowerCase()
  return names
}

/** Pixels a label takes: ~7 per character and a little padding. */
function labelWidth(text: string): number {
  return text.length * 7 + 6
}

/** What a note's label says: its fret, or its name (e.g. 'D2'). */
export function noteLabel(note: TranscribedNote, labels: 'frets' | 'notes'): string {
  return labels === 'notes' || note.fret === null ? pitchName(note.pitch) : String(note.fret)
}

/**
 * Which of the notes (in time order) show their label at this zoom: a label that
 * would overlap the previous one on its string is left out (its note still shows
 * as a bar). Notes that start before `start` get none.
 */
export function fretLabels(
  notes: readonly TranscribedNote[],
  start: number,
  pixelsPerSecond: number,
  labels: 'frets' | 'notes' = 'frets',
): boolean[] {
  const lastRight = new Map<number, number>()
  return notes.map((note) => {
    if (note.string === null || note.fret === null || note.start < start) return false
    const centre = (note.start - start) * pixelsPerSecond
    const half = labelWidth(noteLabel(note, labels)) / 2
    if (centre - half < (lastRight.get(note.string) ?? -Infinity) + 1) return false
    lastRight.set(note.string, centre + half)
    return true
  })
}

export interface TranscribableStem {
  name: string
  label: string
  instrument: TranscriptionInstrument
  /** Hardly in the song. */
  quiet: boolean
}

/** The stems that can be transcribed, guitars first, then in display order; quiet ones last. */
export function transcribableStems(stems: readonly StemInfo[]): TranscribableStem[] {
  const quiet = quietStems(stems)
  const rank = (stem: StemInfo) =>
    (quiet.has(stem.name) ? 10 : 0) + { guitar: 0, bass: 1, other: 2 }[instrumentOf(stem.name)]
  return orderStems(stems.filter((stem) => !NOT_TRANSCRIBED.has(stem.name)))
    .sort((a, b) => rank(a) - rank(b))
    .map((stem) => ({
      name: stem.name,
      label: stemLabel(stem.name).replace('_', ' '),
      instrument: instrumentOf(stem.name),
      quiet: quiet.has(stem.name),
    }))
}

/** The methods that transcribe `instrument`, available ones first. */
export function methodsFor(
  overview: TranscriptionOverview,
  instrument: TranscriptionInstrument,
): TranscriptionMethod[] {
  return overview.methods
    .filter((method) => method.instruments.includes(instrument))
    .sort((a, b) => Number(b.available) - Number(a.available))
}

/** The method to start with: the server's default for the instrument, if it can run. */
export function defaultMethod(
  overview: TranscriptionOverview,
  instrument: TranscriptionInstrument,
): string | null {
  const methods = methodsFor(overview, instrument)
  const preferred = methods.find((m) => m.id === overview.defaults[instrument] && m.available)
  return (preferred ?? methods.find((m) => m.available))?.id ?? null
}

/** The tunings that apply to an instrument, as the select lists them (none without a tab). */
export function tuningsFor(
  overview: TranscriptionOverview,
  instrument: TranscriptionInstrument,
): Tuning[] {
  return instrument === 'other' ? [] : overview.tunings
}

/** Shares of the notes the lane can keep, surest first (1: all of them). */
export const SURE_SHARES = [1, 0.75, 0.5, 0.25, 0.1] as const

/**
 * The confidence a note needs to be among the surest `share` of `notes` (0: every note).
 * Measured on separated guitar stems, Guitab's surest quarter is right about 3 times in 4,
 * against 55 % for all its notes (experiments/transcription_methods/calibrate_confidence.py).
 */
export function confidenceThreshold(notes: readonly TranscribedNote[], share: number): number {
  if (share >= 1 || notes.length === 0) return 0
  const sorted = notes.map((note) => note.confidence).sort((a, b) => b - a)
  const keep = Math.max(1, Math.round(sorted.length * share))
  return sorted[keep - 1]
}

/** The notes sounding at some point in [start, end), in time order (`notes` sorted by start). */
export function notesInView(
  notes: readonly TranscribedNote[],
  start: number,
  end: number,
): TranscribedNote[] {
  // the first note starting at or after `end` ends the search; longer notes start before `start`
  let high = notes.length
  let low = 0
  while (low < high) {
    const middle = (low + high) >> 1
    if (notes[middle].start < end) low = middle + 1
    else high = middle
  }
  const shown: TranscribedNote[] = []
  for (let i = 0; i < low; i++) {
    if (notes[i].end > start) shown.push(notes[i])
  }
  return shown
}

/** The notes sounding at `time`. */
export function notesAt(notes: readonly TranscribedNote[], time: number): TranscribedNote[] {
  return notesInView(notes, time, time + 1e-6)
}

/** The pitch range a piano roll shows: the notes' range, at least an octave. */
export function pitchRange(notes: readonly TranscribedNote[]): { low: number; high: number } {
  if (notes.length === 0) return { low: 48, high: 72 }
  let low = notes[0].pitch
  let high = notes[0].pitch
  for (const note of notes) {
    low = Math.min(low, note.pitch)
    high = Math.max(high, note.pitch)
  }
  const missing = Math.max(0, 12 - (high - low))
  return { low: low - Math.floor(missing / 2), high: high + Math.ceil(missing / 2) }
}
