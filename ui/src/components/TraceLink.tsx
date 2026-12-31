// SPDX-License-Identifier: AGPL-3.0-or-later
import { useConfig } from '../api/hooks'

/** Jaeger link, rendered only when `JAEGER_URL` is configured and a trace id exists. */
export function TraceLink({ traceId }: { traceId: string | null | undefined }) {
  const url = useConfig().data?.JAEGER_URL
  if (!traceId || typeof url !== 'string' || url === '') return null
  return (
    <a
      className="text-blue-700 underline"
      href={`${url.replace(/\/$/, '')}/trace/${traceId}`}
      target="_blank"
      rel="noreferrer"
    >
      trace
    </a>
  )
}
