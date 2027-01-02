/** Photos and screenshots a question found, small, from the user's own computer. */
import { IconPhotoOff } from '@tabler/icons-react'
import { useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { Dialog, Skeleton } from '@/components/ui'
import { api } from '@/lib/api'
import { cn, formatDay } from '@/lib/utils'
import type { FoundPhoto } from './photos'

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

export function FoundPhotos({ photos }: { photos: FoundPhoto[] }) {
  if (!photos.length) return null
  return (
    <div className="grid grid-cols-3 gap-1.5 sm:grid-cols-4">
      {photos.map((p) => (
        <PhotoTile key={p.id} id={p.id} day={p.day} />
      ))}
    </div>
  )
}
