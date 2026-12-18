import type { AuthSession, UserSummary } from './types';

export const AUTH_STORAGE_KEY = 'insurance-mall-auth-v3';
const LEGACY_STORAGE_KEYS = ['insurance-mall-auth-v2'];

export interface BackendUserPayload {
  id: number;
  username: string;
  email: string;
  display_name?: string | null;
  displayName?: string | null;
  role?: string;
}

export interface BackendAuthPayload {
  access_token: string;
  user: BackendUserPayload;
}

export function normalizeUserSummary(raw: BackendUserPayload): UserSummary {
  return {
    id: raw.id,
    username: raw.username,
    email: raw.email,
    displayName: raw.displayName ?? raw.display_name ?? null,
    role: typeof raw.role === 'string' ? raw.role : 'user',
  };
}

export function normalizeAuthSession(raw: BackendAuthPayload): AuthSession {
  return {
    accessToken: raw.access_token,
    user: normalizeUserSummary(raw.user),
  };
}

export function parseStoredSession(value: string | null): AuthSession | null {
  if (!value) return null;
  try {
    const parsed = JSON.parse(value) as Partial<AuthSession> | null;
    if (
      !parsed ||
      typeof parsed.accessToken !== 'string' ||
      !parsed.accessToken.trim() ||
      !parsed.user ||
      typeof parsed.user.id !== 'number' ||
      typeof parsed.user.username !== 'string' ||
      typeof parsed.user.email !== 'string'
    ) {
      return null;
    }
    return {
      accessToken: parsed.accessToken,
      user: {
        id: parsed.user.id,
        username: parsed.user.username,
        email: parsed.user.email,
        displayName:
          typeof parsed.user.displayName === 'string' ? parsed.user.displayName : null,
        role: typeof parsed.user.role === 'string' ? parsed.user.role : 'user',
      },
    };
  } catch {
    return null;
  }
}

export function readSession(): AuthSession | null {
  for (const legacyKey of LEGACY_STORAGE_KEYS) {
    window.localStorage.removeItem(legacyKey);
  }
  const raw = window.localStorage.getItem(AUTH_STORAGE_KEY);
  const session = parseStoredSession(raw);
  if (raw && !session) {
    window.localStorage.removeItem(AUTH_STORAGE_KEY);
  }
  return session;
}

export function saveSession(session: AuthSession): void {
  window.localStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify(session));
}

export function clearSession(): void {
  window.localStorage.removeItem(AUTH_STORAGE_KEY);
  for (const legacyKey of LEGACY_STORAGE_KEYS) {
    window.localStorage.removeItem(legacyKey);
  }
}
