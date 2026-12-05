import { describe, expect, it } from 'vitest'
import type { TranscribedNote, TranscriptionOverview } from '../../api/types'
import {
  defaultMethod,
  fretLabels,
  laneHeight,
  methodsFor,
  notesAt,
  notesInView,
  pitchName,
  pitchRange,
  stringNames,
  transcribableStems,
} from './tab'

function note(start: number, end: number, pitch = 64): TranscribedNote {
  return { start, end, pitch, string: 1, fret: 0, confidence: 1 }
}

const OVERVIEW: TranscriptionOverview = {
  methods: [
    {
      id: 'guitab',
      name: 'Guitab',
      description: '',
      instruments: ['guitar'],
      fromMix: false,
      available: true,
      unavailableReason: null,
      licence: '',
    },
    {
      id: 'muscriptor',
      name: 'MuScriptor',
      description: '',
      instruments: ['guitar', 'bass', 'other'],
      fromMix: false,
      available: false,
      unavailableReason: 'not installed',
      licence: '',
    },
    {
      id: 'basic-pitch',
      name: 'Basic Pitch',
      description: '',
      instruments: ['guitar', 'bass', 'other'],
      fromMix: false,
      available: true,
      unavailableReason: null,
      licence: '',
    },
  ],
  defaults: { guitar: 'guitab', bass: 'basic-pitch', other: 'basic-pitch' },
  results: [],
}

describe('tab helpers', () => {
  it('names strings from the highest, the high E in lower case', () => {
    expect(stringNames([40, 45, 50, 55, 59, 64])).toEqual(['e', 'B', 'G', 'D', 'A', 'E'])
    expect(stringNames([28, 33, 38, 43])).toEqual(['G', 'D', 'A', 'E'])
    expect(pitchName(60)).toBe('C4')
    expect(pitchName(40)).toBe('E2')
  })

  it('offers pitched stems, guitars first and quiet ones last', () => {
    const stems = ['drums', 'bass', 'vocals', 'guitar', 'piano', 'other'].map((name) => ({
      name,
      file: `${name}.flac`,
      rms: name === 'piano' ? 0.001 : 0.1,
    }))
    const offered = transcribableStems(stems)
    expect(offered.map((s) => s.name)).toEqual(['guitar', 'bass', 'vocals', 'other', 'piano'])
    expect(offered[0]).toEqual({
      name: 'guitar',
      label: 'Guitar',
      instrument: 'guitar',
      quiet: false,
    })
    expect(offered.at(-1)?.quiet).toBe(true)
  })

  it('picks the default method that can run, unavailable ones listed last', () => {
    expect(methodsFor(OVERVIEW, 'guitar').map((m) => m.id)).toEqual([
      'guitab',
      'basic-pitch',
      'muscriptor',
    ])
    expect(defaultMethod(OVERVIEW, 'guitar')).toBe('guitab')
    expect(defaultMethod(OVERVIEW, 'bass')).toBe('basic-pitch')
    const noGuitab = {
      ...OVERVIEW,
      methods: OVERVIEW.methods.map((m) => (m.id === 'guitab' ? { ...m, available: false } : m)),
    }
    expect(defaultMethod(noGuitab, 'guitar')).toBe('basic-pitch')
  })

  it('finds the notes in view, also long ones that started before', () => {
    const notes = [note(0, 10), note(1, 1.5), note(2, 3), note(5, 6), note(9, 9.5)]
    expect(notesInView(notes, 2.5, 5.5).map((n) => n.start)).toEqual([0, 2, 5])
    expect(notesInView(notes, 6, 9).map((n) => n.start)).toEqual([0])
    expect(notesAt(notes, 1.2).map((n) => n.start)).toEqual([0, 1])
    expect(notesInView([], 0, 1)).toEqual([])
  })

  it('leaves out fret numbers that would overlap on their string', () => {
    const at = (start: number, string: number, fret: number): TranscribedNote => ({
      start,
      end: start + 0.1,
      pitch: 64,
      string,
      fret,
      confidence: 1,
    })
    // 100 px per second: notes 0.05 s apart are 5 px apart, too close for a 13 px number
    const notes = [at(1.0, 1, 3), at(1.05, 1, 5), at(1.05, 2, 12), at(1.2, 1, 7), at(0.5, 3, 0)]
    expect(fretLabels(notes, 1.0, 100)).toEqual([true, false, true, true, false])
    // zoomed in (1000 px per second) all fit; the note before the view never gets one
    expect(fretLabels(notes, 1.0, 1000)).toEqual([true, true, true, true, false])
  })

  it('sizes the lane by strings and the piano roll by pitch range', () => {
    const guitar = { tuning: [40, 45, 50, 55, 59, 64] } as Parameters<typeof laneHeight>[0]
    const bass = { tuning: [28, 33, 38, 43] } as Parameters<typeof laneHeight>[0]
    expect(laneHeight(guitar)).toBeGreaterThan(laneHeight(bass))
    expect(pitchRange([note(0, 1, 60), note(1, 2, 62)])).toEqual({ low: 55, high: 67 })
    expect(pitchRange([note(0, 1, 40), note(1, 2, 70)])).toEqual({ low: 40, high: 70 })
  })
})
