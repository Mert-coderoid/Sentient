export interface FoundPhoto {
  id: string
  day?: string
}

/** The pictures a tool call is about, also when its answer comes back as stored JSON text: those of `find_photos`, those
 * among the results of `find_everywhere`, and the one that `documents_show` or `about_picture` opened. */
export function picturesOf(name: string, args: unknown, result: unknown): FoundPhoto[] {
  let value = result
  if (typeof value === 'string') {
    try {
      value = JSON.parse(value)
    } catch {
      return []
    }
  }
  if (!value || typeof value !== 'object' || 'error' in value) return []
  const v = value as Record<string, any>
  const found: FoundPhoto[] =
    name === 'find_photos' && Array.isArray(v.photos)
      ? v.photos
      : name === 'find_everywhere' && Array.isArray(v.results)
        ? v.results.filter((r) => r?.source === 'photo').map((r) => ({ id: r.document_id, day: r.at }))
        : name === 'documents_show' && v.picture && v.document
          ? [{ id: v.document.id, day: v.picture.taken }]
          : name === 'about_picture' && args && typeof args === 'object'
            ? [{ id: (args as FoundPhoto).id }]
            : []
  return found.filter((p) => typeof p?.id === 'string' && /^[0-9A-Za-z_-]{8,64}$/.test(p.id)).map(({ id, day }) => ({ id, day }))
}
