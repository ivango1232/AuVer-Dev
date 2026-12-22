import { useContext, useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import VersionHistory, { DeltaSummary, historyLink, historyPageNumber, methodName } from './VersionHistory'
import type { HistoryPage, VersionMetadata, VersioningMethod } from './VersionHistory'
import { Pending, request, useData } from './datasetApi'
import VersionIntegrity from './VersionIntegrity'
import SnapshotActions, { restoreNotice } from './SnapshotActions'
import VersionComparison from './VersionComparison'
import { NavigationContext } from './navigation'
import TerminalPrompt from './TerminalPrompt'
import './datasets.css'

type Dataset = {
  id: string
  name: string
  description: string
  columns: string[]
  row_count: number
  column_count: number
  version_count: number
  created_at: string
  updated_at: string
  revision: string
}
type Row = { row_id: string; row_position: number; revision: string; json_values: Record<string, string> }
type Page = { items: Row[]; total: number }

function ImportForm({ close }: { close: () => void }) {
  const navigate = useContext(NavigationContext)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const body = new FormData(event.currentTarget)
    setBusy(true)
    setError('')
    try {
      const dataset = await request<Dataset>('/import', { method: 'POST', body })
      navigate('/datasets/' + dataset.id)
    } catch (reason) {
      setError((reason as Error).message)
      setBusy(false)
    }
  }
  return <form className="tui-window system-panel import-form" onSubmit={submit}>
    <TerminalPrompt command="import" />
    <h2>Импорт набора данных</h2>
    <label>Файл CSV или JSON
      <input type="file" name="file" accept=".csv,.json" required />
    </label>
    <p>UTF-8 / CSV с заголовком и разделителем «,» или «;» / JSON в виде массива объектов<br />
      Исходные данные автоматически сохранятся в версии v1 (Snapshot).</p>
    <label>Название<input name="name" maxLength={255} placeholder="По умолчанию — имя файла без расширения" /></label>
    <label>Описание<textarea name="description" rows={2} placeholder="Необязательно" /></label>
    {error && <p role="alert">{error}</p>}
    <div className="flex flex-wrap gap-3">
      <button className="primary" disabled={busy}>{busy ? 'Импортируем…' : 'Импортировать'}</button>
      <button type="button" disabled={busy} onClick={close}>Отмена</button>
    </div>
  </form>
}

function Info({ dataset: d }: { dataset: Dataset }) {
  return <>
    <p className="whitespace-pre-wrap">{d.description || 'Без описания'}</p>
    <div className="facts flex flex-wrap gap-x-6 gap-y-2">
      <span>Строк: {d.row_count}</span><span>Столбцов: {d.column_count}</span>
      <span>Создано: {new Date(d.created_at).toLocaleString('ru-RU')}</span>
      <span>Изменено: {new Date(d.updated_at).toLocaleString('ru-RU')}</span>
    </div>
  </>
}

function List() {
  const [open, setOpen] = useState(false)
  const { data, error } = useData<Dataset[]>('')
  return <>
    {open && <ImportForm close={() => setOpen(false)} />}
    <div className="tui-window system-panel">
      <div className="window-bar"><TerminalPrompt command="datasets" /></div>
      <div className="page-title reveal-1">
        <h1>Наборы данных</h1>
        {!open && <button className="primary" onClick={() => setOpen(true)}>Импортировать набор данных</button>}
      </div>
      {!data ? <Pending error={error} /> : data.length ?
        <div>
          {data.map((d, index) => <a className={`entry block reveal-${Math.min(index + 2, 6)}`} key={d.id} href={'/datasets/' + d.id}>
            <h2>{d.name} ↗</h2><Info dataset={d} />
          </a>)}
        </div> :
        <div className="history-empty reveal-2">
          <h2>Наборов данных пока нет</h2><p>Импортируйте CSV или JSON, чтобы просмотреть таблицу.</p>
        </div>}
    </div>
  </>
}

type Field = { column: string; value: string; json: boolean; fixed: boolean }
type Draft = { row?: Row; fields: Field[] }
type Saved = { changed: boolean; row_count: number }

function cell(raw: string) {
  if (raw === 'null') return <i>null</i>
  if (raw === '""') return <i aria-label="Пустая строка">—</i>
  return raw.startsWith('"') ? JSON.parse(raw) as string : raw
}

function field(column: string, raw?: string): Field {
  if (raw?.startsWith('"')) return { column, value: JSON.parse(raw), json: false, fixed: true }
  return { column, value: raw ?? '', json: raw !== undefined, fixed: !!raw && raw !== 'null' }
}

function payload(fields: Field[]) {
  const entries = fields.map(({column, value, json}) => {
    if (json) {
      try { JSON.parse(value) }
      catch { throw new Error('Проверьте значение JSON в столбце «' + column + '».') }
    }
    return JSON.stringify(column) + ':' + (json ? value : JSON.stringify(value))
  })
  return '{"data":{' + entries.join(',') + '}}'
}

type Snapshot = VersionMetadata & {columns: string[]}

function History({ id }: { id: string }) {
  const page = historyPageNumber()
  const { data, error } = useData<HistoryPage>('/' + id + '/versions?view=history&page_size=10&page=' + page)
  return <div className="tui-window system-panel">
    <div className="window-bar">
      <TerminalPrompt command="history" />
      <div className="history-nav">
        <a className="text-accent" href={'/datasets/' + id}>← К рабочей таблице</a>
        {data && <strong>{data.dataset_name}</strong>}
      </div>
    </div>
    {data ? <VersionHistory id={id} history={data} /> : <Pending error={error} />}
  </div>
}

function Digest({ value }: { value: string }) {
  const [expanded, expand] = useState(false)
  const [notice, setNotice] = useState('')
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setNotice('Скопировано')
    } catch {
      expand(true)
      setNotice('Не удалось скопировать. Выделите сумму вручную.')
    }
  }
  return <div className="digest flex flex-wrap items-center gap-2" title="Контрольная сумма содержимого версии">
    <span>SHA-256 <code>{expanded ? value : value.slice(0, 12) + '…'}</code></span>
    <button aria-expanded={expanded} onClick={() => expand(!expanded)}>
      {expanded ? 'Свернуть' : 'Показать полностью'}
    </button>
    <button onClick={copy} aria-label="Копировать полный SHA-256">Копировать</button>
    <span role="status">{notice}</span>
  </div>
}

function SnapshotInfo({ version: v, columnCount, latest = false, settled = false }: {
  version: VersionMetadata; columnCount: number; latest?: boolean; settled?: boolean
}) {
  return <section className={latest ? 'tui-window system-panel snapshot-info' : 'snapshot-info'}>
    {latest && <TerminalPrompt command={`version / v${v.version_number}`} startDelayMs={95} instant={settled} />}
    <div className="flex flex-wrap gap-3 items-center justify-between reveal-1">
      <h2>{latest ? 'Последняя версия' : 'Версия'} <span className="version-tag">v{v.version_number}</span></h2>
      {latest ? <a className="text-accent" href={'/datasets/' + v.dataset_id + '/versions/' + v.id}>Открыть версию →</a>
        : <span className="readonly-tag">Только для чтения</span>}
    </div>
    <p className="whitespace-pre-wrap reveal-2">{v.message}</p>
    <div className="facts flex flex-wrap gap-x-6 gap-y-2 reveal-3">
      <span>Создано: {new Date(v.created_at).toLocaleString('ru-RU')}</span>
      <span>Метод: <span className="method-tag">{methodName(v.versioning_method)}</span></span><span>Строк: {v.row_count}</span>
      <span>Столбцов: {columnCount}</span>
    </div>
    {v.versioning_method === 'hybrid' ? <div className="delta-summary">
      <strong>Хранение: {v.storage_method === 'snapshot' ? 'полный снимок (Snapshot)' : 'изменения (Delta)'}</strong>
      <span>Сохранено записей: {v.stored_records}</span>
      <span>Длина цепочки изменений: {v.chain_length}</span>
    </div> : <DeltaSummary stats={v.delta_stats} />}
    {latest ? <Digest value={v.checksum_sha256} /> :
      <VersionIntegrity version={v} key={v.id}><Digest value={v.checksum_sha256} /></VersionIntegrity>}
  </section>
}

function SnapshotPage({ id, versionId }: {id: string; versionId: string}) {
  const snapshot = useData<Snapshot>('/' + id + '/versions/' + versionId)
  return snapshot.data ? <Table id={id} snapshot={snapshot.data} /> : <div className="tui-window"><Pending error={snapshot.error} /></div>
}

export function VersionForm({ number, count, busy, onCancel, onSave }: {
  number: number; count: number; busy: boolean; onCancel: () => void
  onSave: (note: string, method: VersioningMethod) => void
}) {
  const [note, setNote] = useState('')
  const [method, selectMethod] = useState<VersioningMethod>('snapshot')
  const selected = number === 1 && method === 'delta' ? 'snapshot' : method
  return <form className="tui-window system-panel version-form" onSubmit={event => {
    event.preventDefault()
    if (!busy && note.trim()) onSave(note.trim(), selected)
  }}>
    <TerminalPrompt command="create-version" />
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2>Новая версия v{number}</h2><span className="facts">Строк: {count}</span>
    </div>
    <fieldset disabled={busy}>
      <legend>Метод версионирования</legend>
      <div className="version-methods">
        <label>
          <input type="radio" name="method" value="snapshot" checked={selected === 'snapshot'}
            onChange={() => selectMethod('snapshot')} />
          <span>Snapshot — полная копия<small>Сохраняет полное состояние таблицы.</small></span>
        </label>
        <label>
          <input type="radio" name="method" value="delta" checked={selected === 'delta'}
            disabled={number === 1} onChange={() => selectMethod('delta')} />
          <span>Delta — только изменения<small>{number === 1
            ? 'Для первой версии выберите Snapshot или Hybrid.'
            : 'Сохраняет изменения относительно предыдущей версии.'}</small></span>
        </label>
        <label>
          <input type="radio" name="method" value="hybrid" checked={selected === 'hybrid'}
            onChange={() => selectMethod('hybrid')} />
          <span>Hybrid — гибридное хранение<small>Автоматически чередует полные снимки и сохранение изменений, ограничивая длину цепочки версий.</small></span>
        </label>
      </div>
    </fieldset>
    <label>Описание версии
      <textarea required autoFocus rows={2} maxLength={500} disabled={busy} value={note}
        onChange={event => setNote(event.target.value)} placeholder="Что изменилось в данных?" />
    </label>
    <div className="flex flex-wrap items-center gap-3">
      <button className="primary" disabled={busy || !note.trim()}>{busy ? 'Сохранение…' : 'Сохранить версию'}</button>
      <button type="button" disabled={busy} onClick={onCancel}>Отмена</button>
    </div>
  </form>
}

function Table({ id, snapshot }: { id: string; snapshot?: Snapshot }) {
  const navigate = useContext(NavigationContext)
  const [settled, setSettled] = useState(false)
  const [page, change] = useState(1)
  const [size, resize] = useState(25)
  const [generation, refresh] = useState(0)
  const [editing, edit] = useState(false)
  const [draft, setDraft] = useState<Draft>()
  const [busy, setBusy] = useState(false)
  const [restored, showRestored] = useState(() => snapshot ? null : restoreNotice(id))
  useEffect(() => {
    if (restored) restoreNotice(id, null)
  }, [id, restored])
  const [message, notify] = useState('')
  const [error, fail] = useState('')
  const [creating, create] = useState(false)
  const [versionGeneration, refreshVersions] = useState(0)
  const versions = '/' + id + '/versions'
  const latest = useData<HistoryPage>(snapshot ? null : versions + '?view=history&page_size=1', versionGeneration)
  const newest = latest.data?.items[0]
  const base = (snapshot ? versions + '/' + snapshot.id : '/' + id) + '/rows'
  const meta = useData<Dataset>('/' + id, generation)
  const rows = useData<Page>(base + '?page=' + page + '&page_size=' + size, generation)
  useEffect(() => {
    if (error || message) document.querySelector('.edit-result')?.scrollIntoView({block: 'nearest'})
  }, [error, message, rows.data])
  const d = meta.data
  const pages = Math.max(1, Math.ceil((rows.data?.total ?? snapshot?.row_count ?? d?.row_count ?? 0) / size))
  useEffect(() => {
    if (rows.data && page > pages) change(pages)
  }, [rows.data, page, pages])

  function begin(next?: Draft) {
    // Editing can unmount the version panel, and saving can replace the whole table.
    setSettled(true)
    showRestored(null)
    setDraft(next)
    fail('')
    notify('')
  }

  async function save(method: 'POST' | 'PATCH' | 'DELETE', row?: Row) {
    if (method === 'DELETE' && !window.confirm('Удалить строку из таблицы? Отменить удаление нельзя.')) return
    setBusy(true)
    fail('')
    notify('')
    try {
      const headers = new Headers()
      if (row) headers.set('X-Row-Revision', row.revision)
      if (draft) headers.set('Content-Type', 'application/json')
      const result = await request<Saved>(base + (row ? '/' + row.row_id : ''), {
        method, headers, body: draft ? payload(draft.fields) : undefined
      })
      const last = Math.max(1, Math.ceil(result.row_count / size))
      change(method === 'POST' ? last : Math.min(page, last))
      setDraft(undefined)
      notify(!result.changed ? 'Значение не изменилось.' : method === 'POST' ? 'Строка добавлена.'
        : method === 'DELETE' ? 'Строка удалена.' : 'Изменения сохранены.')
      refresh(n => n + 1)
    } catch (reason) {
      fail((reason as Error).message)
    } finally { setBusy(false) }
  }

  async function saveVersion(note: string, method: VersioningMethod) {
    if (busy || draft || snapshot) return
    setBusy(true)
    begin()
    try {
      const saved = await request<Snapshot>(versions, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({message: note, versioning_method: method})
      })
      create(false)
      notify('Версия v' + saved.version_number + ' сохранена.')
      refresh(n => n + 1)
    } catch (reason) {
      fail((reason as Error).message)
    } finally {
      refreshVersions(n => n + 1)
      setBusy(false)
    }
  }

  if (!d) return <div className="tui-window"><Pending error={meta.error} /></div>
  const columns = snapshot?.columns ?? d.columns
  const locked = busy || !!draft || creating
  function input(f: Field, index: number) {
    function update(patch: Partial<Field>) {
      if (draft) setDraft({...draft, fields: draft.fields.map((v, i) => i === index ? {...v, ...patch} : v)})
    }
    return <div className="value-editor">
      {!f.fixed && <select aria-label={'Тип: ' + f.column} value={f.json ? 'json' : 'text'}
        disabled={busy} onChange={e => update({json: e.target.value === 'json'})}>
        <option value="text">Текст</option><option value="json">JSON</option>
      </select>}
      <textarea aria-label={f.column} autoFocus={index === 0} rows={2} disabled={busy}
        value={f.value} onChange={e => update({value: e.target.value})}
        onKeyDown={e => { if (e.key === 'Escape' && !busy) begin() }} />
      {f.json && <small>Значение JSON: {f.fixed ? 'сохраните тип' : 'например, 12, true или null'}</small>}
    </div>
  }

  return <>
    {snapshot ? <div className="tui-window system-panel snapshot-window">
      <div className="window-bar">
        <TerminalPrompt command={`version / v${snapshot.version_number}`} />
        <nav className="flex flex-wrap gap-x-5 gap-y-2">
          <a className="text-accent" href={historyLink(id, historyPageNumber())}>← К истории версий</a>
          <a className="text-accent" href={'/datasets/' + id}>К рабочей таблице</a>
        </nav>
      </div>
      <div className="page-title reveal-1">
        <h1>{d.name}</h1>
        <SnapshotActions version={snapshot} name={d.name} revision={d.revision} />
      </div>
      <SnapshotInfo version={snapshot} columnCount={snapshot.columns.length} />
    </div> : <>
    <div className="tui-window system-panel">
      <div className="window-bar">
        <TerminalPrompt command="dataset" instant={settled} />
        <a className="text-accent" href="/datasets">← Наборы данных</a>
      </div>
      <div className="dataset-info reveal-1"><h1>{d.name}</h1><Info dataset={d} /></div>
      <div className="table-actions reveal-2">
        <button disabled={locked} onClick={() => navigate(historyLink(id))}>
          История версий<span className="history-count">{latest.data?.total ?? d.version_count}</span>
        </button>
        <button disabled={locked} aria-pressed={editing} onClick={() => { edit(!editing); begin() }}>
          {editing ? 'Завершить редактирование' : 'Редактировать'}</button>
        <button disabled={locked} onClick={() => begin({fields: d.columns.map(k => field(k))})}>
          Добавить строку</button>
        <button className="primary" disabled={locked || !latest.data} onClick={() => {
          edit(false); begin(); create(true)
        }}>Создать версию</button>
      </div>
      {draft && <div className="edit-hint">Сначала сохраните или отмените правку, чтобы создать версию.</div>}
      {latest.error && <Pending error={latest.error} />}
    </div>
    {creating && <VersionForm number={(newest?.version_number ?? 0) + 1}
      count={d.row_count} busy={busy} onCancel={() => { create(false); begin() }} onSave={saveVersion} />}
    {message && <div role="status" className="tui-window edit-result text-accent">{message}</div>}
    {error && <div className="tui-window edit-result" role="alert">{error} <button disabled={busy} onClick={() => {
      begin(); create(false); refresh(n => n + 1); refreshVersions(n => n + 1)
    }}>Сбросить и обновить</button></div>}
    {restored && <div className="tui-window restore-notice" role="status">{restored}
      <button aria-label="Закрыть уведомление" onClick={() => showRestored(null)}>×</button>
    </div>}
    {!restored && !creating && !draft && newest && <SnapshotInfo version={newest} columnCount={d.column_count} latest settled={settled} />}
    {draft && !draft.row && <div className="tui-window system-panel new-row">
      <TerminalPrompt command="new-row" />
      <h2>Новая строка в конце таблицы</h2>
      <p>Для чисел, логических значений, null, массивов и объектов выберите JSON.</p>
      <div className="field-grid">{draft.fields.map((f, index) =>
        <div key={f.column}><strong>{f.column}</strong>{input(f,index)}</div>)}</div>
      <div className="flex gap-3"><button className="primary" disabled={busy} onClick={() => save('POST')}>Сохранить</button>
        <button disabled={busy} onClick={() => begin()}>Отмена</button></div>
    </div>}
    </>}
    <div className="tui-window system-panel table-window">
      <div className="window-bar">
        <TerminalPrompt command={`table / ${d.name}`} startDelayMs={130} instant={settled} />
        <div className="table-pagination reveal-1">
          <label>Строк на странице <select disabled={locked} value={size} onChange={event => {
            resize(Number(event.target.value))
            change(1)
          }}>{[25,50,100].map(n => <option key={n}>{n}</option>)}</select></label>
          <div className="flex items-center gap-3">
            <button disabled={locked || page === 1} onClick={() => change(page - 1)}>Назад</button>
            <span>{page} из {pages}</span>
            <button disabled={locked || page >= pages} onClick={() => change(page + 1)}>Далее</button>
          </div>
        </div>
      </div>
      {editing && (!draft || draft.row) && <div className="edit-hint">{draft?.row
        ? 'Редактирование: ' + draft.fields[0].column : 'Выберите ячейку, чтобы изменить её значение.'}</div>}
      <div className="table-output reveal-2">
        {!rows.data ? <Pending error={rows.error} /> : !rows.data.items.length ? <p>В таблице пока нет строк.</p> :
          <div className="overflow-x-auto" tabIndex={0}>
            <table aria-label={d.name}>
              <thead><tr><th>№</th>{columns.map(key => <th key={key}>{key}</th>)}{editing && <th>Действия</th>}</tr></thead>
              <tbody>{rows.data.items.map((row, i) => <tr key={row.row_id}>
                <td>{(page-1)*size+i+1}</td>
                {columns.map(key => {
                  const raw = row.json_values[key]
                  if (draft?.row === row && draft.fields[0].column === key) return <td key={key} className="active-cell">
                    {input(draft.fields[0],0)}
                    <div className="flex gap-2 mt-2">
                      <button className="primary" disabled={busy} onClick={() => save('PATCH', row)}>Сохранить</button>
                      <button disabled={busy} onClick={() => begin()}>Отмена</button>
                    </div>
                  </td>
                  return <td key={key}>{editing && !locked ? <button className="editable"
                    aria-label={'Изменить ' + key + ', строка ' + ((page-1)*size+i+1)}
                    onClick={() => begin({row, fields: [field(key, raw)]})}>{cell(raw)}</button> : cell(raw)}</td>
                })}
                {editing && <td><button className="danger" disabled={locked} onClick={() => save('DELETE',row)}>Удалить</button></td>}
              </tr>)}</tbody>
            </table>
          </div>}
      </div>
      <p className="table-note reveal-3">Тире обозначает пустую строку, null — пустое значение JSON.</p>
    </div>
  </>
}

export default function Datasets({ pathname }: { pathname: string }) {
  const [, , id, route, versionId] = pathname.split('/')
  return <section className="datasets">{!id ? <List /> : route === 'compare'
    ? <VersionComparison id={id} /> : route !== 'versions'
    ? <Table id={id} /> : versionId ? <SnapshotPage id={id} versionId={versionId} /> : <History id={id} />}</section>
}
