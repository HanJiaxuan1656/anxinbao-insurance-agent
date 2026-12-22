import { Spin } from 'antd';
import { Suspense, lazy, useCallback, useEffect, useState, type ComponentProps, type ReactElement } from 'react';
import { Navigate, Route, Routes, useLocation, useNavigate, useSearchParams } from 'react-router-dom';

import { ApiError, getCurrentUser, logout as logoutApi } from './api';
import { clearSession, readSession, saveSession } from './auth';
import type { AdvisorDrawerType } from './hooks/useAdvisorDrawers';
import { HomePage } from './HomePage';
import { NotFoundPage } from './NotFoundPage';
import { parseProfileTab, type ProfileTab } from './profileState';
import type { AuthSession } from './types';

const AdvisorPage = lazy(() =>
  import('./AdvisorPage').then((module) => ({ default: module.AdvisorPage })),
);
const ApplicationPage = lazy(() =>
  import('./ApplicationPage').then((module) => ({ default: module.ApplicationPage })),
);
const AgentTicketPage = lazy(() =>
  import('./AgentTicketPage').then((module) => ({ default: module.AgentTicketPage })),
);
const ProfilePage = lazy(() =>
  import('./ProfilePage').then((module) => ({ default: module.ProfilePage })),
);

function applyPath(target: {
  productId: string;
  planId: string;
  itemId: string;
  from?: 'advisor' | 'profile';
}) {
  const params = new URLSearchParams({
    product_id: target.productId,
    plan_id: target.planId,
    item_id: target.itemId,
  });
  if (target.from) {
    params.set('from', target.from);
  }
  return `/apply?${params.toString()}`;
}

function isProtectedRoute(pathname: string): boolean {
  return pathname === '/advisor' || pathname === '/apply' || pathname === '/profile';
}

interface ProtectedRouteProps {
  session: AuthSession | null;
  children: ReactElement;
}

function ProtectedRoute({ session, children }: ProtectedRouteProps) {
  const location = useLocation();
  if (!session) {
    const authTarget = `${location.pathname}${location.search}`;
    return <Navigate to="/" state={{ authTarget }} replace />;
  }
  return children;
}

function AdvisorRoute(props: Omit<ComponentProps<typeof AdvisorPage>, 'initialDrawer' | 'onConsumeDrawerQuery'>) {
  const [searchParams, setSearchParams] = useSearchParams();
  const rawDrawer = searchParams.get('drawer');
  const initialDrawer: AdvisorDrawerType | null =
    rawDrawer === 'plans' || rawDrawer === 'tickets' ? rawDrawer : null;
  const consumeDrawerQuery = useCallback(() => {
    setSearchParams(
      (current) => {
        if (!current.has('drawer')) return current;
        const next = new URLSearchParams(current);
        next.delete('drawer');
        return next;
      },
      { replace: true },
    );
  }, [setSearchParams]);
  return (
    <AdvisorPage
      {...props}
      initialDrawer={initialDrawer}
      onConsumeDrawerQuery={consumeDrawerQuery}
    />
  );
}

function ProfileRoute(props: Omit<ComponentProps<typeof ProfilePage>, 'initialTab' | 'onTabUrlChange'>) {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialTab = parseProfileTab(searchParams.toString());
  const handleTabUrlChange = useCallback(
    (nextTab: ProfileTab) => {
      setSearchParams(
        (current) => {
          if (current.get('tab') === nextTab) return current;
          const next = new URLSearchParams(current);
          next.set('tab', nextTab);
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );
  return (
    <ProfilePage
      {...props}
      initialTab={initialTab}
      onTabUrlChange={handleTabUrlChange}
    />
  );
}

export default function App() {
  const navigate = useNavigate();
  const location = useLocation();
  const [advisorPrefill, setAdvisorPrefill] = useState('');
  const clearPrefill = useCallback(() => setAdvisorPrefill(''), []);
  const [session, setSession] = useState<AuthSession | null>(() => readSession());

  useEffect(() => {
    if (location.pathname !== '/advisor') {
      setAdvisorPrefill('');
    }
  }, [location.pathname]);

  const accessToken = session?.accessToken;
  useEffect(() => {
    if (!accessToken) return;
    const controller = new AbortController();
    getCurrentUser(accessToken, controller.signal)
      .then((user) => {
        if (controller.signal.aborted) return;
        const nextSession: AuthSession = { accessToken, user };
        saveSession(nextSession);
        setSession(nextSession);
      })
      .catch((reason) => {
        if (controller.signal.aborted) return;
        if (reason instanceof ApiError && reason.status === 401) {
          clearSession();
          setSession(null);
          if (isProtectedRoute(location.pathname)) {
            navigate('/', { replace: true });
          }
        }
      });
    return () => controller.abort();
  }, [accessToken, location.pathname, navigate]);

  const authenticated = useCallback((nextSession: AuthSession) => {
    saveSession(nextSession);
    setSession(nextSession);
  }, []);

  const logout = useCallback(() => {
    const activeToken = session?.accessToken;
    clearSession();
    setSession(null);
    if (activeToken) {
      void logoutApi(activeToken).catch(() => undefined);
    }
    if (isProtectedRoute(location.pathname)) {
      navigate('/', { replace: true });
    }
  }, [location.pathname, navigate, session?.accessToken]);

  const sessionExpired = useCallback(() => {
    clearSession();
    setSession(null);
    navigate('/', { replace: true });
  }, [navigate]);

  const pageFallback = (
    <div className="chat-loading" style={{ minHeight: '100vh' }}>
      <Spin />
    </div>
  );

  const routeState = location.state as { authTarget?: string } | null;
  const authTarget =
    typeof routeState?.authTarget === 'string' && routeState.authTarget.startsWith('/')
      ? routeState.authTarget
      : null;

  const fromSource = new URLSearchParams(location.search).get('from');
  const applyBackTarget =
    fromSource === 'home'
      ? '/'
      : fromSource === 'profile'
        ? '/profile?tab=plans'
        : '/advisor?drawer=plans';

  return (
    <Suspense fallback={pageFallback}>
      <Routes>
        <Route
          path="/"
          element={
            <HomePage
              key={authTarget ?? 'home'}
              session={session}
              initialAuthTarget={authTarget}
              onAuthenticated={authenticated}
              onLogout={logout}
              onConsult={() => navigate('/advisor')}
              onProfile={() => navigate('/profile')}
              onNavigate={(nextPath) => navigate(nextPath)}
            />
          }
        />
        <Route
          path="/advisor"
          element={
            <ProtectedRoute session={session}>
              <AdvisorRoute
                initialInput={advisorPrefill}
                onPrefillConsumed={clearPrefill}
                session={session!}
                onBack={() => navigate('/')}
                onGoProfile={() => navigate('/profile')}
                onSessionExpired={sessionExpired}
                onApplyProduct={(target) => navigate(applyPath({ ...target, from: 'advisor' }))}
              />
            </ProtectedRoute>
          }
        />
        <Route
          path="/profile"
          element={
            <ProtectedRoute session={session}>
              <ProfileRoute
                session={session!}
                onBackHome={() => navigate('/')}
                onGoAdvisor={() => navigate('/advisor')}
                onSessionExpired={sessionExpired}
                onApplyProduct={(target) => navigate(applyPath({ ...target, from: 'profile' }))}
              />
            </ProtectedRoute>
          }
        />
        <Route
          path="/apply"
          element={
            <ProtectedRoute session={session}>
              <ApplicationPage
                session={session!}
                onBack={() => navigate(applyBackTarget)}
                onManualReview={(prefill) => {
                  setAdvisorPrefill(prefill);
                  navigate('/advisor');
                }}
                onNavigate={(nextPath) => navigate(nextPath)}
                onSessionExpired={sessionExpired}
              />
            </ProtectedRoute>
          }
        />
        <Route
          path="/agent/tickets"
          element={
            <AgentTicketPage
              initialTab="tickets"
              session={session}
              onSessionExpired={sessionExpired}
              onBackHome={() => navigate('/')}
              onTabNavigate={(nextTab) =>
                navigate(nextTab === 'claims' ? '/agent/claims' : '/agent/tickets', { replace: true })
              }
            />
          }
        />
        <Route
          path="/agent/claims"
          element={
            <AgentTicketPage
              initialTab="claims"
              session={session}
              onSessionExpired={sessionExpired}
              onBackHome={() => navigate('/')}
              onTabNavigate={(nextTab) =>
                navigate(nextTab === 'claims' ? '/agent/claims' : '/agent/tickets', { replace: true })
              }
            />
          }
        />
        <Route
          path="*"
          element={<NotFoundPage onBackHome={() => navigate('/')} />}
        />
      </Routes>
    </Suspense>
  );
}
