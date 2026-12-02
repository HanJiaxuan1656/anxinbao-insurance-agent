import { Spin } from 'antd';
import { Suspense, lazy, useEffect, useState } from 'react';

import { clearSession, readSession, saveSession } from './auth';
import { HomePage } from './HomePage';
import type { AuthSession } from './types';

const AdvisorPage = lazy(() =>
  import('./AdvisorPage').then((module) => ({ default: module.AdvisorPage })),
);
const ApplicationPage = lazy(() =>
  import('./ApplicationPage').then((module) => ({ default: module.ApplicationPage })),
);
const OperatorPage = lazy(() =>
  import('./OperatorPage').then((module) => ({ default: module.OperatorPage })),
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

  function authenticated(nextSession: AuthSession) {
    saveSession(nextSession);
    setSession(nextSession);
  }

  function logout() {
    clearSession();
    setSession(null);
    if (path === '/advisor' || path === '/apply') navigate('/');
  }

  function sessionExpired() {
    clearSession();
    setSession(null);
    navigate('/');
  }

  const pageFallback = (
    <div className="chat-loading" style={{ minHeight: '100vh' }}>
      <Spin />
    </div>
  );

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
          onBack={() => navigate('/advisor')}
          onSessionExpired={sessionExpired}
        />
      </Suspense>
    );
  }

  if (path === '/operator') {
    return (
      <Suspense fallback={pageFallback}>
        <OperatorPage onBack={() => navigate('/')} />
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
