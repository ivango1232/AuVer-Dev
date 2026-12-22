import { useState } from 'react'
import type { ReactNode } from 'react'
import { useHealth } from './useHealth'
import type { ConnectionStatus } from './useHealth'
import Datasets from './Datasets'
import TerminalPrompt from './TerminalPrompt'
import { NavigationContext, useNavigation } from './navigation'

const docsUrl = import.meta.env.VITE_API_DOCS_URL ?? 'http://localhost:8001/docs'

function Icon({ name, className = '' }: { name: 'database' | 'server' | 'arrow' | 'refresh'; className?: string }) {
  const paths: Record<typeof name, ReactNode> = {
    database: <><ellipse cx="12" cy="5" rx="8" ry="3" /><path d="M4 5v7c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12v7c0 1.7 3.6 3 8 3s8-1.3 8-3v-7" /></>,
    server: <><rect x="3" y="3" width="18" height="7" rx="2" /><rect x="3" y="14" width="18" height="7" rx="2" /><path d="M7 6.5h.01M7 17.5h.01M11 6.5h6M11 17.5h6" /></>,
    arrow: <path d="M7 17 17 7M7 7h10v10" />,
    refresh: <><path d="M20 7v5h-5M4 17v-5h5" /><path d="M6.1 7a7 7 0 0 1 11.6-1L20 9M4 15l2.3 3A7 7 0 0 0 17.9 17" /></>,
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
  return <span className={`status-badge status-${status}`}>{labels[status]}</span>
}

function HealthPanel({ health }: { health: ReturnType<typeof useHealth> }) {
  const [scan, setScan] = useState(0)
  const ready = health.api === 'connected' && health.database === 'connected'
  const pending = health.api === 'checking'

  return (
    <section className="tui-window system-panel health-window" aria-labelledby="system-title">
      <div className="window-bar">
        <h2 id="system-title">
          <TerminalPrompt command="healthcheck" startDelayMs={335} />
          <span className="sr-only">Состояние системы</span>
        </h2>
        <button type="button" className="refresh-button" onClick={() => { setScan(n => n + 1); void health.check() }} disabled={health.isChecking}>
          <Icon name="refresh" className={health.isChecking ? 'animate-spin' : ''} />
          {health.isChecking ? 'Проверяем…' : 'Проверить'}
        </button>
      </div>
      <p className="sr-only">Фактическая проверка соединения с API и PostgreSQL</p>
      <div className="status-grid" aria-live="polite" aria-atomic="true" aria-busy={health.isChecking}>
        {scan > 0 && <span key={scan} className="health-scan" aria-hidden="true" />}
        <div className="service-row reveal-1">
          <Icon name="server" className="service-icon" />
          <h3>Сервер API</h3><StatusBadge status={health.api} />
          <p>FastAPI / Python</p><code>GET /api/health</code>
        </div>
        <div className="service-row reveal-2">
          <Icon name="database" className="service-icon" />
          <h3>База данных</h3><StatusBadge status={health.database} />
          <p>PostgreSQL / Docker Volume</p><code>Проверка запросом SELECT 1</code>
        </div>
      </div>
      <div className="panel-footer reveal-3">
        <p className={ready ? 'summary ready' : 'summary'}>{pending ? 'Подключаемся к окружению' : ready ? 'Все компоненты доступны' : health.api === 'connected' ? 'Сервер доступен, PostgreSQL не отвечает' : 'Нет связи с сервером. Состояние БД неизвестно.'}</p>
        <p className="check-time">
          <span>Интервал: 15 сек</span>
          <span>{health.checkedAt ? `Проверено в ${health.checkedAt.toLocaleTimeString('ru-RU')}` : 'Ожидание первого ответа'}</span>
        </p>
      </div>
    </section>
  )
}

function App() {
  const health = useHealth()
  const { route, navigate, followLink } = useNavigation()
  const datasets = route.pathname.startsWith('/datasets')

  return (
    <NavigationContext.Provider value={navigate}>
      <div className="page-width" onClick={followLink}>
        <a className="skip-link" href="#main">Перейти к содержимому</a>
        <header>
          <div className="tui-bar site-header">
          <a className="brand" href="/" aria-label="AuVer — главная">
            AuVer<span className="brand-caption">audit &amp; version</span>
          </a>
          <nav className="nav-bar" aria-label="Основная навигация">
            <a href="/" aria-current={!datasets ? 'page' : undefined}>Обзор</a>
            <a href="/datasets" aria-current={datasets ? 'page' : undefined}>Наборы данных</a>
            <span className="nav-indicator" aria-hidden="true" />
          </nav>
          <a className="api-link" href={docsUrl} target="_blank" rel="noreferrer" aria-label="Документация API">
            API<Icon name="arrow" />
          </a>
          </div>
        </header>

        <main id="main" tabIndex={-1} className="workspace-view" key={route.pathname} data-direction={route.direction}>
          {datasets ? <Datasets pathname={route.pathname} /> : <>
            <section className="intro" aria-labelledby="hero-title">
              <div className="tui-window system-panel logo-window">
                <TerminalPrompt command="logo" startDelayMs={35} />
                <h1 id="hero-title" className="reveal-1"><img src="/lineage.svg" width="244" height="172" alt="AuVer" /></h1>
              </div>
              <div className="tui-window system-panel about-window">
                <TerminalPrompt command="about" startDelayMs={165} />
                <div className="about-copy">
                  <p className="reveal-1">Локальное версионирование наборов данных средствами PostgreSQL.</p>
                  <p className="reveal-2">Импорт CSV/JSON, редактирование таблиц и хранение версий методами Snapshot, Delta и Hybrid.</p>
                  <p className="reveal-3">Построчное сравнение версий, аудит целостности по SHA-256 и восстановление состояния.</p>
                  <a className="reveal-4" href="/datasets">Перейти к наборам данных →</a>
                </div>
              </div>
            </section>

            <HealthPanel health={health} />
          </>}
        </main>

        <footer>
          <div className="tui-bar site-footer">
          <p><strong>AuVer</strong> <span>/</span> Audit &amp; Version</p>
          <p>Курсовой проект <span>/</span> v0.11.0</p>
          </div>
        </footer>
      </div>
    </NavigationContext.Provider>
  )
}

export default App
