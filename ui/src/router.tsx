// SPDX-License-Identifier: AGPL-3.0-or-later
import {
  Link,
  Outlet,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router'
import { CategoriesPage } from './pages/CategoriesPage'
import { RecordingPage } from './pages/RecordingPage'
import { ReviewPage } from './pages/ReviewPage'
import { StatusPage } from './pages/StatusPage'
import { TransfersPage } from './pages/TransfersPage'

const navLinks = [
  { to: '/', label: 'Status' },
  { to: '/transfers', label: 'Transfers' },
  { to: '/review', label: 'Review' },
  { to: '/categories', label: 'Categories' },
] as const

function RootLayout() {
  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <nav aria-label="Main" className="flex gap-4 border-b border-slate-200 bg-white px-6 py-3">
        <span className="font-bold">VoiceIntake</span>
        {navLinks.map((l) => (
          <Link
            key={l.to}
            to={l.to}
            className="text-slate-600 hover:text-slate-900 [&.active]:font-semibold [&.active]:text-slate-900"
          >
            {l.label}
          </Link>
        ))}
      </nav>
      <main className="p-6">
        <Outlet />
      </main>
    </div>
  )
}

const rootRoute = createRootRoute({ component: RootLayout })

const indexRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/',
  component: StatusPage,
})
const transfersRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/transfers',
  component: TransfersPage,
})
const reviewRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/review',
  component: ReviewPage,
})
const categoriesRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/categories',
  component: CategoriesPage,
})
const recordingRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/recordings/$id',
  component: RecordingRoute,
})

function RecordingRoute() {
  const { id } = recordingRoute.useParams()
  return <RecordingPage id={id} />
}

const routeTree = rootRoute.addChildren([
  indexRoute,
  transfersRoute,
  reviewRoute,
  categoriesRoute,
  recordingRoute,
])

export function makeRouter(history?: Parameters<typeof createRouter>[0]['history']) {
  return createRouter({ routeTree, history })
}

declare module '@tanstack/react-router' {
  interface Register {
    router: ReturnType<typeof makeRouter>
  }
}
