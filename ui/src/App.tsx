// SPDX-License-Identifier: AGPL-3.0-or-later
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider } from '@tanstack/react-router'
import { useState } from 'react'
import { makeRouter } from './router'

type AppProps = { router?: ReturnType<typeof makeRouter>; queryClient?: QueryClient }

export default function App({ router, queryClient: injected }: AppProps) {
  const [queryClient] = useState(() => injected ?? new QueryClient())
  const [defaultRouter] = useState(() => makeRouter())
  return (
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router ?? defaultRouter} />
    </QueryClientProvider>
  )
}
