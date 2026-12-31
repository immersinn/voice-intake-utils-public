// SPDX-License-Identifier: AGPL-3.0-or-later
import { useHealth } from '../api/hooks'

/**
 * Worker status from `/api/health` (spec "Worker status"): a line when the worker is not running (`stale` or `never_seen`)
 * and a line when its engine cannot transcribe. The not-running line comes first. Nothing shows while the worker is ok
 * and ready, when health is unknown (loading, or an error such as the 503 of a database outage, which the page reports
 * its own way), or for an engine state the worker has not reported yet (`stt_state` null).
 */
export function WorkerBanner() {
  const health = useHealth()
  const worker = health.isError ? null : (health.data?.worker ?? null)
  if (!worker) return null
  const lines: string[] = []
  if (worker.state !== 'ok') lines.push('worker not running: new recordings wait in the queue')
  if (worker.stt_state !== null && worker.stt_state !== 'ready') {
    lines.push(`worker cannot transcribe: ${worker.stt_state}`)
  }
  if (lines.length === 0) return null
  return (
    <div
      role="status"
      data-testid="worker-banner"
      className="my-2 rounded border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900"
    >
      {lines.map((line) => (
        <p key={line}>{line}</p>
      ))}
    </div>
  )
}
