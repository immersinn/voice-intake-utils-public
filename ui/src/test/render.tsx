// SPDX-License-Identifier: AGPL-3.0-or-later
import { createMemoryHistory } from '@tanstack/react-router'
import { QueryClient } from '@tanstack/react-query'
import { render } from '@testing-library/react'
import App from '../App'
import { makeRouter } from '../router'

export function renderAt(path: string) {
  const router = makeRouter(createMemoryHistory({ initialEntries: [path] }))
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<App router={router} queryClient={queryClient} />)
}
