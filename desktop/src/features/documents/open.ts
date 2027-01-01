import { toast } from 'sonner'
import { api } from '@/lib/api'

/** Fetched and then handed to the browser: the access token stays out of an address it would remember. */
export async function openDocument(id: string, name: string): Promise<void> {
  try {
    const link = document.createElement('a')
    link.href = URL.createObjectURL(await api.documents.file(id))
    link.download = name
    link.click()
    setTimeout(() => URL.revokeObjectURL(link.href), 60_000)
  } catch {
    toast.error("Couldn't open that file", { description: 'It may have been moved or deleted.' })
  }
}
