export interface ApiErrorPayload {
  error?: {
    code?: string;
    message?: string;
    details?: Record<string, unknown> | null;
    request_id?: string | null;
  };
}

export class ApiError extends Error {
  status: number;
  code: string;
  details?: Record<string, unknown> | null;
  requestId?: string | null;

  constructor(params: {
    status: number;
    code: string;
    message: string;
    details?: Record<string, unknown> | null;
    requestId?: string | null;
  }) {
    super(params.message);
    this.name = 'ApiError';
    this.status = params.status;
    this.code = params.code;
    this.details = params.details;
    this.requestId = params.requestId;
  }
}

interface AuthClientBridge {
  getAccessToken: () => string | null;
  refreshAccessToken: () => Promise<string | null>;
  onSessionExpired: () => void;
}

let bridge: AuthClientBridge = {
  getAccessToken: () => null,
  refreshAccessToken: async () => null,
  onSessionExpired: () => undefined,
};

export function configureAuthClient(nextBridge: AuthClientBridge): void {
  bridge = nextBridge;
}

const AUTH_NO_REFRESH_PATHS = new Set([
  '/auth/login',
  '/auth/refresh',
  '/auth/logout',
  '/auth/register',
  '/auth/verify-email',
  '/auth/resend-verification',
  '/auth/forgot-password',
  '/auth/reset-password',
]);

function normalizeApiPath(path: string): string {
  if (path.startsWith('http://') || path.startsWith('https://') || path.startsWith('/api/')) {
    return path;
  }
  return `/api/v1${path.startsWith('/') ? path : `/${path}`}`;
}

async function parseErrorResponse(response: Response): Promise<ApiError> {
  let payload: ApiErrorPayload | null = null;
  try {
    payload = (await response.json()) as ApiErrorPayload;
  } catch {
    payload = null;
  }
  const errBody = payload?.error;
  return new ApiError({
    status: response.status,
    code: errBody?.code || `HTTP_${response.status}`,
    message: errBody?.message || response.statusText || '请求失败，请稍后重试。',
    details: errBody?.details ?? null,
    requestId: errBody?.request_id ?? null,
  });
}

export interface ApiFetchOptions extends RequestInit {
  skipAuthRefresh?: boolean;
}

export async function apiFetch<T>(path: string, options: ApiFetchOptions = {}): Promise<T> {
  const { skipAuthRefresh = false, headers: rawHeaders, body, ...rest } = options;
  const resolvedPath = normalizeApiPath(path);

  const execute = async (tokenOverride?: string | null): Promise<Response> => {
    const headers = new Headers(rawHeaders);
    if (body && !(body instanceof FormData) && !headers.has('Content-Type')) {
      headers.set('Content-Type', 'application/json');
    }
    const token = tokenOverride !== undefined ? tokenOverride : bridge.getAccessToken();
    if (token && !headers.has('Authorization')) {
      headers.set('Authorization', `Bearer ${token}`);
    }
    return fetch(resolvedPath, {
      ...rest,
      body,
      headers,
      credentials: 'include',
    });
  };

  let response = await execute();

  const shouldAttemptRefresh =
    response.status === 401 &&
    !skipAuthRefresh &&
    !AUTH_NO_REFRESH_PATHS.has(path) &&
    !AUTH_NO_REFRESH_PATHS.has(resolvedPath.replace('/api/v1', ''));

  if (shouldAttemptRefresh) {
    const newToken = await bridge.refreshAccessToken();
    if (newToken) {
      response = await execute(newToken);
    } else {
      bridge.onSessionExpired();
      throw await parseErrorResponse(response);
    }
  }

  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}
