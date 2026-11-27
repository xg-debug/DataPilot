import { apiFetch } from './client';

export type UserStatus = 'PENDING_EMAIL' | 'ACTIVE' | 'DISABLED';

export interface UserPublic {
  id: string;
  email: string;
  status: UserStatus;
  email_verified_at: string | null;
  created_at: string;
}

export interface AuthTokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  user_status: UserStatus;
  user: UserPublic;
  message?: string | null;
}

export interface RegisterResponse {
  email: string;
  user_status: UserStatus;
  verification_required: boolean;
  message: string;
}

export interface VerifyEmailResponse {
  user: UserPublic;
  message: string;
}

export interface AcceptedMessageResponse {
  message: string;
}

export interface ResetPasswordResponse {
  revoked_sessions: number;
  message: string;
}

export interface LogoutResponse {
  message: string;
}

export function register(email: string, password: string): Promise<RegisterResponse> {
  return apiFetch<RegisterResponse>('/auth/register', {
    method: 'POST',
    body: JSON.stringify({ email, password }),
    skipAuthRefresh: true,
  });
}

export function verifyEmail(verificationToken: string): Promise<VerifyEmailResponse> {
  return apiFetch<VerifyEmailResponse>('/auth/verify-email', {
    method: 'POST',
    body: JSON.stringify({ verification_token: verificationToken }),
    skipAuthRefresh: true,
  });
}

export function resendVerification(email: string): Promise<AcceptedMessageResponse> {
  return apiFetch<AcceptedMessageResponse>('/auth/resend-verification', {
    method: 'POST',
    body: JSON.stringify({ email }),
    skipAuthRefresh: true,
  });
}

export function login(email: string, password: string): Promise<AuthTokenResponse> {
  return apiFetch<AuthTokenResponse>('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ email, password }),
    skipAuthRefresh: true,
  });
}

export function refreshSession(): Promise<AuthTokenResponse> {
  return apiFetch<AuthTokenResponse>('/auth/refresh', {
    method: 'POST',
    skipAuthRefresh: true,
  });
}

export function logout(): Promise<LogoutResponse> {
  return apiFetch<LogoutResponse>('/auth/logout', {
    method: 'POST',
    skipAuthRefresh: true,
  });
}

export function forgotPassword(email: string): Promise<AcceptedMessageResponse> {
  return apiFetch<AcceptedMessageResponse>('/auth/forgot-password', {
    method: 'POST',
    body: JSON.stringify({ email }),
    skipAuthRefresh: true,
  });
}

export function resetPassword(
  resetToken: string,
  newPassword: string
): Promise<ResetPasswordResponse> {
  return apiFetch<ResetPasswordResponse>('/auth/reset-password', {
    method: 'POST',
    body: JSON.stringify({ reset_token: resetToken, new_password: newPassword }),
    skipAuthRefresh: true,
  });
}

export function getMe(): Promise<UserPublic> {
  return apiFetch<UserPublic>('/auth/me');
}
