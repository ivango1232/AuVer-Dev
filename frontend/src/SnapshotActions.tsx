import { useContext, useRef, useState } from 'react'
import { request } from './datasetApi'
import type { VersionMetadata } from './VersionHistory'
import { NavigationContext } from './navigation'
import TerminalPrompt from './TerminalPrompt'

export function restoreNotice(id: string, value?: string | null): string | null {
  const key = 'auver.restore.' + id
  try {
    if (value === undefined) return sessionStorage.getItem(key)
    if (value === null) sessionStorage.removeItem(key)
    else sessionStorage.setItem(key, value)
  } catch {
    // Storage can be disabled even after the server has completed the restore.
  }
  return null
}

type Props = { version: VersionMetadata; name: string; revision: string }

export default function SnapshotActions({ version, name, revision }: Props) {
  const navigate = useContext(NavigationContext)
  const dialog = useRef<HTMLDialogElement>(null)
  const [dialogOpen, setDialogOpen] = useState(false)
  const [exporting, showFormats] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, fail] = useState('')
  const path = '/' + version.dataset_id + '/versions/' + version.id

  async function restore() {
    if (busy) return
    setBusy(true)
    fail('')
    try {
      const result = await request<{changed: boolean}>(path + '/restore', {
        method: 'POST', headers: { 'X-Dataset-Revision': revision },
      })
      const message = result.changed
        ? 'Рабочая таблица восстановлена из версии v' + version.version_number + '. История версий сохранена.'
        : 'Рабочая таблица уже соответствует версии v' + version.version_number + '. Изменений нет.'
      restoreNotice(version.dataset_id, message)
      navigate('/datasets/' + version.dataset_id)
    } catch (reason) {
      fail((reason as Error).message)
      setBusy(false)
    }
  }

  return <div className="snapshot-actions">
    <div className="export-options" onBlur={e => {
      if (!e.currentTarget.contains(e.relatedTarget)) showFormats(false)
    }} onKeyDown={e => { if (e.key === 'Escape') showFormats(false) }}>
      <button aria-expanded={exporting} onClick={() => showFormats(!exporting)}>Экспорт <span aria-hidden="true">⌄</span></button>
      {exporting && <div className="tui-window system-panel" role="group" aria-label="Формат экспорта">
        {['csv', 'json'].map(format => <a key={format} download
          href={'/api/datasets' + path + '/export?format=' + format}
          onClick={() => showFormats(false)}>{format.toUpperCase()}</a>)}
      </div>}
    </div>
    <button className="primary" onClick={() => {
      fail('')
      setDialogOpen(true)
      dialog.current?.showModal()
    }}>Восстановить версию</button>
    <dialog ref={dialog} className="tui-window system-panel restore-dialog" aria-labelledby="restore-title"
      onClose={() => setDialogOpen(false)}
      onCancel={event => { if (busy) event.preventDefault() }}>
      <div className="restore-content">
        <TerminalPrompt key={String(dialogOpen)} command="restore" instant={!dialogOpen} />
        <h2 id="restore-title">Восстановить версию v{version.version_number}?</h2>
        <div className="restore-meta">
          <strong>{name}</strong>
          <span>{new Date(version.created_at).toLocaleString('ru-RU')}</span>
          <span>Строк: {version.row_count}</span>
        </div>
        <p>Содержимое рабочей таблицы будет заменено данными выбранной версии.</p>
        <p className="restore-warning">Изменения, которые вы не сохранили в отдельной версии, будут потеряны.</p>
        <p>Вся история версий сохранится. Новая версия автоматически не создаётся.</p>
        {error && <p role="alert">{error}</p>}
        <div className="restore-buttons">
          <button autoFocus disabled={busy} onClick={() => dialog.current?.close()}>Отмена</button>
          <button className="primary" disabled={busy} onClick={restore}>{busy ? 'Восстановление…' : 'Восстановить'}</button>
        </div>
      </div>
    </dialog>
  </div>
}
