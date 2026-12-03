// A tiny, safe markdown for the assistant's replies and the providers' help: escaped first, then a few constructs.
const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]!))
export function md(s: string): string {
  const parts = esc(s).split(/```(?:[a-z]*)\n?/)
  return parts.map((p, i) => i % 2 ? `<pre>${p}</pre>` : p
    .replace(/`([^`\n]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>')
    .replace(/\n/g, '<br>')).join('')
}
