import { afterEach, describe, expect, it, vi } from 'vitest'
import { restartDetection } from './useBeatTracking'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('restartDetection', () => {
  it('starts a failed detection again without force, which guests may not send', async () => {
    const started = { videoId: 'jNQXAC9IVRw', status: 'queued' }
    const fetchMock = vi.fn().mockResolvedValue(Response.json(started, { status: 202 }))
    vi.stubGlobal('fetch', fetchMock)

    expect(await restartDetection('jNQXAC9IVRw')).toEqual(started)
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/library/jNQXAC9IVRw/beats')
    expect(init.method).toBe('POST')
  })
})
