import { useEffect, useState } from 'react'
import { Pending, request, useData } from './datasetApi'
import { historyLink, historyPageNumber } from './VersionHistory'
import type { HistoryPage, VersionMetadata } from './VersionHistory'
import TerminalPrompt from './TerminalPrompt'
import './comparison.css'

const filters = {
  changes: 'Все изменения', added: 'Добавленные', deleted: 'Удалённые',
  modified: 'Изменённые', unchanged: 'Без изменений', all: 'Все строки',
}
const labels = { added: 'Добавлено', deleted: 'Удалено', modified: 'Изменено', unchanged: 'Без изменений' }
type Status = keyof typeof labels
type DiffRow = {
  row_id: string
  status: Status
  moved: boolean
  old_position: number | null
  new_position: number | null
  json_values: Record<string, string>
  changes: { column: string; old_json: string; new_json: string }[]
}
type DiffPage = {
  columns: string[]
  stats: Record<Status | 'changed_cells' | 'source_rows' | 'target_rows', number>
  items: DiffRow[]
  total: number
  page_size: number
}

function value(raw: string) {
  if (raw === 'null') return <i>null</i>
  if (raw === '""') return <i title="Пустая строка">""</i>
  if (!raw.startsWith('"')) return <code>{raw}</code>
  const text = JSON.parse(raw) as string
  if (/^(?:true|false|null|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?)$/.test(text)
    || text.startsWith('{') || text.startsWith('[') || !text.trim()) return raw
  return text
}

function Row({ row, columns }: {row: DiffRow; columns: string[]}) {
  const changes = new Map(row.changes.map(c => [c.column, c]))
  return <tr className={row.status}>
    <td>
      <strong>{labels[row.status]}</strong>
      {row.moved && <small>Позиция {row.old_position} → {row.new_position}</small>}
    </td>
    {columns.map(col => {
      const change = changes.get(col)
      return change ? <td key={col} className="changed-cell">
        <del>{value(change.old_json)}</del>{' → '}<ins>{value(change.new_json)}</ins>
      </td> : <td key={col}>{value(row.json_values[col])}</td>
    })}
  </tr>
}

function Results({ path }: {path: string}) {
  const [status, filter] = useState('changes')
  const [page, go] = useState(1)
  const { data, error } = useData<DiffPage>(path + '&status=' + status + '&page=' + page + '&page_size=25')
  if (!data) return <Pending error={error} />
  const { stats, columns, items, total, page_size } = data
  const pages = Math.ceil(total / page_size)
  const same = stats.added + stats.deleted + stats.modified === 0
  return <>
    <div className="diff-summary" aria-label="Статистика сравнения">
      {(Object.keys(labels) as Status[]).map(k =>
        <span key={k} className={k}>{labels[k]} <b>{stats[k]}</b></span>)}
      <span>Изменено ячеек <b>{stats.changed_cells}</b></span>
      <span>Строк <b>{stats.source_rows} → {stats.target_rows}</b></span>
    </div>
    <div className="diff-results">
      <div className="diff-filters" role="group" aria-label="Фильтр строк">
        {Object.entries(filters).map(([key, text]) => <button key={key} aria-pressed={status === key}
          onClick={() => { filter(key); go(1) }}>{text}</button>)}
        <span>Строк: {total}</span>
      </div>
      {!items.length ? <p role="status">{same && status === 'changes'
        ? 'Между версиями нет изменений.' : 'Нет строк для выбранного фильтра.'}</p> :
        <div className="overflow-x-auto" tabIndex={0}>
          <table aria-label="Сравнение строк">
            <thead><tr><th>Изменение</th>{columns.map(col => <th key={col}>{col}</th>)}</tr></thead>
            <tbody>{items.map(row => <Row key={row.row_id} row={row} columns={columns} />)}</tbody>
          </table>
        </div>}
      {pages > 1 && <nav aria-label="Страницы сравнения" className="history-pages">
        <button disabled={page === 1} onClick={() => go(page - 1)}>Назад</button>
        <span>{page} из {pages}</span>
        <button disabled={page === pages} onClick={() => go(page + 1)}>Далее</button>
      </nav>}
    </div>
  </>
}

function optionLabel(v: VersionMetadata) {
  return 'v' + v.version_number + ' / ' + v.message + ' / ' + new Date(v.created_at).toLocaleString('ru-RU')
}

function Compare({ id, versions }: {id: string; versions: VersionMetadata[]}) {
  const params = new URLSearchParams(location.search)
  function initial(key: string, fallback: number) {
    return versions.find(v => v.id === params.get(key))?.id ?? versions[fallback].id
  }
  const [from, setFrom] = useState(() => initial('from_version_id', 1))
  const [to, setTo] = useState(() => initial('to_version_id', 0))
  const [selected, select] = useState([from, to])
  const path = '/' + id + '/compare?' + new URLSearchParams({from_version_id: from, to_version_id: to})
  function apply(source: string, target: string) {
    setFrom(source)
    setTo(target)
    select([source, target])
    const url = new URL(location.href)
    url.searchParams.set('from_version_id', source)
    url.searchParams.set('to_version_id', target)
    window.history.replaceState(null, '', url)
  }
  function picker(label: string, current: string, change: (id: string) => void) {
    const selectedVersion = versions.find(v => v.id === current)!
    return <label>
      <span>{label}<time dateTime={selectedVersion.created_at}>{new Date(selectedVersion.created_at).toLocaleString('ru-RU')}</time></span>
      <span className="version-picker">
        <select value={current} aria-label={label} onChange={e => change(e.target.value)}
          title={optionLabel(selectedVersion)}>
          {versions.map(v => <option key={v.id} value={v.id}>{optionLabel(v)}</option>)}
        </select>
        <span aria-hidden="true">v{selectedVersion.version_number} / {selectedVersion.message}</span>
      </span>
    </label>
  }
  return <>
    <div className="diff-controls reveal-2">
      {picker('Исходная версия', from, setFrom)}
      <button className="swap" title="Сменить направление" aria-label="Сменить направление" onClick={() => apply(to, from)}>⇄</button>
      {picker('Целевая версия', to, setTo)}
      <button className="primary" onClick={() => apply(from, to)}>Сравнить</button>
    </div>
    <div className="comparison-output reveal-3">
      {from === selected[0] && to === selected[1] ? <Results key={path} path={path} />
        : <p role="status">Нажмите «Сравнить», чтобы увидеть изменения выбранных версий.</p>}
    </div>
  </>
}

export default function VersionComparison({ id }: {id: string}) {
  const [history, setHistory] = useState<HistoryPage>()
  const [error, fail] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      const path = '/' + id + '/versions?view=history&page_size=100&page='
      const get = (n: number) => request<HistoryPage>(path + n, { signal: controller.signal })
      const first = await get(1)
      for (let n = 2; n <= Math.ceil(first.total / first.page_size); n++) {
        first.items.push(...(await get(n)).items)
      }
      if (!controller.signal.aborted) setHistory(first)
    }
    load().catch(e => { if (!controller.signal.aborted) fail(e.message) })
    return () => controller.abort()
  }, [id])
  return <div className="tui-window system-panel comparison">
    <div className="window-bar">
      <TerminalPrompt command="compare" />
      <div className="history-nav">
        <a className="text-accent" href={historyLink(id, historyPageNumber())}>← К истории версий</a>
        {history && <strong>{history.dataset_name}</strong>}
      </div>
    </div>
    <h1 className="page-title reveal-1">Сравнение версий</h1>
    {!history ? <Pending error={error} /> : history.items.length < 2
      ? <div className="history-empty reveal-2">
          <h2>Для сравнения нужны хотя бы две сохранённые версии.</h2>
          <a className="history-button" href={'/datasets/' + id}>К рабочей таблице →</a>
        </div>
      : <Compare id={id} versions={history.items} />}
  </div>
}
