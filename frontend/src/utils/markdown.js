import { marked, Renderer } from 'marked'

function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function safeHref(raw) {
  const href = String(raw ?? '').trim()
  if (!href) return ''
  // 去掉 HTML 实体、空白和控制字符后再判断协议，避免 javascript: 等混淆协议
  const normalized = href
    .replace(/&#x?[0-9a-f]+;?/gi, '')
    .replace(/&[a-z]+;/gi, '')
    .replace(/[\u0000-\u0020\u007f]+/g, '')
    .toLowerCase()
  if (
    normalized.startsWith('javascript:') ||
    normalized.startsWith('vbscript:') ||
    normalized.startsWith('data:')
  ) {
    return ''
  }
  const scheme = normalized.match(/^([a-z][a-z0-9+.-]*):/)
  if (scheme && !['http', 'https', 'mailto'].includes(scheme[1])) return ''
  return href
}

class SafeRenderer extends Renderer {
  // 不允许模型输出里的原始 HTML 直接进入 DOM。
  html(text) {
    return escapeHtml(text)
  }

  link(href, title, text) {
    const clean = safeHref(href)
    if (!clean) return text
    const titleAttr = title ? ` title="${escapeHtml(title)}"` : ''
    return `<a href="${escapeHtml(clean)}"${titleAttr} target="_blank" rel="noopener noreferrer">${text}</a>`
  }

  image(href, title, text) {
    const clean = safeHref(href)
    if (!clean) return escapeHtml(text || '')
    const titleAttr = title ? ` title="${escapeHtml(title)}"` : ''
    return `<img src="${escapeHtml(clean)}" alt="${escapeHtml(text || '')}"${titleAttr} loading="lazy">`
  }

  table(header, body) {
    const tbody = body ? `<tbody>${body}</tbody>` : ''
    return `<div class="md-table-wrap"><table>\n<thead>\n${header}</thead>\n${tbody}</table></div>\n`
  }

  checkbox(checked) {
    return checked ? '☑ ' : '☐ '
  }
}

/** 把模型返回的 Markdown 转成可安全 v-html 渲染的 HTML。 */
export function renderMarkdown(text) {
  const source = String(text ?? '')
  if (!source.trim()) return ''
  try {
    return marked.parse(source, {
      gfm: true,
      breaks: true,
      renderer: new SafeRenderer()
    })
  } catch {
    return `<p>${escapeHtml(source).replace(/\n/g, '<br>')}</p>`
  }
}
