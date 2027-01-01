/** On a phone the interface opens without the computer too, and can be put on the home screen. Browsers allow that only on a
 *  page that came over HTTPS (or from this computer itself); anywhere else nothing happens here. */
export function keepForOffline(): void {
  if (window.sentient || !import.meta.env.PROD || !window.isSecureContext || !location.protocol.startsWith('http') || !('serviceWorker' in navigator)) return
  const link = document.createElement('link')
  link.rel = 'manifest'
  link.href = './manifest.webmanifest'
  document.head.append(link)
  navigator.serviceWorker
    .register('./sw.js')
    .then(() => navigator.serviceWorker.ready)
    .then((r) => r.active?.postMessage('keep'))
    .catch(() => undefined) // it works as before, only not without the computer
}
