/* eslint-disable react/prop-types */
import { useState, useEffect, useCallback } from 'react'
import {
  adminListCalendarOverrides,
  adminSaveCalendarOverride,
  adminDeleteCalendarOverride,
} from '../api'

const KIND_LABELS = {
  holiday: 'Tatil (tam gün)',
  half_day: 'Yarım gün',
  workday: 'İş günü',
}

const EMPTY_FORM = { date: '', kind: 'holiday', note: '' }

export default function CalendarOverrides({ onUnauthorized }) {
  const [rows, setRows]       = useState([])
  const [form, setForm]       = useState(EMPTY_FORM)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving]   = useState(false)
  const [error, setError]     = useState('')

  const handleError = useCallback(err => {
    if (err.status === 401) onUnauthorized()
    else setError(err.message)
  }, [onUnauthorized])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      setRows(await adminListCalendarOverrides())
    } catch (err) {
      handleError(err)
    } finally {
      setLoading(false)
    }
  }, [handleError])

  useEffect(() => { load() }, [load])

  async function handleSubmit(e) {
    e.preventDefault()
    setSaving(true)
    setError('')
    try {
      await adminSaveCalendarOverride(form)
      setForm(EMPTY_FORM)
      await load()
    } catch (err) {
      handleError(err)
    } finally {
      setSaving(false)
    }
  }

  async function handleDelete(date) {
    if (!window.confirm(`${date} istisnası silinsin mi?`)) return
    setError('')
    try {
      await adminDeleteCalendarOverride(date)
      await load()
    } catch (err) {
      handleError(err)
    }
  }

  return (
    <div className="admin-calendar">
      <p className="admin-calendar-help">
        Tatiller holidays paketinden otomatik gelir. Paketin bilmediği köprü/idari izin günlerini
        ya da yanlış tahmin ettiği bayram günlerini buradan düzeltin. Aynı tarihe tekrar kayıt
        girmek mevcut istisnayı günceller. Değişiklik API&apos;de hemen, worker&apos;da en geç bir saat içinde geçerli olur.
      </p>

      <form className="admin-calendar-form" onSubmit={handleSubmit}>
        <div className="admin-field">
          <label className="admin-label" htmlFor="co-date">Tarih</label>
          <input
            id="co-date"
            className="admin-input"
            type="date"
            value={form.date}
            onChange={e => setForm({ ...form, date: e.target.value })}
            required
          />
        </div>
        <div className="admin-field">
          <label className="admin-label" htmlFor="co-kind">Tür</label>
          <select
            id="co-kind"
            className="admin-input"
            value={form.kind}
            onChange={e => setForm({ ...form, kind: e.target.value })}
          >
            {Object.entries(KIND_LABELS).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
          </select>
        </div>
        <div className="admin-field admin-calendar-note">
          <label className="admin-label" htmlFor="co-note">Not</label>
          <input
            id="co-note"
            className="admin-input"
            type="text"
            maxLength={500}
            placeholder="ör. Yılbaşı köprü izni"
            value={form.note}
            onChange={e => setForm({ ...form, note: e.target.value })}
          />
        </div>
        <button className="btn-primary" type="submit" disabled={saving || !form.date}>
          {saving ? 'Kaydediliyor…' : 'Kaydet'}
        </button>
      </form>

      {error && <div className="admin-error">{error}</div>}

      <div className="admin-table-wrap">
        <table className="admin-table">
          <thead>
            <tr>
              <th className="admin-th">Tarih</th>
              <th className="admin-th">Tür</th>
              <th className="admin-th">Not</th>
              <th className="admin-th">Paketin dediği</th>
              <th className="admin-th">Eklenme</th>
              <th className="admin-th" />
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr><td colSpan={6} className="admin-td admin-no-rows">Yükleniyor…</td></tr>
            ) : rows.length === 0 ? (
              <tr><td colSpan={6} className="admin-td admin-no-rows">İstisna yok — takvim tamamen paketten geliyor</td></tr>
            ) : rows.map(row => (
              <tr key={row.date} className="admin-tr">
                <td className="admin-td">{row.date}</td>
                <td className="admin-td">{KIND_LABELS[row.kind] || row.kind}</td>
                <td className="admin-td">{row.note || <span className="admin-null">—</span>}</td>
                <td className="admin-td">{row.package_name || <span className="admin-null">normal gün</span>}</td>
                <td className="admin-td">{row.created_at ? new Date(row.created_at).toLocaleString('tr-TR') : ''}</td>
                <td className="admin-td">
                  <button className="admin-page-btn" type="button" onClick={() => handleDelete(row.date)}>Sil</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
