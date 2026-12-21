import { useState } from 'react'
import type { ReactNode } from 'react'
import { request } from './datasetApi'
import type { VersionMetadata } from './VersionHistory'

type Check = {
  version_id: string
  version_number: number
  storage_method: string
  stored_checksum_sha256: string
  computed_checksum_sha256: string | null
  expected_row_count: number
  actual_row_count: number | null
  checksum_matches: boolean | null
  row_count_matches: boolean | null
  status: 'verified' | 'mismatch' | 'unavailable'
  checked_at: string
}

type State = { phase: 'idle' | 'loading' } | { phase: 'error'; message: string } | { phase: 'done'; result: Check }

export function validCheck(version: VersionMetadata, result: Check) {
  if (result.version_id !== version.id || result.version_number !== version.version_number
    || result.storage_method !== version.storage_method || result.expected_row_count !== version.row_count
    || result.stored_checksum_sha256 !== version.checksum_sha256
    || typeof result.checked_at !== 'string' || !Number.isFinite(Date.parse(result.checked_at))) return false

  const { computed_checksum_sha256: hash, actual_row_count: count } = result
  if (result.status === 'unavailable') {
    return hash === null && count === null && result.checksum_matches === null && result.row_count_matches === null
  }
  if (typeof hash !== 'string' || !/^[0-9a-f]{64}$/.test(hash)
    || count === null || !Number.isSafeInteger(count) || count < 0) return false
  const hashMatches = hash === version.checksum_sha256
  const countMatches = count === version.row_count
  return result.checksum_matches === hashMatches && result.row_count_matches === countMatches
    && result.status === (hashMatches && countMatches ? 'verified' : 'mismatch')
}

function Summary({ result }: { result: Check }) {
  const valid = result.status === 'verified'
  const unavailable = result.status === 'unavailable'
  return <div className={'integrity-result ' + result.status}>
    <div className="integrity-heading">
      <strong>{unavailable ? 'Проверка недоступна' : valid ? 'Целостность подтверждена' : 'Целостность нарушена'}</strong>
      <time dateTime={result.checked_at}>Проверка · {new Date(result.checked_at).toLocaleString('ru-RU')}</time>
    </div>
    {unavailable ? <div>{result.storage_method === 'delta'
      ? 'Не удалось воспроизвести цепочку изменений Delta.'
      : 'Не удалось воспроизвести полный снимок.'}</div> : <>
      <div className="integrity-facts">
        <span>{result.checksum_matches ? 'Контрольные суммы SHA-256 совпадают' : 'Контрольные суммы SHA-256 различаются'}</span>
        <span>{result.row_count_matches
          ? 'Количество строк совпадает · ' + result.actual_row_count
          : 'Количество строк различается. Ожидалось ' + result.expected_row_count + ', получено ' + result.actual_row_count}</span>
      </div>
      <details>
        <summary>Сравнить SHA-256</summary>
        <div>Сохранённая <code>{result.stored_checksum_sha256}</code></div>
        <div>Вычисленная <code>{result.computed_checksum_sha256}</code></div>
      </details>
    </>}
  </div>
}

export default function VersionIntegrity({ version, children }: { version: VersionMetadata; children: ReactNode }) {
  const [state, setState] = useState<State>({phase: 'idle'})
  const loading = state.phase === 'loading'
  async function check() {
    if (loading) return
    setState({phase: 'loading'})
    try {
      const result = await request<Check>('/' + version.dataset_id + '/versions/' + version.id + '/verify',
        { cache: 'no-store' })
      if (!validCheck(version, result)) {
        throw new Error('Сервер вернул неполный результат.')
      }
      setState({phase: 'done', result})
    } catch (reason) {
      setState({phase: 'error', message: (reason as Error).message})
    }
  }
  return <>
    <div className="integrity-actions">
      {children}
      <button disabled={loading} onClick={check}>{loading ? 'Проверяем…' : 'Проверить целостность'}</button>
    </div>
    <div aria-live="polite" aria-busy={loading}>
      {state.phase === 'error' && <div role="alert" className="integrity-result unavailable">
        <strong>Не удалось выполнить проверку</strong> {state.message}
      </div>}
      {state.phase === 'done' && <Summary result={state.result} />}
    </div>
  </>
}
