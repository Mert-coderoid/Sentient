export const GOOGLE_SEARCH = 'https://photos.google.com/search/'

export interface PhotosFound {
  photos: Array<{ id: string; day?: string }>
  google_photos?: string
}

/** What `find_photos` answered, also when it comes back as stored JSON text; null for anything else. */
export function asPhotos(result: unknown): PhotosFound | null {
  let value = result
  if (typeof value === 'string') {
    try {
      value = JSON.parse(value)
    } catch {
      return null
    }
  }
  if (!value || typeof value !== 'object' || !Array.isArray((value as PhotosFound).photos)) return null
  const { photos, google_photos } = value as PhotosFound
  return {
    photos: photos.filter((p) => typeof p?.id === 'string' && /^[0-9a-f]{24}$/.test(p.id)),
    google_photos: typeof google_photos === 'string' && google_photos.startsWith(GOOGLE_SEARCH) ? google_photos : undefined
  }
}

/** The address the Google Photos app and page open with this search. */
export function googleLink(query: string): string {
  return GOOGLE_SEARCH + encodeURIComponent(query.replace(/[^\p{L}\p{N}\s']/gu, ' ').split(/\s+/).filter(Boolean).join(' ').slice(0, 300))
}
