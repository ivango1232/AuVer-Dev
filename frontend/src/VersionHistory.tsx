export type VersioningMethod = 'snapshot' | 'delta' | 'hybrid'

export type VersionMetadata = {
  id: string
  dataset_id: string
  version_number: number
  parent_version_id: string | null
  message: string
  created_at: string
  sealed_at: string
  versioning_method: VersioningMethod
  storage_method: 'snapshot' | 'delta'
  stored_records: number
  chain_length: number
  row_count: number
  checksum_sha256: string
  delta_stats: {records: number; added: number; deleted: number; updated: number; moved: number} | null
}

export type HistoryPage = {
  dataset_name: string
  total: number
  page: number
  page_size: number
  items: (VersionMetadata & {parent_version_number: number | null; is_latest: boolean})[]
}

export function historyPageNumber(search = location.search) {
  const page = Number(new URLSearchParams(search).get('page'))
  return Number.isInteger(page) && page > 0 && page <= 2147483647 ? page : 1
}

export function historyLink(id: string, page = 1) {
  return '/datasets/' + id + '/versions' + (page > 1 ? '?page=' + page : '')
}

export function methodName(method: VersioningMethod) {
  return { snapshot: 'Snapshot', delta: 'Delta', hybrid: 'Hybrid' }[method]
}

export function DeltaSummary({ stats }: { stats: VersionMetadata['delta_stats'] }) {
  if (!stats) return null
  return <div className="delta-summary">
    <strong>Записей изменений: {stats.records}</strong>
    <span>Добавлено: {stats.added}</span>
    <span>Удалено: {stats.deleted}</span>
    <span>Изменено: {stats.updated}</span>
    {stats.moved > 0 && <span>Перемещено: {stats.moved}</span>}
  </div>
}

export default function VersionHistory({ id, history }: { id: string; history: HistoryPage }) {
  const { dataset_name, total, page, page_size, items } = history
  const pages = Math.ceil(total / page_size)
  return <>
    <div className="page-title reveal-1">
      <h1>История версий</h1>
      <div className="history-line">
        <span className="history-total">Всего версий: {total}</span>
        <a className="history-button primary" href={'/datasets/' + id + '/compare' + (page > 1 ? '?page=' + page : '')}>
          Сравнить версии
        </a>
      </div>
    </div>
    {!total ? <section className="history-empty reveal-2">
      <h2>У этого набора данных пока нет сохранённых версий</h2>
      <a className="history-button" href={'/datasets/' + id}>Перейти к таблице и создать первую версию →</a>
    </section> : !items.length ? <div className="history-empty reveal-2">
      <p>На этой странице нет версий.</p>
      <a className="text-accent" href={historyLink(id)}>К началу истории</a>
    </div> : <>
      <ol className="history-list" aria-label={'Версии набора ' + dataset_name}>
        {items.map((v, index) => <li key={v.id} className={`reveal-${Math.min(index + 2, 6)}`}>
          <div className="history-summary">
            <div className="history-line">
              <strong className="version-tag">v{v.version_number}</strong>
              {v.is_latest && <span className="readonly-tag">Последняя версия</span>}
              <h2>{v.message}</h2>
            </div>
            <div className="history-meta">
              <time dateTime={v.created_at}>{new Date(v.created_at).toLocaleString('ru-RU')}</time>
              <span>Строк: {v.row_count}</span>
              {v.versioning_method === 'hybrid' ? <>
                <span className="method-tag">Hybrid / <strong className={v.storage_method === 'snapshot' ? 'text-accent' : ''}>
                  {methodName(v.storage_method)}
                </strong></span>
                <span>Сохранено записей: {v.stored_records}</span>
              </> : <span className="method-tag">{methodName(v.storage_method)}</span>}
              {v.parent_version_number !== null && <span>Родитель: v{v.parent_version_number}</span>}
              <span>SHA-256 <code>{v.checksum_sha256.slice(0, 12)}</code></span>
            </div>
            {v.versioning_method === 'delta' && <DeltaSummary stats={v.delta_stats} />}
          </div>
          <a className="history-button" aria-label={'Открыть версию v' + v.version_number}
             href={historyLink(id) + '/' + v.id + (page > 1 ? '?page=' + page : '')}>Открыть версию →</a>
        </li>)}
      </ol>
      {pages > 1 && <nav aria-label="Страницы истории" className="history-pages reveal-3">
        {page > 1 ? <a className="history-button" href={historyLink(id, page - 1)}>Назад</a> : <button disabled>Назад</button>}
        <span>{page} из {pages}</span>
        {page < pages ? <a className="history-button" href={historyLink(id, page + 1)}>Далее</a> : <button disabled>Далее</button>}
      </nav>}
    </>}
  </>
}
