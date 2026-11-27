import { create } from 'zustand';
import * as authApi from '../api/auth';
import { configureAuthClient } from '../api/client';
import type { UserPublic } from '../api/auth';

export type AuthSessionStatus = 'bootstrapping' | 'authenticated' | 'unauthenticated';

interface AuthStoreState {
  status: AuthSessionStatus;
  accessToken: string | null;
  user: UserPublic | null;
  sessionExpiredNotice: boolean;

  bootstrap: () => Promise<void>;
  setAuthenticated: (accessToken: string, user: UserPublic) => void;
  clearSession: (expired?: boolean) => void;
  clearExpiredNotice: () => void;
  logout: () => Promise<void>;
}

let inFlightRefresh: Promise<string | null> | null = null;
let inFlightBootstrap: Promise<void> | null = null;

export const useAuthStore = create<AuthStoreState>((set, get) => ({
  status: 'bootstrapping',
  accessToken: null,
  user: null,
  sessionExpiredNotice: false,

  bootstrap: async () => {
    if (get().status === 'authenticated' && get().accessToken) {
      return;
    }
    if (inFlightBootstrap) {
      return inFlightBootstrap;
    }
    inFlightBootstrap = (async () => {
      try {
        const res = await authApi.refreshSession();
        set({
          status: 'authenticated',
          accessToken: res.access_token,
          user: res.user,
          sessionExpiredNotice: false,
        });
      } catch {
        set({
          status: 'unauthenticated',
          accessToken: null,
          user: null,
        });
      } finally {
        inFlightBootstrap = null;
      }
    })();
    return inFlightBootstrap;
  },

  setAuthenticated: (accessToken, user) =>
    set({
      status: 'authenticated',
      accessToken,
      user,
      sessionExpiredNotice: false,
    }),

  clearSession: (expired = false) =>
    set({
      status: 'unauthenticated',
      accessToken: null,
      user: null,
      sessionExpiredNotice: expired,
    }),

  clearExpiredNotice: () => set({ sessionExpiredNotice: false }),

  logout: async () => {
    try {
      await authApi.logout();
    } catch {
      // Ignore network errors during logout; clear local memory state unconditionally.
    } finally {
      set({
        status: 'unauthenticated',
        accessToken: null,
        user: null,
        sessionExpiredNotice: false,
      });
    }
  },
}));

configureAuthClient({
  getAccessToken: () => useAuthStore.getState().accessToken,
  refreshAccessToken: async () => {
    if (inFlightRefresh) {
      return inFlightRefresh;
    }
    inFlightRefresh = (async () => {
      try {
        const res = await authApi.refreshSession();
        useAuthStore.getState().setAuthenticated(res.access_token, res.user);
        return res.access_token;
      } catch {
        return null;
      } finally {
        inFlightRefresh = null;
      }
    })();
    return inFlightRefresh;
  },
  onSessionExpired: () => {
    useAuthStore.getState().clearSession(true);
  },
});
