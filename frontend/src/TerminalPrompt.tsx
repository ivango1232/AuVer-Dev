import { useEffect, useState } from 'react'

type Props = { command: string; startDelayMs?: number; instant?: boolean }

export default function TerminalPrompt({ command, startDelayMs = 45, instant = false }: Props) {
  // null means the cursor has settled and only the permanent text is needed.
  const [output, setOutput] = useState<string | null>(() =>
    instant || typeof window === 'undefined' || window.matchMedia('(prefers-reduced-motion: reduce)').matches
      ? null : '')

  useEffect(() => {
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)')
    if (instant || motion.matches) {
      setOutput(null)
      return
    }

    const chars = Array.from(command)
    // Keep long dataset names within the same half-second typing budget.
    const interval = Math.min(40, 500 / Math.max(1, chars.length - 1))
    let timer: number
    let start: number
    function type() {
      const now = performance.now()
      start ??= now
      const count = Math.min(chars.length, 1 + Math.floor((now - start) / interval))
      setOutput(chars.slice(0, count).join(''))
      if (count < chars.length) {
        timer = window.setTimeout(type, Math.max(1, start + count * interval - now))
      } else {
        timer = window.setTimeout(finish, 200)
      }
    }
    function finish() {
      window.clearTimeout(timer)
      setOutput(null)
    }
    setOutput('')
    timer = window.setTimeout(type, startDelayMs)
    motion.addEventListener('change', finish)
    return () => {
      window.clearTimeout(timer)
      motion.removeEventListener('change', finish)
    }
  }, [command, startDelayMs, instant])

  const active = !instant && output !== null
  const typing = active && output !== command
  return <span className="window-prompt" data-typing={typing || undefined} data-instant={instant || undefined}>
    <span aria-hidden="true">~ &gt; </span>
    <span className="prompt-command" title={command}>
      {/* Reserve the final width and expose one stable command to screen readers. */}
      <span className="prompt-text">{command}</span>
      {active && <span className="prompt-output" aria-hidden="true">{output && <span>{output}</span>}</span>}
    </span>
  </span>
}
