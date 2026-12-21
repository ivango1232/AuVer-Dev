import { useCallback, useEffect, useRef, useState } from 'react'

export type ConnectionStatus = 'checking' | 'connected' | 'unavailable' | 'unknown'

type HealthResponse = {
  status: 'ok' | 'degraded'
  service: 'AuVer API'
  database: { status: 'connected' | 'unavailable' }
}

function isHealthResponse(value: unknown): value is HealthResponse {
  if (typeof value !== 'object' || value === null) return false
  const data = value as Partial<HealthResponse>
  return (
    data.service === 'AuVer API' &&
    ((data.status === 'ok' && data.database?.status === 'connected') ||
      (data.status === 'degraded' && data.database?.status === 'unavailable'))
  )
}

export function useHealth() {
  const [api, setApi] = useState<ConnectionStatus>('checking')
  const [database, setDatabase] = useState<ConnectionStatus>('checking')
  const [isChecking, setIsChecking] = useState(true)
  const [checkedAt, setCheckedAt] = useState<Date | null>(null)
  const controller = useRef<AbortController | null>(null)
  const requestId = useRef(0)

  const check = useCallback(async () => {
    controller.current?.abort()
    const activeId = ++requestId.current
    const activeController = new AbortController()
    controller.current = activeController
    const timeout = window.setTimeout(() => activeController.abort(), 8000)
    setIsChecking(true)

    try {
      const response = await fetch('/api/health', {
        signal: activeController.signal,
        cache: 'no-store',
        headers: { Accept: 'application/json' },
      })
      const data: unknown = await response.json()
      if (
        !isHealthResponse(data) ||
        (response.status !== 200 && response.status !== 503) ||
        (response.status === 200) !== (data.status === 'ok')
      ) {
        throw new Error('Invalid health response')
      }
      if (requestId.current !== activeId) return
      setApi('connected')
      setDatabase(data.database.status)
    } catch {
      if (requestId.current !== activeId) return
      setApi('unavailable')
      setDatabase('unknown')
    } finally {
      window.clearTimeout(timeout)
      if (requestId.current === activeId) {
        setCheckedAt(new Date())
        setIsChecking(false)
      }
    }
  }, [])

  useEffect(() => {
    void check()
    const interval = window.setInterval(() => void check(), 15000)
    return () => {
      window.clearInterval(interval)
      requestId.current += 1
      controller.current?.abort()
    }
  }, [check])

  return { api, database, isChecking, checkedAt, check }
}
