// SPDX-License-Identifier: AGPL-3.0-or-later
import { ApiError } from '../api/client'

export function ErrorBanner({ error }: { error: unknown }) {
  if (!error) return null
  const text = error instanceof ApiError ? error.message : error instanceof Error ? error.message : String(error)
  return (
    <div role="alert" className="my-2 rounded border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-800">
      {text}
    </div>
  )
}

export function Notice({ children }: { children: React.ReactNode }) {
  return (
    <div role="status" className="my-2 rounded border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900">
      {children}
    </div>
  )
}

