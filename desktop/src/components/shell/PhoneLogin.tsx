import { motion } from 'motion/react'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Logo } from '@/components/brand/Logo'
import { Button } from '@/components/ui'
import { askForCode, claimPhoneCode, codeInAddress, leaveCodePage } from '@/lib/phoneCode'

/** First visit from the user's phone, or its sign-in is gone: a one-time code, sent to the phone or read on the computer. */
export function PhoneLogin() {
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [asking, setAsking] = useState(false)
  const [sent, setSent] = useState('')
  const tried = useRef(false)

  const ask = async () => {
    setAsking(true)
    setError('')
    const answer = await askForCode()
    setSent(answer.sent ? answer.text : '')
    if (!answer.sent) setError(answer.text)
    setAsking(false)
  }

  const connect = async (value: string) => {
    setBusy(true)
    setError('')
    const problem = await claimPhoneCode(value)
    if (problem) {
      setError(problem)
      setBusy(false)
    } else leaveCodePage()
  }

  // the QR code carries the code in the part of the address that is never sent anywhere
  useEffect(() => {
    const found = codeInAddress(window.location.hash)
    if (!found || tried.current) return
    tried.current = true
    setCode(found)
    void connect(found)
  }, [])

  const submit = (e: FormEvent) => {
    e.preventDefault()
    void connect(code)
  }

  return (
    <div className="flex h-full items-center justify-center overflow-y-auto bg-bg p-6">
      <motion.form initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} onSubmit={submit} className="w-full max-w-sm text-center">
        <Logo size={64} className="mx-auto" />
        <h1 className="mt-6 text-xl font-semibold text-fg">Connect this phone</h1>
        <p className="mt-2 text-sm text-fg-muted">Your computer sends a code to the phone you set up before.</p>
        <Button type="button" variant={sent ? 'secondary' : 'primary'} className="mt-4 h-11 w-full" loading={asking} onClick={() => void ask()}>
          {sent ? 'Send it another way' : 'Send me a code'}
        </Button>
        {sent && <p className="mt-3 text-sm text-fg">{sent}</p>}
        <input
          value={code}
          onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 8))}
          inputMode="numeric"
          autoComplete="one-time-code"
          aria-label="Code"
          placeholder="8 digits"
          className="mt-6 h-12 w-full rounded-xl border border-border-strong bg-field text-center text-xl tracking-[0.3em] text-fg outline-none focus:border-accent"
        />
        {error && <p className="mt-3 text-sm text-danger">{error}</p>}
        <Button type="submit" variant="primary" className="mt-4 h-11 w-full" loading={busy} disabled={code.length !== 8}>
          Connect
        </Button>
        <p className="mt-6 text-xs text-fg-muted">At the computer, "sentient phone" shows a code too.</p>
      </motion.form>
    </div>
  )
}
