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

function navigate(path: string) {
  window.history.pushState({}, '', path);
  window.dispatchEvent(new PopStateEvent('popstate'));
}

function applyPath(target: { productId: string; planId: string; itemId: string }) {
  const params = new URLSearchParams({
    product_id: target.productId,
    plan_id: target.planId,
    item_id: target.itemId,
  });
  return `/apply?${params.toString()}`;
}

export default function App() {
  const [path, setPath] = useState(window.location.pathname);
  const [session, setSession] = useState<AuthSession | null>(() => readSession());

  useEffect(() => {
    const updatePath = () => setPath(window.location.pathname);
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
          if (window.location.pathname === '/advisor' || window.location.pathname === '/apply') {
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
    if (path === '/advisor' || path === '/apply') navigate('/');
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

  // 独立客服工作台：仅凭 URL 进入，商城页不放置任何入口，也不依赖登录态。
  if (path === '/agent/tickets') {
    return (
      <Suspense fallback={pageFallback}>
        <AgentTicketPage />
      </Suspense>
    );
  }

  if (path === '/advisor' && session) {
    return (
      <Suspense fallback={pageFallback}>
        <AdvisorPage
          session={session}
          onBack={() => navigate('/')}
          onSessionExpired={sessionExpired}
          onApplyProduct={(target) => navigate(applyPath(target))}
        />
      </Suspense>
    );
  }

  if (path === '/apply' && session) {
    return (
      <Suspense fallback={pageFallback}>
        <ApplicationPage
          session={session}
          onBack={() => navigate('/advisor?drawer=plans')}
          onSessionExpired={sessionExpired}
        />
      </Suspense>
    );
  }

  return (
    <HomePage
      session={session}
      initialAuthOpen={path === '/advisor' || path === '/apply'}
      onAuthenticated={authenticated}
      onLogout={logout}
      onConsult={() => navigate('/advisor')}
    />
  );
}
