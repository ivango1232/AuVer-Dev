import { useEffect, useState } from 'react'

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch('/api/datasets' + path, options).catch(() => null)
  if (!response) throw new Error('Нет связи с сервером.')
  const data = await response.json().catch(() => null)
  if (!response.ok || !data) {
    throw new Error(data?.detail || (response.status === 413 ? 'Файл слишком большой.' : 'Сервер недоступен. Повторите попытку позже.'))
  }
  return data
}

export function useData<T>(path: string | null, generation = 0): {data?: T; error?: string} {
  const [result, setResult] = useState<{path: string; generation: number; data?: T; error?: string}>()
  useEffect(() => {
    if (path === null) return
    const controller = new AbortController()
    request<T>(path, { signal: controller.signal })
      .then(data => {
        if (!controller.signal.aborted) setResult({ path, generation, data })
      })
      .catch(error => {
        if (!controller.signal.aborted) setResult({ path, generation, error: error.message })
      })
    return () => controller.abort()
  }, [path, generation])
  return result?.path === path && result.generation === generation ? result : {}
}

export function Pending({ error }: { error?: string }) {
  return error ? <p role="alert">{error} <button onClick={() => location.reload()}>Повторить</button></p>
    : <p role="status">Загрузка…</p>
}
