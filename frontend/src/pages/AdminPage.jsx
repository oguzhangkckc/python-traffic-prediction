/* eslint-disable react/prop-types */
import { useState, useEffect, useCallback } from 'react'
import { adminListTables, adminGetTable } from '../api'
import CalendarOverrides from '../components/CalendarOverrides'

const PAGE_SIZE_OPTIONS = [25, 50, 100, 200]
const CALENDAR_VIEW = '__calendar_overrides__'

function formatCell(val) {
  if (val === null || val === undefined) return <span className="admin-null">NULL</span>
  if (typeof val === 'boolean') return <span className={`admin-bool ${val ? 'true' : 'false'}`}>{val ? 'true' : 'false'}</span>
  if (typeof val === 'object') {
    const str = JSON.stringify(val)
    return <span className="admin-json" title={str}>{str.length > 60 ? str.slice(0, 60) + '…' : str}</span>
  }
  const str = String(val)
  if (str.length > 80) return <span title={str}>{str.slice(0, 80)}…</span>
  return str
}

function Pagination({ page, pages, total, pageSize, onPage, onPageSize }) {
  const start = total === 0 ? 0 : (page - 1) * pageSize + 1
  const end   = Math.min(page * pageSize, total)

  const visiblePages = () => {
    const delta = 2
    const range = []
    for (let i = Math.max(1, page - delta); i <= Math.min(pages, page + delta); i++) range.push(i)
    if (range[0] > 1) { range.unshift('…'); range.unshift(1) }
    if (range[range.length - 1] < pages) { range.push('…'); range.push(pages) }
    return range
  }

  return (
    <div className="admin-pagination">
      <div className="admin-pagination-info">
        {total === 0 ? 'Sonuç yok' : `${start}–${end} / ${total.toLocaleString()} satır`}
      </div>

      <div className="admin-pagination-controls">
        <select className="admin-page-size" value={pageSize} onChange={e => onPageSize(Number(e.target.value))}>
          {PAGE_SIZE_OPTIONS.map(n => <option key={n} value={n}>{n} / sayfa</option>)}
        </select>

        <button className="admin-page-btn" onClick={() => onPage(1)}      disabled={page === 1}>«</button>
        <button className="admin-page-btn" onClick={() => onPage(page - 1)} disabled={page === 1}>‹</button>

        {visiblePages().map((p, i) =>
          p === '…'
            ? <span key={`ellipsis-${i}`} className="admin-page-ellipsis">…</span>
            : <button
                key={p}
                className={`admin-page-btn ${p === page ? 'active' : ''}`}
                onClick={() => onPage(p)}
              >{p}</button>
        )}

        <button className="admin-page-btn" onClick={() => onPage(page + 1)} disabled={page === pages}>›</button>
        <button className="admin-page-btn" onClick={() => onPage(pages)}    disabled={page === pages}>»</button>
      </div>
    </div>
  )
}

export default function AdminPage({ onLogout }) {
  const [tables, setTables]       = useState([])
  const [selected, setSelected]   = useState(null)
  const [data, setData]           = useState(null)
  const [pageSize, setPageSize]   = useState(50)
  const [sortCol, setSortCol]     = useState(null)
  const [sortDir, setSortDir]     = useState('desc')
  const [loading, setLoading]     = useState(false)
  const [tableLoading, setTableLoading] = useState(true)
  const [error, setError]         = useState('')

  const handleLogout = useCallback(() => {
    localStorage.removeItem('admin_token')
    onLogout()
  }, [onLogout])

  useEffect(() => {
    adminListTables()
      .then(setTables)
      .catch(err => {
        if (err.status === 401) handleLogout()
        else setError(err.message)
      })
      .finally(() => setTableLoading(false))
  }, [handleLogout])

  const loadTable = useCallback(async (name, pg, ps, sc, sd) => {
    setLoading(true)
    setError('')
    try {
      const result = await adminGetTable(name, { page: pg, pageSize: ps, sortCol: sc, sortDir: sd })
      setData(result)
    } catch (err) {
      if (err.status === 401) handleLogout()
      else setError(err.message)
    } finally {
      setLoading(false)
    }
  }, [handleLogout])

  function selectTable(name) {
    setSelected(name)
    setSortCol(null)
    setSortDir('desc')
    setData(null)
    loadTable(name, 1, pageSize, null, 'desc')
  }

  function selectCalendar() {
    setSelected(CALENDAR_VIEW)
    setData(null)
    setError('')
  }

  function handleSort(col) {
    const nextDir = sortCol === col && sortDir === 'desc' ? 'asc' : 'desc'
    setSortCol(col)
    setSortDir(nextDir)
    loadTable(selected, 1, pageSize, col, nextDir)
  }

  function handlePage(pg) {
    loadTable(selected, pg, pageSize, sortCol, sortDir)
  }

  function handlePageSize(ps) {
    setPageSize(ps)
    loadTable(selected, 1, ps, sortCol, sortDir)
  }

  const selectedMeta = tables.find(t => t.name === selected)
  const isCalendar = selected === CALENDAR_VIEW

  return (
    <div className="admin-layout">
      {/* ── Sidebar ── */}
      <aside className="admin-sidebar">
        <div className="admin-sidebar-header">
          <span className="admin-sidebar-title">Tablolar</span>
        </div>

        {tableLoading ? (
          <div className="admin-sidebar-loading">Yükleniyor…</div>
        ) : (
          <ul className="admin-table-list">
            {tables.map(t => (
              <li
                key={t.name}
                className={`admin-table-item ${selected === t.name ? 'active' : ''}`}
                onClick={() => selectTable(t.name)}
              >
                <span className="admin-table-item-name">{t.display_name}</span>
                <span className="admin-table-item-count">
                  {t.row_count != null ? t.row_count.toLocaleString() : '—'}
                </span>
              </li>
            ))}
          </ul>
        )}

        <div className="admin-sidebar-header">
          <span className="admin-sidebar-title">Ayarlar</span>
        </div>
        <ul className="admin-table-list">
          <li
            className={`admin-table-item ${isCalendar ? 'active' : ''}`}
            onClick={selectCalendar}
          >
            <span className="admin-table-item-name">Takvim istisnaları</span>
          </li>
        </ul>
      </aside>

      {/* ── Main content ── */}
      <div className="admin-content">
        {/* Content header */}
        <div className="admin-content-header">
          <div className="admin-content-title">
            {isCalendar ? (
              <>
                <span className="admin-table-name">Takvim istisnaları</span>
                <span className="admin-table-tech-name">calendar_overrides</span>
              </>
            ) : selected ? (
              <>
                <span className="admin-table-name">{selectedMeta?.display_name || selected}</span>
                <span className="admin-table-tech-name">{selected}</span>
              </>
            ) : (
              <span className="admin-placeholder-title">Bir tablo seçin</span>
            )}
          </div>
          <div className="admin-content-actions">
            {data && (
              <span className="admin-sort-info">
                {sortCol ? `${sortCol} ${sortDir === 'desc' ? '↓' : '↑'}` : ''}
              </span>
            )}
          </div>
        </div>

        {/* Error */}
        {error && <div className="admin-error" style={{ margin: '16px' }}>{error}</div>}

        {/* No selection */}
        {!selected && !error && (
          <div className="admin-empty-state">
            <div className="admin-empty-icon">🗄️</div>
            <div>Sol menüden bir tablo seçin</div>
          </div>
        )}

        {isCalendar && <CalendarOverrides onUnauthorized={handleLogout} />}

        {/* Loading skeleton */}
        {loading && (
          <div className="admin-table-loading">
            <div className="admin-spinner" />
            <span>Veriler yükleniyor…</span>
          </div>
        )}

        {/* Table */}
        {!loading && data && (
          <>
            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    {data.columns.map(col => (
                      <th
                        key={col}
                        className={`admin-th ${sortCol === col ? 'sorted' : ''}`}
                        onClick={() => handleSort(col)}
                      >
                        <span>{col}</span>
                        <span className="admin-sort-arrow">
                          {sortCol === col ? (sortDir === 'desc' ? ' ↓' : ' ↑') : ' ↕'}
                        </span>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {data.rows.length === 0 ? (
                    <tr>
                      <td colSpan={data.columns.length} className="admin-td admin-no-rows">
                        Bu tabloda veri yok
                      </td>
                    </tr>
                  ) : (
                    data.rows.map((row, ri) => (
                      <tr key={ri} className="admin-tr">
                        {data.columns.map(col => (
                          <td key={col} className="admin-td">
                            {formatCell(row[col])}
                          </td>
                        ))}
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>

            <Pagination
              page={data.page}
              pages={data.pages}
              total={data.total}
              pageSize={data.page_size}
              onPage={handlePage}
              onPageSize={handlePageSize}
            />
          </>
        )}
      </div>
    </div>
  )
}
