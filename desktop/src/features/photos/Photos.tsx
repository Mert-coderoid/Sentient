/** Photos a question found: small pictures from the user's own computer, and the same question in Google Photos. */
import { IconBrandGooglePhotos, IconPhotoOff } from '@tabler/icons-react'
import { useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { Button, Dialog, Skeleton } from '@/components/ui'
import { api } from '@/lib/api'
import { getBridge } from '@/lib/bridge'
import { cn, formatDay } from '@/lib/utils'
import { GOOGLE_SEARCH, type PhotosFound } from './photos'

function Picture({ id, big, className }: { id: string; big?: boolean; className?: string }) {
  const blob = useQuery({ queryKey: ['photos', id, !!big], queryFn: () => api.photos.picture(id, big), retry: false, staleTime: Infinity, gcTime: 300_000 })
  const [url, setUrl] = useState('')
  useEffect(() => {
    if (!blob.data) return
    const made = URL.createObjectURL(blob.data)
    setUrl(made)
    return () => URL.revokeObjectURL(made)
  }, [blob.data])
  if (blob.isError) return <IconPhotoOff size={20} className={cn('m-auto text-fg-subtle', className)} aria-label="That photo isn't there any more." />
  return url ? <img src={url} alt="" className={className} /> : <Skeleton className={cn('size-full', className)} />
}

export function PhotoTile({ id, day, className }: { id: string; day?: string; className?: string }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button type="button" onClick={() => setOpen(true)} aria-label="Open the photo" className={cn('relative flex aspect-square overflow-hidden rounded-lg border border-border bg-sunken', className)}>
        <Picture id={id} className="size-full object-cover" />
        {day && (
          <span translate="no" className="absolute bottom-1 left-1 rounded bg-black/60 px-1.5 py-0.5 text-2xs text-white">
            {formatDay(day)}
          </span>
        )}
      </button>
      <Dialog open={open} onOpenChange={setOpen} size="lg" title={day ? <span translate="no">{formatDay(day)}</span> : 'Photo'}>
        <div className="flex min-h-40 justify-center">{open && <Picture id={id} big className="max-h-[70vh] max-w-full object-contain" />}</div>
      </Dialog>
    </>
  )
}

export function GooglePhotosButton({ url }: { url: string }) {
  if (!url.startsWith(GOOGLE_SEARCH)) return null
  return (
    <Button variant="secondary" className="h-10" leftIcon={<IconBrandGooglePhotos size={16} />} onClick={() => void getBridge().openExternal(url)}>
      Search in Google Photos
    </Button>
  )
}

export function FoundPhotos({ found }: { found: PhotosFound }) {
  return (
    <div className="space-y-2.5">
      {found.photos.length > 0 && (
        <div className="grid grid-cols-3 gap-1.5 sm:grid-cols-4">
          {found.photos.map((p) => (
            <PhotoTile key={p.id} id={p.id} day={p.day} />
          ))}
        </div>
      )}
      {found.google_photos && <GooglePhotosButton url={found.google_photos} />}
    </div>
  )
}
