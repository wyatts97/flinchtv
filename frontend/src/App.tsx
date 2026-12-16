import { Suspense, useEffect } from 'react'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { useEventStream } from '@/lib/useEvents'
import { Layout } from '@/components/Layout'
import { UiStateProvider } from '@/lib/uiState'
import { Spinner } from '@/components/ui'
import {
  Channels,
  Dashboard,
  Jobs,
  Login,
  preloadCurrentPage,
  preloadOtherPages,
  Settings,
  Setup,
  Vods,
  Watch,
} from '@/lib/pages'

preloadCurrentPage()

export default function App() {
  const location = useLocation()
  const session = useQuery({
    queryKey: ['session'],
    queryFn: api.session,
    retry: 0,
    staleTime: 0,
  })

  const authenticated = session.data?.authenticated ?? false
  const { connected } = useEventStream(authenticated)

  useEffect(() => (authenticated ? preloadOtherPages() : undefined), [authenticated])

  if (session.isLoading) return <FullPageSpinner />

  const setupComplete = session.data?.setup_complete ?? false

  if (!setupComplete && location.pathname !== '/setup') {
    return <Navigate to="/setup" replace />
  }
  if (setupComplete && !authenticated && location.pathname !== '/login') {
    return <Navigate to="/login" replace />
  }

  if (location.pathname === '/setup') {
    return (
      <Suspense fallback={<FullPageSpinner />}>
        <Setup />
      </Suspense>
    )
  }
  if (location.pathname === '/login') {
    return (
      <Suspense fallback={<FullPageSpinner />}>
        <Login />
      </Suspense>
    )
  }

  return (
    <UiStateProvider>
      <Layout connected={connected} username={session.data?.username ?? null}>
        <Suspense
          fallback={
            <div className="grid place-items-center py-24">
              <Spinner className="size-6" />
            </div>
          }
        >
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/watch" element={<Watch />} />
            <Route path="/watch/:login" element={<Watch />} />
            <Route path="/channels" element={<Channels />} />
            <Route path="/vods" element={<Vods />} />
            <Route path="/jobs" element={<Jobs />} />
            <Route path="/settings" element={<Settings />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </Suspense>
      </Layout>
    </UiStateProvider>
  )
}

function FullPageSpinner() {
  return (
    <div className="grid min-h-screen place-items-center">
      <Spinner className="size-6" />
    </div>
  )
}
