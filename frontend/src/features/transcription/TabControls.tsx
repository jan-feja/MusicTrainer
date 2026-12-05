import { ProgressBar } from '../../components/ProgressBar'
import type { Tab } from './useTab'
import styles from './TabControls.module.css'

/**
 * The tab's switch and choices: which stem, by which method (to compare them),
 * the transcription's progress, and export as Guitar Pro or MIDI.
 */
export function TabControls({ tab }: { tab: Tab }) {
  const { status } = tab.job
  const transcription = status.kind === 'ready' ? status.transcription : null
  const unavailable = tab.methods.filter((method) => !method.available)
  return (
    <div className={styles.group}>
      <span className={styles.label}>Tab</span>
      <button
        type="button"
        className="button button-small"
        onClick={tab.toggle}
        aria-pressed={tab.enabled}
        title="Transcribe a stem into notes and show them as a tab under the timeline"
      >
        {tab.enabled ? 'On' : 'Off'}
      </button>
      {tab.enabled && tab.stems.length > 0 && (
        <>
          <select
            className={styles.select}
            value={tab.source?.name ?? ''}
            onChange={(event) => tab.selectSource(event.target.value)}
            aria-label="Stem to transcribe"
          >
            {tab.stems.map((stem) => (
              <option key={stem.name} value={stem.name}>
                {stem.label}
                {stem.quiet ? ' (hardly in the song)' : ''}
              </option>
            ))}
          </select>
          <select
            className={styles.select}
            value={tab.method?.id ?? ''}
            onChange={(event) => tab.selectMethod(event.target.value)}
            aria-label="Transcription method"
            title={tab.method ? `${tab.method.description} Weights: ${tab.method.licence}.` : ''}
          >
            {tab.methods.map((method) => (
              <option
                key={method.id}
                value={method.id}
                disabled={!method.available}
                title={method.available ? method.description : (method.unavailableReason ?? '')}
              >
                {method.name}
                {method.available ? '' : ' (not set up)'}
              </option>
            ))}
          </select>
          {unavailable.length > 0 && (
            <span
              className={styles.note}
              title={unavailable.map((m) => `${m.name}: ${m.unavailableReason ?? ''}`).join(' | ')}
            >
              ⓘ {unavailable[0].name.split(' ')[0]} not set up (hover for how)
            </span>
          )}
          {status.kind === 'running' && status.progress !== null && (
            <span className={styles.bar}>
              <ProgressBar value={status.progress} label="Transcribing" />
            </span>
          )}
          {transcription && (
            <span className={styles.note} title="Tuning was corrected to A440 before transcribing">
              {transcription.notes.length} notes
              {Math.abs(transcription.tuningCents) >= 5 &&
                ` · recording ${Math.abs(Math.round(transcription.tuningCents))} cents ${transcription.tuningCents > 0 ? 'sharp' : 'flat'}`}
            </span>
          )}
          {transcription && (
            <button
              type="button"
              className="button button-small"
              onClick={tab.job.redo}
              title="Transcribe this stem again with this method (needs an account)"
            >
              Again
            </button>
          )}
          <button
            type="button"
            className="button button-small"
            onClick={() => tab.exportFile('gp5')}
            disabled={!tab.canExport || tab.exporting !== null}
            title="Download as a Guitar Pro 5 file (opens in Guitar Pro, TuxGuitar, MuseScore); bars from your beat grid"
          >
            {tab.exporting === 'gp5' ? 'Exporting…' : 'Guitar Pro'}
          </button>
          <button
            type="button"
            className="button button-small"
            onClick={() => tab.exportFile('midi')}
            disabled={!tab.canExport || tab.exporting !== null}
            title="Download as MIDI, timed like the recording (lines up in a DAW)"
          >
            {tab.exporting === 'midi' ? 'Exporting…' : 'MIDI'}
          </button>
        </>
      )}
      {tab.enabled && tab.stems.length === 0 && (
        <span className={styles.note}>No stems to transcribe</span>
      )}
      {(tab.overviewError ?? tab.exportError) && (
        <span className={styles.error} role="alert">
          {tab.overviewError ?? tab.exportError}
        </span>
      )}
    </div>
  )
}
