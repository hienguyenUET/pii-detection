export async function api(path, { method = 'GET', body, signal } = {}) {
  let response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      signal,
      headers: { 'Content-Type': 'application/json', 'X-Dept-Web': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    throw new Error('serviceUnavailable');
  }
  const data = await response.json().catch(() => null);
  if (response.ok && data) return data;
  if (typeof data?.error === 'string') throw new Error(data.error);
  if (path === '/chat') {
    throw new Error(response.status === 403 && data?.error?.message?.startsWith('Phòng ')
      ? 'chatBlocked' : 'providerError');
  }
  throw new Error('serviceUnavailable');
}
