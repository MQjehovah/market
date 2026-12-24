import { authState, clearAuth } from '../stores/auth'

const AUTH_NO_REDIRECT = new Set(['/auth/login', '/auth/change-password'])
let sessionRedirecting = false

async function redirectToLogin() {
  if (sessionRedirecting) return
  sessionRedirecting = true
  clearAuth()
  try {
    const { default: router } = await import('../router')
    const current = router.currentRoute.value
    if (current.path === '/login') return
    const redirect = current.fullPath && current.fullPath !== '/login' ? current.fullPath : undefined
    await router.replace({ path: '/login', query: redirect ? { redirect } : {} })
  } finally {
    sessionRedirecting = false
  }
}

const BASE = (import.meta.env.BASE_URL || '/').replace(/\/$/, '') + '/api'

export class ApiError extends Error {
  constructor(status, message, detail) {
    super(message)
    this.status = status
    this.detail = detail
  }
}

function errorMessage(detail) {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((d) => {
        const loc = Array.isArray(d.loc) ? d.loc.filter((x) => x !== 'body').join('.') : ''
        return loc ? `${loc}: ${d.msg}` : d.msg
      })
      .filter(Boolean)
      .join('; ')
  }
  return '请求失败'
}

async function request(path, options = {}) {
  const headers = { ...(options.headers || {}) }
  const hadToken = Boolean(authState.token)
  if (hadToken) {
    headers.Authorization = `Bearer ${authState.token}`
  }
  const isForm = typeof FormData !== 'undefined' && options.body instanceof FormData
  if (!isForm && !headers['Content-Type'] && !headers['content-type']) {
    headers['Content-Type'] = 'application/json'
  }
  const res = await fetch(BASE + path, { ...options, headers })
  let body = null
  try {
    body = await res.json()
  } catch {
    body = null
  }
  if (!res.ok) {
    // 只有「带着登录态却被拒绝」才清会话。匿名访问本就需要登录的接口时，留在当前页。
    if (res.status === 401 && hadToken && !AUTH_NO_REDIRECT.has(path)) {
      await redirectToLogin()
    }
    throw new ApiError(res.status, errorMessage(body?.detail), body?.detail)
  }
  return body
}

function uploadRequest(method, path, file, extra = {}) {
  const form = new FormData()
  form.append('file', file)
  Object.entries(extra).forEach(([k, v]) => form.append(k, v))
  return request(path, { method, headers: {}, body: form })
}

/**
 * POST 并消费 text/event-stream（data: {json}\\n\\n）。
 * onEvent 每帧回调一次；HTTP 非 2xx 抛 ApiError（校验失败时不会开流）。
 * options.signal（AbortSignal）中止时关闭读流并抛 AbortError，服务端随连接断开取消任务。
 */
async function streamPost(path, data, onEvent, options = {}) {
  const signal = options.signal
  const headers = { 'Content-Type': 'application/json', Accept: 'text/event-stream' }
  const hadToken = Boolean(authState.token)
  if (hadToken) {
    headers.Authorization = `Bearer ${authState.token}`
  }
  const res = await fetch(BASE + path, {
    method: 'POST',
    headers,
    body: JSON.stringify(data ?? {}),
    signal
  })
  if (!res.ok) {
    let body = null
    try {
      body = await res.json()
    } catch {
      body = null
    }
    if (res.status === 401 && hadToken && !AUTH_NO_REDIRECT.has(path)) {
      await redirectToLogin()
    }
    throw new ApiError(res.status, errorMessage(body?.detail), body?.detail)
  }
  if (!res.body) {
    throw new ApiError(502, '流式响应为空')
  }
  const reader = res.body.getReader()
  const onAbort = () => {
    try {
      reader.cancel()
    } catch {
      /* ignore */
    }
  }
  if (signal) {
    if (signal.aborted) {
      onAbort()
      const err = new DOMException('The operation was aborted.', 'AbortError')
      throw err
    }
    signal.addEventListener('abort', onAbort, { once: true })
  }
  try {
    const decoder = new TextDecoder()
    let buf = ''
    while (true) {
      let chunk
      try {
        chunk = await reader.read()
      } catch (e) {
        if (signal?.aborted || e?.name === 'AbortError') throw e
        throw new ApiError(
          0,
          '网络连接中断，请稍后重试（服务更新或网络波动时可能出现）',
          String(e?.message || e)
        )
      }
      const { done, value } = chunk
      if (done) break
      buf += decoder.decode(value, { stream: true })
      let sep
      while ((sep = buf.indexOf('\n\n')) >= 0) {
        const chunk = buf.slice(0, sep)
        buf = buf.slice(sep + 2)
        for (const rawLine of chunk.split('\n')) {
          const line = rawLine.trim()
          if (!line.startsWith('data:')) continue
          const payload = line.slice(5).trim()
          if (!payload || payload === '[DONE]') continue
          let event
          try {
            event = JSON.parse(payload)
          } catch {
            continue
          }
          if (onEvent) await onEvent(event)
        }
      }
    }
  } finally {
    if (signal) signal.removeEventListener('abort', onAbort)
  }
}

export const api = {
  get: (path) => request(path),
  post: (path, data) => request(path, { method: 'POST', body: JSON.stringify(data) }),
  put: (path, data) => request(path, { method: 'PUT', body: JSON.stringify(data) }),
  patch: (path, data) => request(path, { method: 'PATCH', body: JSON.stringify(data) }),
  delete: (path) => request(path, { method: 'DELETE' }),
  upload: (path, file, extra = {}) => uploadRequest('POST', path, file, extra),
  putUpload: (path, file, extra = {}) => uploadRequest('PUT', path, file, extra),
  streamPost
}
