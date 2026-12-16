import { Spin } from 'antd';
import { Suspense, lazy, useCallback, useEffect, useState } from 'react';

import { ApiError, getCurrentUser } from './api';
import { clearSession, readSession, saveSession } from './auth';
import { HomePage } from './HomePage';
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

function navigate(path: string) {
  window.history.pushState({}, '', path);
  window.dispatchEvent(new PopStateEvent('popstate'));
}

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

export default function App() {
  const [advisorPrefill, setAdvisorPrefill] = useState('');
  const clearPrefill = useCallback(() => setAdvisorPrefill(''), []);
  const [path, setPath] = useState(window.location.pathname);
  const [session, setSession] = useState<AuthSession | null>(() => readSession());

  useEffect(() => {
    const updatePath = () => {
      if (window.location.pathname !== '/advisor') setAdvisorPrefill('');
      setPath(window.location.pathname);
    };
    window.addEventListener('popstate', updatePath);
    return () => window.removeEventListener('popstate', updatePath);
  }, []);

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
          if (isProtectedRoute(window.location.pathname)) {
            navigate('/');
          }
        }
      });
    return () => controller.abort();
  }, [accessToken]);

  function authenticated(nextSession: AuthSession) {
    saveSession(nextSession);
    setSession(nextSession);
  }

  function logout() {
    clearSession();
    setSession(null);
    if (isProtectedRoute(path)) navigate('/');
  }

  const sessionExpired = useCallback(() => {
    clearSession();
    setSession(null);
    navigate('/');
  }, []);

  const pageFallback = (
    <div className="chat-loading" style={{ minHeight: '100vh' }}>
      <Spin />
    </div>
  );

  // 独立工作台：使用 X-Agent-Key 访问，首页提供直达入口，不依赖用户登录态。
  if (path === '/agent/tickets' || path === '/agent/claims') {
    return (
      <Suspense fallback={pageFallback}>
        <AgentTicketPage
          initialTab={path === '/agent/claims' ? 'claims' : 'tickets'}
          onBackHome={() => navigate('/')}
        />
      </Suspense>
    );
  }

  if (path === '/advisor' && session) {
    return (
      <Suspense fallback={pageFallback}>
        <AdvisorPage
          initialInput={advisorPrefill}
          onPrefillConsumed={clearPrefill}
          session={session}
          onBack={() => navigate('/')}
          onGoProfile={() => navigate('/profile')}
          onSessionExpired={sessionExpired}
          onApplyProduct={(target) => navigate(applyPath({ ...target, from: 'advisor' }))}
        />
      </Suspense>
    );
  }

  if (path === '/profile' && session) {
    return (
      <Suspense fallback={pageFallback}>
        <ProfilePage
          session={session}
          onBackHome={() => navigate('/')}
          onGoAdvisor={() => navigate('/advisor')}
          onSessionExpired={sessionExpired}
          onApplyProduct={(target) => navigate(applyPath({ ...target, from: 'profile' }))}
        />
      </Suspense>
    );
  }

  if (path === '/apply' && session) {
    const fromSource = new URLSearchParams(window.location.search).get('from');
    const backTarget =
      fromSource === 'home'
        ? '/'
        : fromSource === 'profile'
          ? '/profile?tab=plans'
          : '/advisor?drawer=plans';
    return (
      <Suspense fallback={pageFallback}>
        <ApplicationPage
          session={session}
          onBack={() => navigate(backTarget)}
          onManualReview={(prefill) => {
            setAdvisorPrefill(prefill);
            navigate('/advisor');
          }}
          onNavigate={navigate}
          onSessionExpired={sessionExpired}
        />
      </Suspense>
    );
  }

  const initialAuthTarget =
    path === '/profile'
      ? '/profile'
      : path === '/advisor'
        ? '/advisor'
        : path === '/apply'
          ? `${window.location.pathname}${window.location.search}`
          : null;

  return (
    <HomePage
      session={session}
      initialAuthTarget={initialAuthTarget}
      onAuthenticated={authenticated}
      onLogout={logout}
      onConsult={() => navigate('/advisor')}
      onProfile={() => navigate('/profile')}
      onNavigate={navigate}
    />
  );
}
