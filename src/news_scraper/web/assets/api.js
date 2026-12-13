// All calls use the current origin and the browser's HttpOnly session cookie.
export class ApiError extends Error {
  constructor(status, message, retryAfter = null) {
    super(message);
    this.status = status;
    this.retryAfter = retryAfter;
  }
}

export async function request(path, {method = 'GET', body, signal, redirect = true} = {}) {
  if (!path.startsWith('/') || path.startsWith('//')) throw new Error('Expected a same-origin API path');
  const options = {method, credentials: 'same-origin', signal, headers: {Accept: 'application/json'}};
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  if (response.status === 401 && redirect) {
    window.location.replace('/login');
    throw new ApiError(401, 'Session expired');
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    const detail = typeof payload?.detail === 'string' ? payload.detail : 'Request failed';
    throw new ApiError(response.status, detail, response.headers.get('Retry-After'));
  }
  return response.json();
}

export function query(path, params) {
  const values = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== '' && value !== null && value !== undefined) values.set(key, String(value));
  }
  const suffix = values.toString();
  return suffix ? path + '?' + suffix : path;
}
