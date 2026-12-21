import type { ReactNode } from 'react'
import { useHealth } from './useHealth'
import Datasets from './Datasets'

const datasets = location.pathname.startsWith('/datasets')
import type { ConnectionStatus } from './useHealth'

const docsUrl = import.meta.env.VITE_API_DOCS_URL ?? 'http://localhost:8001/docs'

function Icon({ name, className = '' }: { name: 'database' | 'server' | 'arrow' | 'refresh' | 'code' | 'terminal'; className?: string }) {
  const paths: Record<typeof name, ReactNode> = {
    database: <><ellipse cx="12" cy="5" rx="8" ry="3" /><path d="M4 5v7c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12v7c0 1.7 3.6 3 8 3s8-1.3 8-3v-7" /></>,
    server: <><rect x="3" y="3" width="18" height="7" rx="2" /><rect x="3" y="14" width="18" height="7" rx="2" /><path d="M7 6.5h.01M7 17.5h.01M11 6.5h6M11 17.5h6" /></>,
    arrow: <path d="M7 17 17 7M7 7h10v10" />,
    refresh: <><path d="M20 7v5h-5M4 17v-5h5" /><path d="M6.1 7a7 7 0 0 1 11.6-1L20 9M4 15l2.3 3A7 7 0 0 0 17.9 17" /></>,
    code: <><path d="m8 6-6 6 6 6M16 6l6 6-6 6M14 3l-4 18" /></>,
    terminal: <><rect x="2" y="4" width="20" height="16" rx="3" /><path d="m6 9 3 3-3 3M12 15h5" /></>,
  }
  return <svg className={className} width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name]}</svg>
}

const labels: Record<ConnectionStatus, string> = {
  checking: 'Проверяем…',
  connected: 'Подключено',
  unavailable: 'Недоступно',
  unknown: 'Не проверено',
}

function StatusBadge({ status }: { status: ConnectionStatus }) {
  return <span className={`status-badge status-${status}`}><span className="status-dot" />{labels[status]}</span>
}

function App() {
  const health = useHealth()
  const ready = health.api === 'connected' && health.database === 'connected'
  const pending = health.api === 'checking'

  return (
    <div className="min-h-screen flex flex-col">
      <a className="skip-link" href="#main">Перейти к содержимому</a>
      <header className="site-header">
        <div className="page-width flex items-center justify-between gap-5">
          <a className="brand flex items-center gap-3" href="/" aria-label="AuVer — главная">
            <img src="/favicon.svg" alt="" width="34" height="34" />
            <span>AuVer</span><span className="brand-caption hidden sm:inline">Audit &amp; Version</span>
          </a>
          <span className="local-badge"><span className="local-dot" />Локальное окружение</span>
        </div>
      </header>

      <nav className="nav-bar" aria-label="Основная навигация">
        <div className="page-width flex items-center justify-between">
          <div className="flex items-center gap-5">
            <a className={datasets ? 'muted-link' : 'nav-active'} href="/" aria-current={!datasets ? 'page' : undefined}>Обзор</a>
            <a className={datasets ? 'nav-active' : 'muted-link'} href="/datasets" aria-current={datasets ? 'page' : undefined}>Наборы данных</a>
          </div>
          <a className="muted-link flex items-center gap-2" href={docsUrl} target="_blank" rel="noreferrer">Документация API<Icon name="arrow" className="small-icon" /></a>
        </div>
      </nav>

      <main id="main" className="page-width flex-1">
        {datasets ? <Datasets /> : <>
        <section className="hero grid gap-10 lg:grid-cols-[1.65fr_1fr] lg:items-center" aria-labelledby="hero-title">
          <div>
            <p className="eyebrow">ДАННЫЕ. ИСТОРИЯ. ВОСПРОИЗВОДИМОСТЬ.</p>
            <h1 id="hero-title">AuVer<span className="text-accent">.</span></h1>
            <p className="hero-expansion">Audit &amp; Version</p>
            <p className="slogan">Track. Version. Reproduce.</p>
            <p className="hero-description">Локальное приложение для версионирования табличных данных. Загружайте CSV и JSON в PostgreSQL, просматривайте таблицы и редактируйте данные.</p>
          </div>
          <aside className="stage-card">
            <span className="stage-label">ВЕРСИИ <span>/ SNAPSHOT · DELTA · HYBRID</span></span>
            <div className="stage-icon"><Icon name="terminal" /></div>
            <h2>Таблицы CSV и JSON</h2>
            <p>Сравнивайте версии, проверяйте SHA-256 и восстанавливайте данные.</p>
            <div className="stage-note"><a className="text-accent text-sm" href="/datasets">Перейти к наборам данных →</a></div>
          </aside>
        </section>

        <section className="system-panel" aria-labelledby="system-title">
          <div className="panel-heading flex flex-wrap items-center justify-between gap-4">
            <div><h2 id="system-title">Состояние системы</h2><p>Фактическая проверка соединения с API и PostgreSQL</p></div>
            <button type="button" className="refresh-button flex items-center gap-2" onClick={() => void health.check()} disabled={health.isChecking}><Icon name="refresh" className={health.isChecking ? 'animate-spin' : ''} />{health.isChecking ? 'Проверяем…' : 'Проверить'}</button>
          </div>
          <div className="status-grid grid md:grid-cols-2" aria-live="polite" aria-atomic="true" aria-busy={health.isChecking}>
            <div className="service-row flex items-start gap-4">
              <span className="service-icon"><Icon name="server" /></span>
              <div className="min-w-0 flex-1"><div className="service-title flex flex-wrap items-center justify-between gap-3"><h3>Сервер API</h3><StatusBadge status={health.api} /></div><p>FastAPI <span className="separator">/</span> Python</p><code>GET /api/health</code></div>
            </div>
            <div className="service-row flex items-start gap-4">
              <span className="service-icon"><Icon name="database" /></span>
              <div className="min-w-0 flex-1"><div className="service-title flex flex-wrap items-center justify-between gap-3"><h3>База данных</h3><StatusBadge status={health.database} /></div><p>PostgreSQL <span className="separator">/</span> Docker Volume</p><code>Проверка запросом SELECT 1</code></div>
            </div>
          </div>
          <div className="panel-footer flex flex-wrap items-center justify-between gap-3">
            <p className={ready ? 'text-accent' : 'text-muted'}><span className={`summary-dot ${ready ? 'is-ready' : ''}`} />{pending ? 'Подключаемся к окружению' : ready ? 'Все компоненты доступны' : health.api === 'connected' ? 'Сервер доступен, PostgreSQL не отвечает' : 'Нет связи с сервером. Состояние БД неизвестно.'}</p>
            <p className="check-time">{health.checkedAt ? `Проверено в ${health.checkedAt.toLocaleTimeString('ru-RU')}` : 'Ожидание первого ответа'}<span className="separator">·</span>каждые 15 сек.</p>
          </div>
        </section>

        <div className="workspace-note flex items-start gap-3"><Icon name="database" /><p>Всё остаётся локально<span>Данные PostgreSQL сохраняются в Docker Volume между перезапусками приложения.</span></p></div>
        </>}
      </main>

      <footer className="site-footer"><div className="page-width flex flex-wrap items-center justify-between gap-3"><p><strong>AuVer</strong><span className="separator">/</span>Audit &amp; Version</p><p>Курсовой проект<span className="separator">·</span>v0.11.0</p></div></footer>
    </div>
  )
}

export default App
