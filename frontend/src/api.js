export async function api(path, { method = 'GET', body, signal, stream = false } = {}) {
  let response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      signal,
      headers: { 'Content-Type': 'application/json', 'X-Dept-Web': '1', ...(stream && { Accept: 'text/event-stream' }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    throw new Error('serviceUnavailable');
  }
  if (stream && response.ok && response.body && response.headers.get('Content-Type')?.split(';')[0] === 'text/event-stream') {
    return response.body;
  }
  const data = await response.json().catch(() => null);
  if (!stream && response.ok && data) return data;
  if (typeof data?.error === 'string') throw new Error(data.error);
  if (path === '/chat') {
    throw new Error(response.status === 403 && data?.error?.message?.startsWith('Phòng ')
      ? 'chatBlocked' : 'providerError');
  }
  throw new Error('serviceUnavailable');
}
