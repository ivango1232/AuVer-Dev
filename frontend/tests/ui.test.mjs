import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const server = await createServer({
  server: { middlewareMode: true, hmr: false, watch: null },
  appType: 'custom',
  optimizeDeps: { noDiscovery: true, include: [] },
})
after(() => server.close())
const load = name => server.ssrLoadModule('/src/' + name + '.tsx')
const { default: History, historyLink, historyPageNumber, DeltaSummary } = await load('VersionHistory')
const { default: Actions, restoreNotice } = await load('SnapshotActions')
const { validCheck } = await load('VersionIntegrity')
const { VersionForm } = await load('Datasets')
const { Pending, request } = await load('datasetApi')
const render = (component, props) => renderToStaticMarkup(createElement(component, props))
const version = {
  id: 'v', dataset_id: 'd', version_number: 2, parent_version_number: 1,
  message: '<b>Текст</b>', created_at: '2026-01-01T00:00:00Z', row_count: 7,
  versioning_method: 'hybrid', storage_method: 'delta', stored_records: 1,
  checksum_sha256: 'a'.repeat(64), is_latest: true,
}
const check = {
  version_id: version.id, version_number: 2, storage_method: 'delta', status: 'verified',
  expected_row_count: 7, actual_row_count: 7, stored_checksum_sha256: version.checksum_sha256,
  computed_checksum_sha256: version.checksum_sha256, checked_at: version.created_at,
  checksum_matches: true, row_count_matches: true,
}

test('history pagination and bounds', () => {
  for (const q of ['', '?page=-1', '?page=0.1', '?page=2147483648']) assert.equal(historyPageNumber(q), 1)
  assert.equal(historyPageNumber('?page=3'), 3)
  assert.equal(historyLink('d', 1), '/datasets/d/versions')
  assert.equal(historyLink('d', 3), '/datasets/d/versions?page=3')
})

test('empty history and missing page', () => {
  const history = { page: 1, total: 0, page_size: 10, items: [] }
  assert.match(render(History, { id: 'd', history }), /нет сохранённых версий/)
  assert.match(render(History, { id: 'd', history: { ...history, total: 1, page: 2 } }), /К началу истории/)
})

test('history escapes text, shows hybrid storage, checksum and return page', () => {
  const html = render(History, { id: 'd', history: { page: 2, page_size: 10, total: 11, items: [version] } })
  for (const s of ['&lt;b&gt;Текст&lt;/b&gt;', 'Hybrid', 'Delta', 'aaaaaaaaaaaa', '/versions/v?page=2'])
    assert.ok(html.includes(s), s)
  assert.ok(!html.includes(version.message))
})

test('delta counters include moved rows when present', () => {
  const stats = { records: 3, added: 1, deleted: 1, updated: 1, moved: 0 }
  assert.doesNotMatch(render(DeltaSummary, { stats }), /Перемещено/)
  assert.match(render(DeltaSummary, { stats: { ...stats, moved: 1 } }), /Перемещено: 1/)
})

test('first version requires a snapshot or hybrid, later delta is enabled', () => {
  const form = n => render(VersionForm, { number: n, count: 7, busy: false })
  const delta = /<input(?=[^>]*value="delta")[^>]*disabled/
  assert.match(form(1), delta)
  assert.doesNotMatch(form(2), delta)
  assert.doesNotMatch(form(1), /<input(?=[^>]*value="hybrid")[^>]*disabled/)
})

test('restore confirmation warns about unsaved edits', () => {
  const dialog = render(Actions, { version, name: 'd', revision: 'r' })
  assert.match(dialog, /<dialog/)
  assert.match(dialog, /будут потеряны/)
  assert.match(dialog, /Отмена/)
})

test('disabled storage does not break restore or page rendering', t => {
  if ('sessionStorage' in globalThis) {
    t.mock.getter(globalThis, 'sessionStorage', () => { throw new Error('Storage disabled') })
  }
  assert.doesNotThrow(() => restoreNotice('d', 'done'))
  assert.equal(restoreNotice('d'), null)
  assert.doesNotThrow(() => restoreNotice('d', null))
})

test('integrity rejects inconsistent success and wrong version', () => {
  assert.ok(validCheck(version, check))
  for (const change of [{ version_id: 'other' }, { version_number: 1 }, { computed_checksum_sha256: 'b'.repeat(64) },
    { actual_row_count: 8 }, { checked_at: 'bad' }, { checksum_matches: false }, { status: 'mismatch' }])
    assert.equal(validCheck(version, { ...check, ...change }), false)
})

test('integrity distinguishes mismatch and unavailable', () => {
  assert.ok(validCheck(version, { ...check, status: 'mismatch', actual_row_count: 6, row_count_matches: false }))
  assert.ok(validCheck(version, { ...check, status: 'unavailable', computed_checksum_sha256: null,
    actual_row_count: null, checksum_matches: null, row_count_matches: null }))
})

test('loading and retry state escape error text', () => {
  assert.match(render(Pending, {}), /role="status"/)
  const html = render(Pending, { error: '<b>Ошибка</b>' })
  assert.match(html, /Повторить/)
  assert.match(html, /&lt;b&gt;Ошибка/)
})

test('API handles network errors, oversized uploads and non-JSON responses', async t => {
  const f = t.mock.method(globalThis, 'fetch', async () => { throw new Error('offline') })
  await assert.rejects(request(''), /Нет связи/)
  f.mock.mockImplementation(async () => new Response('error', { status: 413 }))
  await assert.rejects(request(''), /слишком большой/)
  f.mock.mockImplementation(async () => new Response('error', { status: 502 }))
  await assert.rejects(request(''), /Сервер недоступен/)
})
