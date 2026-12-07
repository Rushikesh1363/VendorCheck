export const API_BASE = (
  import.meta.env.VITE_API_URL || 'http://localhost:8000'
).replace(/\/+$/, '')

export function resolveApiUrl(path) {
  if (!path) return ''
  if (/^(?:https?:|blob:|data:)/i.test(path)) return path
  return `${API_BASE}${path.startsWith('/') ? '' : '/'}${path}`
}

async function fetchWithTimeout(url, options = {}, timeoutMs = 0) {
  const { signal: externalSignal, ...restOptions } = options
  if (!timeoutMs && !externalSignal) {
    return fetch(url, restOptions)
  }

  const controller = new AbortController()
  let timerId = null
  const onExternalAbort = () => controller.abort()

  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort()
    } else {
      externalSignal.addEventListener('abort', onExternalAbort, { once: true })
    }
  }

  if (timeoutMs > 0) {
    timerId = setTimeout(() => controller.abort(), timeoutMs)
  }

  try {
    return await fetch(url, { ...restOptions, signal: controller.signal })
  } finally {
    if (timerId) clearTimeout(timerId)
    if (externalSignal) {
      externalSignal.removeEventListener('abort', onExternalAbort)
    }
  }
}

export async function fetchHealth({ timeoutMs = 10000, signal } = {}) {
  const res = await fetchWithTimeout(`${API_BASE}/api/health`, { signal }, timeoutMs)
  if (!res.ok) throw new Error('Health check failed')
  return res.json()
}

export async function fetchPresets({ timeoutMs = 10000, signal } = {}) {
  const res = await fetchWithTimeout(`${API_BASE}/api/presets`, { signal }, timeoutMs)
  if (!res.ok) throw new Error('Failed to load scenario presets')
  return res.json()
}

export async function fetchSubmissions(
  status = '',
  q = '',
  { timeoutMs = 12000, signal } = {}
) {
  const params = new URLSearchParams()
  if (status && status !== 'ALL') params.set('status', status)
  if (q && q.trim()) params.set('q', q.trim())
  const qs = params.toString() ? `?${params.toString()}` : ''
  const res = await fetchWithTimeout(
    `${API_BASE}/api/submissions${qs}`,
    { signal },
    timeoutMs
  )
  if (!res.ok) throw new Error(`Failed to load audit submissions (${res.status})`)
  return res.json()
}

export async function sendRemediationEmail(submissionId) {
  const res = await fetch(
    `${API_BASE}/api/submissions/${encodeURIComponent(submissionId)}/send-email`,
    {
      method: 'POST',
    }
  )
  if (!res.ok) throw new Error('Failed to dispatch remediation email')
  return res.json()
}

export async function clearAllSubmissions() {
  const res = await fetch(`${API_BASE}/api/submissions`, { method: 'DELETE' })
  if (!res.ok) throw new Error('Failed to clear submissions')
  return res.json()
}

/**
 * Streams real-time 4-stage pipeline events from POST /api/onboard/stream.
 * Invokes onEvent({ event, ... }) as each SSE data frame arrives.
 */
export async function streamOnboarding(formData, onEvent) {
  const response = await fetch(`${API_BASE}/api/onboard/stream`, {
    method: 'POST',
    body: formData,
  })

  if (!response.ok) {
    const errText = await response.text()
    const err = new Error(errText || `Pipeline request failed (${response.status})`)
    err.status = response.status
    throw err
  }

  if (!response.body) {
    throw new Error('Streaming response body unavailable')
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''
  let finalResult = null

  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })

    const parts = buffer.split('\n\n')
    buffer = parts.pop() || ''

    for (const part of parts) {
      const lines = part.split('\n')
      for (const line of lines) {
        if (line.startsWith('data: ')) {
          const payload = JSON.parse(line.slice(6))
          onEvent(payload)
          if (payload.event === 'complete') {
            finalResult = payload.result
          }
        }
      }
    }
  }

  return finalResult
}
