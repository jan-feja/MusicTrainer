import { useEffect, useMemo, useReducer, useRef, useState } from 'react'
import type { FollowedPresets, MixerSettings, PlayerSettings, Preset } from '../../api/types'
import { ExitFullscreenIcon, FullscreenIcon, PauseIcon, PlayIcon } from '../../components/icons'
import { formatTime } from '../../lib/format'
import { useLatest } from '../../lib/useLatest'
import { BeatSnapControls } from '../beats/BeatSnapControls'
import { BeatTicks } from '../beats/BeatTicks'
import { useChords } from '../chords/useChords'
import {
  type GridUnit,
  SNAP_LEAD_SECONDS,
  type SnapMode,
  createBeatGrid,
  shiftedBarStarts,
  describeGridLength,
  gridPoints,
  nextSnapMode,
  snapRegion,
  snapToGrid,
  stepOnGrid,
  stepsBetween,
} from '../beats/beatGrid'
import type { BeatTracking } from '../beats/useBeatTracking'
import { useSnapMode } from '../beats/useSnapMode'
import { MetronomeControls } from '../metronome/MetronomeControls'
import { useMetronome } from '../metronome/useMetronome'
import {
  initialLoopState,
  storedPosition,
  useReportPlayerSettings,
  useRestorePlayerSettings,
} from '../practice/playerSettings'
import { PresetMarks } from '../practice/PresetMarks'
import { FollowedPresetsList } from '../practice/FollowedPresetsList'
import { PresetsPanel } from '../practice/PresetsPanel'
import {
  type PracticeState,
  createPreset,
  newPresetId,
  isDefaultState,
  nextPresetName,
  matchesPreset,
  presetFromState,
  presetLoop,
  presetTags,
} from '../practice/presets'
import { usePracticeTime } from '../practice/usePracticeTime'
import { usePresets } from '../practice/usePresets'
import {
  mixerGains,
  withLevel,
  withMuteSwitched,
  withSoloToggled,
  withStemsEnabled,
} from '../stems/mixer'
import { StemsControls } from '../stems/StemsControls'
import { TrackLanes } from '../stems/TrackLanes'
import { useStemPlayer } from '../stems/useStemPlayer'
import { useStems } from '../stems/useStems'
import { TabControls } from '../transcription/TabControls'
import { useTab } from '../transcription/useTab'
import { LoopControls } from './LoopControls'
import { LOOP_NUDGE_SECONDS, getLoopRegion, loopJumpTarget, loopReducer } from './loop'
import { normalizePlaybackRate, stepPlaybackRate } from './playbackRate'
import { SeekBar } from './SeekBar'
import { ShortcutHelp } from './ShortcutHelp'
import { SpeedControl } from './SpeedControl'
import { TimelineOverview } from './TimelineOverview'
import { followPlayhead, visibleRange } from './timelineView'
import { useFullscreen } from './useFullscreen'
import { useVideoRecovery } from './useVideoRecovery'
import { usePlayerShortcuts } from './usePlayerShortcuts'
import { useGaplessLoop } from './useGaplessLoop'
import { useTimelineZoom } from './useTimelineZoom'
import { useVideoPlayback } from './useVideoPlayback'
import { VolumeControl } from './VolumeControl'
import { ZoomControls } from './ZoomControls'
import controlStyles from './PlayerControls.module.css'
import styles from './VideoPlayer.module.css'

const SEEK_STEP_SECONDS = 5
/** Shift + arrow on a loop handle, without snapping. */
const COARSE_NUDGE_SECONDS = 1
/** Shift + arrow on a loop handle, with snapping. */
const COARSE_GRID_STEPS = 4
/** Beat marks are drawn up to this many in view when snapping to beats; more would merge. */
const MAX_BEAT_MARKS = 600
/** Otherwise beat marks appear once this few are in view (zoomed in). */
const MAX_HELPER_BEAT_MARKS = 120
/** Bars are numbered once this few are in view. */
const MAX_BAR_NUMBERS = 40
/** Z without a loop zooms this far in around the playhead. */
const PLAIN_ZOOM_FACTOR = 8
const NO_PRESETS: Preset[] = []

type LoopPoint = 'start' | 'end'

/** A video's presets and player settings, and where to report changes to store them. */
export interface PlayerPractice {
  presets: Preset[]
  /** null: never opened; the player starts from its defaults. */
  settings: PlayerSettings | null
  onPresetsChange: (presets: Preset[]) => void
  onSettingsChange: (settings: PlayerSettings) => void
  /** The last save failed with this message. */
  saveError: string | null
  /** What the users the user follows made of the song: to try and copy, not to change. */
  followedPresets?: readonly FollowedPresets[]
  /** The music played `seconds` more (the practice history). */
  onPracticed?: (seconds: number, keepalive: boolean) => void
}

interface VideoPlayerProps {
  /** The library video; offers its stems (instruments separated on the server). */
  videoId?: string
  src: string
  /** Sections of the audio as WAV (`?start=&end=`); lets the loop play without a gap. */
  audioUrl?: string
  poster?: string
  autoPlay?: boolean
  /** Beat grid of the video; lets the loop snap to beats and bars. */
  beatTracking?: BeatTracking
  /** Presets and settings; without them nothing is restored or stored. */
  practice?: PlayerPractice
}

/**
 * Video player with speed control, a zoomable timeline and an A–B loop that
 * can snap to the beat grid, with the song's presets below it. Give it a `key` per video so its
 * state starts over when the video changes.
 */
export function VideoPlayer({
  videoId,
  src,
  audioUrl,
  poster,
  autoPlay = true,
  beatTracking,
  practice,
}: VideoPlayerProps) {
  const containerRef = useRef<HTMLDivElement>(null)
  const videoRef = useRef<HTMLVideoElement>(null)
  const initialSettings = practice?.settings ?? null
  const saved = usePresets(
    practice?.presets ?? NO_PRESETS,
    initialSettings?.activePresetId ?? null,
    practice?.onPresetsChange,
  )
  /** The followed user's preset being tried. */
  const [tried, setTried] = useState<{ owner: string; id: string } | null>(null)
  const [loop, dispatchLoop] = useReducer(loopReducer, null, () =>
    initialLoopState(initialSettings),
  )
  const [snapMode, setSnapMode] = useSnapMode(initialSettings?.snapMode ?? null)
  useRestorePlayerSettings(videoRef, initialSettings, loop)

  const [mixer, setMixer] = useState<MixerSettings | null>(initialSettings?.mixer ?? null)
  const stemsEnabled = mixer?.enabled ?? false
  const stems = useStems(videoId, stemsEnabled)
  const stemTracks = stems.status.kind === 'ready' ? stems.status.tracks : null
  const visibleStemTracks = useMemo(
    () => stemTracks?.filter((track) => !track.quiet) ?? [],
    [stemTracks],
  )
  const stemGains = useMemo(
    () => mixerGains(stemTracks?.map((track) => track.name) ?? [], mixer),
    [stemTracks, mixer],
  )

  const analysis = beatTracking?.analysis ?? null
  const grid = useMemo(
    () => (analysis && analysis.beats.length >= 2 ? createBeatGrid(analysis) : null),
    [analysis],
  )
  // the chord lane is part of the stem lanes, and its chords come from the pitched stems
  const chords = useChords(videoId ?? '', analysis, stemTracks !== null)
  // a stem's notes as a tab; shown in the stem lanes (which then appear even with stems off)
  const tab = useTab(videoId ?? '', stems.separated, analysis)
  const snapUnit: GridUnit | null = grid && snapMode !== 'off' ? snapMode : null
  const snapPoints = grid && snapUnit ? gridPoints(grid, snapUnit) : null
  // a loop snapped to the grid plays slightly early so the first note keeps its attack
  const lead = snapPoints ? SNAP_LEAD_SECONDS : 0
  const loopRef = useLatest(loop)
  const leadRef = useLatest(lead)

  const region = getLoopRegion(loop)
  const playedRegion =
    loop.enabled && region
      ? { start: Math.max(0, region.start - lead), end: region.end - lead }
      : null
  const expectedStart = loop.start !== null && loop.end === null ? loop.start - lead : null
  // the stems play loops gapless themselves
  const stemPlayer = useStemPlayer(videoRef, stemTracks, stemGains, playedRegion)
  const gaplessLoop = useGaplessLoop(
    videoRef,
    stemTracks ? undefined : audioUrl,
    playedRegion,
    expectedStart,
  )

  const playback = useVideoPlayback(videoRef, {
    onFrame: (video) => {
      if (stemPlayer.current?.tick()) return
      if (gaplessLoop.current?.tick()) return
      const target = loopJumpTarget(loopRef.current, video.currentTime, leadRef.current)
      if (target !== null) video.currentTime = target
    },
    // a loop that ends at the very end of the video: start over instead of stopping
    onEnded: (video) => {
      const region = getLoopRegion(loopRef.current)
      const playedElsewhere = gaplessLoop.current?.active || stemPlayer.current?.active
      if (loopRef.current.enabled && region && !playedElsewhere) {
        video.currentTime = Math.max(0, region.start - leadRef.current)
        video.play().catch(() => {})
      }
    },
    clock: () => stemPlayer.current?.position() ?? gaplessLoop.current?.position() ?? null,
  })
  // while the gapless loop or the stems play the sound, they also move the muted video
  const videoFollowsOtherSound = () =>
    Boolean(gaplessLoop.current?.active || stemPlayer.current?.active)
  const metronome = useMetronome(
    videoRef,
    grid,
    playedRegion,
    playback.getCurrentTime,
    videoFollowsOtherSound,
    initialSettings?.metronome?.volume,
  )
  usePracticeTime(playback.isPlaying, practice?.onPracticed)
  const { isFullscreen, toggleFullscreen } = useFullscreen(containerRef)
  const recovery = useVideoRecovery(videoRef, src)
  const duration = playback.duration
  const zoom = useTimelineZoom(duration)

  useReportPlayerSettings(
    {
      volume: playback.volume,
      muted: playback.isMuted,
      playbackRate: playback.playbackRate,
      snapMode,
      position: storedPosition(loop, playback.currentTime, playback.isPlaying),
      loopStart: loop.start,
      loopEnd: loop.end,
      loopEnabled: loop.enabled,
      activePresetId: saved.activeId,
      mixer,
      metronome: { enabled: metronome.enabled, volume: metronome.volume },
      gridHints: beatTracking?.hints ?? null,
    },
    duration > 0,
    initialSettings,
    practice?.onSettingsChange,
  )

  const { activeId } = saved

  // the loop that was open last time fills the timeline once the duration is known
  const [fittedAtStart, setFittedAtStart] = useState(false)
  if (!fittedAtStart && duration > 0) {
    setFittedAtStart(true)
    if (region) zoom.fit(region)
  }

  // a zoomed view moves on with the playhead
  const previousTime = useRef(playback.currentTime)
  useEffect(() => {
    const previous = previousTime.current
    previousTime.current = playback.currentTime
    if (!playback.isPlaying || !zoom.zoomed) return
    const next = followPlayhead(zoom.view, previous, playback.currentTime, duration)
    if (next) zoom.setView(next)
  }, [playback.currentTime, playback.isPlaying, zoom, duration])

  const snap = (time: number) => (snapPoints ? snapToGrid(snapPoints, time) : time)
  const setLoopPoint = (type: 'setStart' | 'setEnd' | 'moveStart' | 'moveEnd', time: number) =>
    dispatchLoop({ type, time, duration })
  const setLoopStartHere = () => setLoopPoint('setStart', snap(playback.getCurrentTime()))
  const setLoopEndHere = () => setLoopPoint('setEnd', snap(playback.getCurrentTime()))

  // with snapping, a dragged point jumps from grid point to grid point and never crosses the other
  const moveLoopStart = (time: number) => {
    const target = snap(time)
    if (snapPoints && loop.end !== null && target >= loop.end) return
    setLoopPoint('moveStart', target)
  }
  const moveLoopEnd = (time: number) => {
    const target = snap(time)
    if (snapPoints && loop.start !== null && target <= loop.start) return
    setLoopPoint('moveEnd', target)
  }

  /** One step earlier or later: a beat or bar when snapping, otherwise 50 ms (1 s coarse). */
  const nudgeLoopPoint = (point: LoopPoint, direction: -1 | 1, coarse = false) => {
    const time = point === 'start' ? loop.start : loop.end
    if (time === null) return
    const target = snapPoints
      ? stepOnGrid(snapPoints, time, direction * (coarse ? COARSE_GRID_STEPS : 1))
      : time + direction * (coarse ? COARSE_NUDGE_SECONDS : LOOP_NUDGE_SECONDS)
    if (point === 'start') moveLoopStart(target)
    else moveLoopEnd(target)
  }

  const snapLoopTo = (points: readonly number[]) => {
    const region = getLoopRegion(loop)
    if (region) {
      const snapped = snapRegion(points, region.start, region.end)
      if (snapped) dispatchLoop({ type: 'setRegion', ...snapped, duration })
    } else if (loop.start !== null) {
      setLoopPoint('moveStart', snapToGrid(points, loop.start))
    } else if (loop.end !== null) {
      setLoopPoint('moveEnd', snapToGrid(points, loop.end))
    }
  }

  const changeSnapMode = (mode: SnapMode) => {
    setSnapMode(mode)
    if (grid && mode !== 'off') snapLoopTo(gridPoints(grid, mode))
  }

  const cycleSnapMode = () => {
    if (!grid) return
    let next = nextSnapMode(snapMode)
    if (next === 'bar' && grid.bars.length < 2) next = nextSnapMode(next)
    changeSnapMode(next)
  }

  const changeRate = (rate: number) => playback.setPlaybackRate(normalizePlaybackRate(rate))
  const stepRate = (steps: number) =>
    changeRate(stepPlaybackRate(videoRef.current?.playbackRate ?? playback.playbackRate, steps))

  // a new grid (new hints, moved bar starts): keep a snapped loop on it
  const [previousGrid, setPreviousGrid] = useState(grid)
  if (grid !== previousGrid) {
    setPreviousGrid(grid)
    if (previousGrid && grid && snapUnit) snapLoopTo(gridPoints(grid, snapUnit))
  }

  const moveBarStarts = (delta: -1 | 1) => {
    if (!analysis || !beatTracking) return
    const barStarts = shiftedBarStarts(analysis, playback.getCurrentTime(), delta)
    beatTracking.setHints({ ...analysis.hints, barStarts })
  }

  const resetBarStarts = () => {
    if (analysis && beatTracking) beatTracking.setHints({ ...analysis.hints, barStarts: [] })
  }

  const toggleLoop = () => dispatchLoop({ type: 'toggle' })
  const clearLoop = () => dispatchLoop({ type: 'clear' })

  // what a preset would keep; the mix only once the song has stems
  const stemsSeparated = ['available', 'loading', 'ready'].includes(stems.status.kind)
  const practiceState: PracticeState = {
    loop: region,
    snapMode,
    playbackRate: playback.playbackRate,
    mixer: stemsSeparated ? (mixer ?? withStemsEnabled(null, false)) : null,
    metronome: { enabled: metronome.enabled, volume: metronome.volume },
  }
  // the metronome opens off (audio needs a click): until it is switched, it matches the preset
  const activeMetronome = saved.active?.metronome
  const comparedState =
    activeMetronome && !metronome.touched
      ? {
          ...practiceState,
          metronome: { ...practiceState.metronome, enabled: activeMetronome.enabled },
        }
      : practiceState
  const triedPreset = practice?.followedPresets
    ?.find((followed) => followed.username === tried?.owner)
    ?.presets.find((preset) => preset.id === tried?.id)
  // tried until the player is changed
  const triedOn = triedPreset !== undefined && matchesPreset(triedPreset, practiceState)
  const presetModified = saved.active !== null && !matchesPreset(saved.active, comparedState)

  /** Set the player as the preset says: loop, snap, speed, stem mix, metronome. */
  const selectPreset = (id: string) => {
    const chosen = saved.presets.find((candidate) => candidate.id === id)
    if (!chosen) return
    saved.setActiveId(id)
    setTried(null)
    applyPreset(chosen)
  }
  /** Try someone else's preset: the player is set that way, no preset of the user's is chosen. */
  const tryPreset = (owner: string, preset: Preset) => {
    saved.setActiveId(null)
    setTried({ owner, id: preset.id })
    applyPreset(preset)
  }
  /** Copy someone else's preset to the user's own (and choose it). */
  const copyPreset = (preset: Preset) => {
    setTried(null)
    saved.add({ ...preset, id: newPresetId() })
    applyPreset(preset)
  }
  const applyPreset = (chosen: Preset) => {
    setSnapMode(chosen.snapMode)
    playback.setPlaybackRate(chosen.playbackRate)
    if (chosen.mixer) setMixer(chosen.mixer)
    if (chosen.metronome) {
      metronome.setVolume(chosen.metronome.volume)
      metronome.setOn(chosen.metronome.enabled)
    }
    const chosenLoop = presetLoop(chosen)
    if (chosenLoop) {
      dispatchLoop({ type: 'load', ...chosenLoop, duration })
      const chosenLead = grid && chosen.snapMode !== 'off' ? SNAP_LEAD_SECONDS : 0
      playback.seek(Math.max(0, chosenLoop.start - chosenLead))
      zoom.fit(chosenLoop)
    } else {
      dispatchLoop({ type: 'clear' })
      zoom.reset()
    }
  }
  /** The player as the song first opens: whole song, normal speed, stems and metronome off. */
  const selectDefault = () => {
    saved.setActiveId(null)
    setTried(null)
    setSnapMode('off')
    playback.setPlaybackRate(1)
    if (mixer) setMixer(withStemsEnabled(null, false))
    metronome.setOn(false)
    dispatchLoop({ type: 'clear' })
    zoom.reset()
    playback.seek(0)
  }
  const defaultActive = saved.active === null && isDefaultState(practiceState)

  const savePreset = (name?: string) => {
    if (!practice || (saved.active && !presetModified)) return
    saved.add(createPreset(saved.presets, practiceState, name))
  }
  const updatePreset = () => {
    const { active } = saved
    if (active) saved.replace(presetFromState(active.id, active.name, practiceState))
  }
  const deletePreset = (id: string) => {
    const doomed = saved.presets.find((candidate) => candidate.id === id)
    if (doomed && window.confirm(`Delete the preset “${doomed.name}”?`)) saved.remove(id)
  }
  const toggleZoom = () => {
    if (zoom.zoomed) zoom.reset()
    else if (region) zoom.fit(region)
    else zoom.zoomBy(1 / PLAIN_ZOOM_FACTOR, playback.getCurrentTime())
  }

  usePlayerShortcuts({
    togglePlay: playback.togglePlay,
    seekBackward: () => playback.seekBy(-SEEK_STEP_SECONDS),
    seekForward: () => playback.seekBy(SEEK_STEP_SECONDS),
    slower: () => stepRate(-1),
    faster: () => stepRate(1),
    setLoopStart: setLoopStartHere,
    setLoopEnd: setLoopEndHere,
    toggleLoop,
    clearLoop,
    savePreset: () => savePreset(),
    selectPreset: (key) => {
      if (key === '0') {
        selectDefault()
        return
      }
      const chosen = saved.presets[Number(key) - 1]
      if (chosen) selectPreset(chosen.id)
    },
    toggleZoom,
    cycleSnapMode,
    jumpToLoopStart: () => playback.seek(Math.max(0, (loop.start ?? 0) - lead)),
    toggleMute: playback.toggleMute,
    toggleFullscreen,
  })

  let lengthLabel: string | null = null
  if (region && snapPoints && snapUnit) {
    const steps = stepsBetween(snapPoints, region.start, region.end)
    lengthLabel = describeGridLength(steps, snapUnit, grid?.beatsPerBar ?? null)
  } else if (region) {
    lengthLabel = `${(region.end - region.start).toFixed(1)} s`
  }
  const stepLabel = snapUnit ? `1 ${snapUnit}` : `${LOOP_NUDGE_SECONDS * 1000} ms`

  const view = zoom.view
  const [firstBeat, lastBeat] = grid ? visibleRange(grid.beats, view) : [0, 0]
  const [firstBar, lastBar] = grid ? visibleRange(grid.bars, view) : [0, 0]
  const beatsInView = lastBeat - firstBeat
  const showBeatMarks =
    snapUnit === 'beat' ? beatsInView <= MAX_BEAT_MARKS : beatsInView <= MAX_HELPER_BEAT_MARKS

  return (
    <div>
      <div ref={containerRef} className={styles.player} data-fullscreen={isFullscreen}>
        <video
          ref={videoRef}
          className={styles.video}
          src={src}
          poster={poster}
          autoPlay={autoPlay}
          playsInline
          preload="auto"
          onClick={playback.togglePlay}
          onDoubleClick={toggleFullscreen}
        />
        {recovery.error && (
          <div className={styles.videoError} role="alert">
            <span>Video could not be played: {recovery.error}</span>
            <button type="button" className="button button-small" onClick={recovery.reload}>
              Reload video
            </button>
          </div>
        )}
        <div className={controlStyles.controls}>
          <SeekBar
            currentTime={playback.currentTime}
            duration={duration}
            view={view}
            loop={loop}
            onSeek={playback.seek}
            onMoveLoopStart={moveLoopStart}
            onMoveLoopEnd={moveLoopEnd}
            onNudgeLoopStart={(direction, coarse) => nudgeLoopPoint('start', direction, coarse)}
            onNudgeLoopEnd={(direction, coarse) => nudgeLoopPoint('end', direction, coarse)}
            onZoom={zoom.zoomBy}
            onPan={zoom.pan}
            markers={
              <>
                {grid && (
                  <BeatTicks
                    view={view}
                    bars={grid.bars}
                    beats={showBeatMarks ? grid.beats : undefined}
                    barNumbers={lastBar - firstBar <= MAX_BAR_NUMBERS}
                  />
                )}
                <PresetMarks view={view} presets={saved.presets} activeId={activeId} />
              </>
            }
          />
          {/* the space stays when not zoomed, so the controls below never jump */}
          <div className={controlStyles.overviewSlot}>
            {zoom.zoomed && (
              <TimelineOverview
                duration={duration}
                view={view}
                currentTime={playback.currentTime}
                loop={loop}
                presets={saved.presets}
                onViewChange={zoom.setView}
              />
            )}
          </div>
          <div className={controlStyles.row}>
            <button
              type="button"
              className="icon-button icon-button-large"
              onClick={playback.togglePlay}
              aria-label={playback.isPlaying ? 'Pause' : 'Play'}
              title={playback.isPlaying ? 'Pause (Space)' : 'Play (Space)'}
            >
              {playback.isPlaying ? <PauseIcon /> : <PlayIcon />}
            </button>
            <VolumeControl
              volume={playback.volume}
              isMuted={playback.isMuted}
              onVolumeChange={playback.setVolume}
              onToggleMute={playback.toggleMute}
            />
            <span className={controlStyles.time}>
              {formatTime(playback.currentTime)} / {formatTime(duration)}
            </span>
            <span className={controlStyles.spacer} />
            <SpeedControl
              rate={playback.playbackRate}
              onChange={changeRate}
              onStep={stepRate}
              bpm={grid?.bpm}
            />
            <button
              type="button"
              className="icon-button"
              onClick={toggleFullscreen}
              aria-label={isFullscreen ? 'Exit full screen' : 'Full screen'}
              title={isFullscreen ? 'Exit full screen (F)' : 'Full screen (F)'}
            >
              {isFullscreen ? <ExitFullscreenIcon /> : <FullscreenIcon />}
            </button>
          </div>
          <div className={controlStyles.row}>
            <LoopControls
              loop={loop}
              onSetStart={setLoopStartHere}
              onSetEnd={setLoopEndHere}
              onNudgeStart={(direction) => nudgeLoopPoint('start', direction)}
              onNudgeEnd={(direction) => nudgeLoopPoint('end', direction)}
              onToggle={toggleLoop}
              onClear={clearLoop}
              stepLabel={stepLabel}
              lengthLabel={lengthLabel}
            />
            <ZoomControls zoom={zoom} region={region} />
          </div>
          <div className={controlStyles.row}>
            <MetronomeControls
              available={grid !== null}
              enabled={metronome.enabled}
              starting={metronome.starting}
              volume={metronome.volume}
              error={metronome.error}
              onToggle={metronome.toggle}
              onVolumeChange={metronome.setVolume}
            />
          </div>
          {beatTracking && (
            <div className={controlStyles.row}>
              <BeatSnapControls
                tracking={beatTracking}
                snapMode={snapMode}
                onSnapModeChange={changeSnapMode}
                onMoveBarStarts={moveBarStarts}
                onResetBarStarts={resetBarStarts}
              />
            </div>
          )}
          {videoId && (
            <div className={controlStyles.row}>
              <StemsControls
                stems={stems}
                enabled={stemsEnabled}
                onToggle={() => setMixer((current) => withStemsEnabled(current, !stemsEnabled))}
              />
            </div>
          )}
          {videoId && stems.separated && (
            <div className={controlStyles.row}>
              <TabControls tab={tab} />
            </div>
          )}
          {(stemTracks || tab.lane) && (
            <TrackLanes
              // stems hardly in the song are not shown (they still play, as part of the mix)
              tracks={visibleStemTracks}
              chords={analysis && stemTracks ? chords : undefined}
              tab={tab.lane}
              mixer={mixer}
              gains={stemGains}
              duration={duration}
              currentTime={playback.currentTime}
              view={view}
              loop={loop}
              bars={grid?.bars}
              beats={showBeatMarks ? grid?.beats : undefined}
              onSeek={playback.seek}
              onZoom={zoom.zoomBy}
              onPan={zoom.pan}
              onToggleMute={(name) => setMixer((current) => withMuteSwitched(current, name))}
              onToggleSolo={(name) => setMixer((current) => withSoloToggled(current, name))}
              onLevelChange={(name, level) =>
                setMixer((current) => withLevel(current, name, level))
              }
            />
          )}
        </div>
      </div>
      {practice && (
        <PresetsPanel
          presets={saved.presets}
          activeId={activeId}
          modified={presetModified}
          tags={(preset) => presetTags(preset, grid)}
          draft={{
            name: nextPresetName(saved.presets),
            tags: presetTags(presetFromState('draft', '', practiceState), grid),
          }}
          defaultActive={defaultActive}
          onSelectDefault={selectDefault}
          onSelect={selectPreset}
          onSave={savePreset}
          onUpdate={updatePreset}
          onRename={saved.rename}
          onDelete={deletePreset}
          saveError={practice.saveError}
        >
          {practice.followedPresets && practice.followedPresets.length > 0 && (
            <FollowedPresetsList
              followed={practice.followedPresets}
              tried={triedOn ? tried : null}
              tags={(preset) => presetTags(preset, grid)}
              onTry={tryPreset}
              onCopy={copyPreset}
            />
          )}
        </PresetsPanel>
      )}
      <ShortcutHelp />
    </div>
  )
}
