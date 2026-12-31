import * as Print from 'expo-print';
import * as Sharing from 'expo-sharing';
import { DISCLAIMER, SLEEP_REPORT_TEXT, TIER_LONG_LABELS } from '../config/displayText';
import { pdfBaseName } from './saveToDevice';

// Single builder for the patient day report and the doctor's live-session copy;
// callers choose delivery (share or silent download via saveToDevice). The
// doctor's copy names the patient and carries no `vitals` — they are derived
// from `readings` so both paths render the same min/avg/max cards.

const TIERS = [
  { key: 'critical',   label: TIER_LONG_LABELS.Critical,   color: '#dc2626', cardClass: 'color-critical',   unit: 'Events' },
  { key: 'important',  label: TIER_LONG_LABELS.Important,  color: '#d97706', cardClass: 'color-important',  unit: 'Events' },
  { key: 'normal',     label: TIER_LONG_LABELS.Normal,     color: '#16a34a', cardClass: 'color-normal',     unit: 'Readings' },
  { key: 'background', label: TIER_LONG_LABELS.Background, color: '#6b7280', cardClass: 'color-gray',       unit: 'Readings' },
];

function escapeHtml(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
}

// Accepts an ISO string (server rows) or epoch-ms (doctor live rows).
function formatTime(ts) {
  if (ts === null || ts === undefined) return '--:-- --';
  const date = new Date(ts);
  return Number.isNaN(date.getTime())
    ? '--:-- --'
    : date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function rowDisplayTime(row) {
  return row.time ?? formatTime(row.ts);
}

// Doctor path passes no vitals — derive { min, avg, max } from finite reading values.
function vitalsFromReadings(readings, key) {
  const values = readings
    .map(row => row?.[key])
    .filter(value => typeof value === 'number' && Number.isFinite(value));
  if (values.length === 0) return { min: null, avg: null, max: null };
  const sum = values.reduce((a, b) => a + b, 0);
  return {
    min: values.reduce((a, b) => (b < a ? b : a)),
    avg: Math.round((sum / values.length) * 10) / 10,
    max: values.reduce((a, b) => (b > a ? b : a)),
  };
}

function rangeText(metric, unit) {
  const m = metric || {};
  const parts = [m.min, m.avg, m.max]
    .map(value => (typeof value === 'number' && Number.isFinite(value) ? String(value) : '--'));
  return parts.every(part => part === '--') ? '--' : `${parts.join(' / ')} ${unit}`;
}

function cellText(value, unit = '') {
  return typeof value === 'number' && Number.isFinite(value) ? `${value}${unit}` : '--';
}

function spo2Color(spo2) {
  if (typeof spo2 !== 'number' || !Number.isFinite(spo2)) return '#6b7280';
  return spo2 < 90 ? '#dc2626' : spo2 < 95 ? '#d97706' : '#16a34a';
}

function tierColor(tier) {
  if (tier === 'Critical') return '#dc2626';
  if (tier === 'Important') return '#d97706';
  if (tier === 'Normal') return '#16a34a';
  return '#6b7280';
}

export async function buildSleepReportPdf({
  scopeLabel,
  windowLabel,
  stats,
  vitals,
  sessions,
  readings,
  truncated,
  totalReadings,
  currentData,
  patientName,
  patientId,
  measuredOnly = true,
}) {
  const T = SLEEP_REPORT_TEXT;
  const now = new Date().toLocaleString();
  const s = stats || {};
  const count = key => (Number.isFinite(s[key]) ? s[key] : 0);
  const reportedTotal = Number.isFinite(totalReadings) ? totalReadings : 0;
  const effectiveTotal = Number.isFinite(s.total) ? s.total : reportedTotal;
  const total = effectiveTotal || 1; // 0-row windows must not divide by zero
  const rows = Array.isArray(readings) ? readings : [];
  const sessionRows = Array.isArray(sessions) ? sessions : [];
  const metrics = vitals || {
    spo2:      vitalsFromReadings(rows, 'spo2'),
    heartRate: vitalsFromReadings(rows, 'heartRate'),
    hrv:       vitalsFromReadings(rows, 'hrv'),
  };

  // Shown next to the timestamp when the caller passes a patient (doctor copy).
  const patientLine = patientName
    ? ` &nbsp;·&nbsp; ${escapeHtml(patientName)}${patientId ? ` (${escapeHtml(patientId)})` : ''}`
    : '';
  const topicPatient = escapeHtml(patientId || '{patient_uuid}');
  const scope = escapeHtml(scopeLabel || '');
  const windowPart = windowLabel ? ` · ${escapeHtml(windowLabel)}` : '';

  const tierCardsHtml = TIERS.map(tier => `
  <div class="card">
    <div class="card-label">${tier.label} ${tier.unit}</div>
    <div class="card-value ${tier.cardClass}">${count(tier.key)}</div>
  </div>`).join('');

  const metricCardsHtml = `
  <div class="card">
    <div class="card-label">SpO2 Min / Avg / Max</div>
    <div class="card-value color-indigo" style="font-size:16px">${rangeText(metrics.spo2, '%')}</div>
  </div>
  <div class="card">
    <div class="card-label">Heart Rate Min / Avg / Max</div>
    <div class="card-value color-indigo" style="font-size:16px">${rangeText(metrics.heartRate, 'bpm')}</div>
  </div>
  <div class="card">
    <div class="card-label">HRV Min / Avg / Max</div>
    <div class="card-value color-indigo" style="font-size:16px">${rangeText(metrics.hrv, 'ms')}</div>
  </div>`;

  const currentTier = currentData?.tier || '';
  const currentTierLabel = TIER_LONG_LABELS[currentTier] || currentTier || '--';
  const currentTierBadge = currentTier === 'Critical' ? 'badge-critical'
    : currentTier === 'Important' ? 'badge-important'
    : currentTier === 'Normal' ? 'badge-normal'
    : 'badge-muted';

  const tierBarsHtml = TIERS.map(tier => {
    const value = count(tier.key);
    const pct = Math.round((value / total) * 100);
    return `
<div class="bar-row">
  <div class="bar-label"><span style="color:${tier.color};font-weight:600">${tier.label}</span><span>${value} readings (${pct}%)</span></div>
  <div class="bar-track"><div class="bar-fill" style="width:${Math.max(pct, 1)}%;background:${tier.color}"></div></div>
</div>`;
  }).join('');

  const sessionTableHtml = sessionRows.length > 0 ? `
<h2>${T.sessionsHeading}</h2>
<table>
  <tr><th>Session</th><th>Started</th><th>Ended</th><th>Readings</th></tr>
  ${sessionRows.map((session, i) => `
  <tr${i % 2 === 1 ? ' style="background:#f9f9f9"' : ''}>
    <td>${escapeHtml(session.sessionId || '--')}</td>
    <td>${session.startedAt ? formatTime(session.startedAt) : '--'}</td>
    <td>${session.endedAt ? formatTime(session.endedAt) : '--'}</td>
    <td>${Number.isFinite(session.readings) ? session.readings : 0}</td>
  </tr>`).join('')}
</table>` : '';

  const readingRowsHtml = rows.map((row, i) => `
  <tr style="background:${i % 2 === 0 ? '#f9f9f9' : '#fff'}">
    <td>${escapeHtml(rowDisplayTime(row))}</td>
    <td style="color:${spo2Color(row.spo2)};font-weight:600">${cellText(row.spo2, '%')}</td>
    <td>${cellText(row.heartRate, ' bpm')}</td>
    <td>${cellText(row.hrv)}</td>
    <td style="color:${tierColor(row.tier)}">${escapeHtml(TIER_LONG_LABELS[row.tier] || row.tier || '--')}</td>
  </tr>`).join('');

  const truncationNote = truncated
    ? (measuredOnly ? T.truncationNote : T.liveTruncationNote)(rows.length, reportedTotal || effectiveTotal)
    : '';

  const readingsHtml = `
<h2>${T.readingsHeading}</h2>
${rows.length > 0
  ? `${truncated ? `<p class="note">${truncationNote}</p>` : ''}
<table>
  <tr><th>Time</th><th>SpO2</th><th>Heart Rate</th><th>HRV</th><th>Tier</th></tr>
  ${readingRowsHtml}
</table>`
  : `<p class="note">${T.emptyReadings}</p>`}`;

  const html = `
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8"/>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: -apple-system, Helvetica, Arial, sans-serif; color: #1a1a2e; padding: 40px; }
  h1 { font-size: 26px; color: #1a1a2e; margin-bottom: 4px; }
  .subtitle { font-size: 13px; color: #666; margin-bottom: 30px; }
  .badge { display: inline-block; padding: 3px 10px; border-radius: 12px; font-size: 11px; font-weight: 600; }
  .badge-critical { background: #fee2e2; color: #dc2626; }
  .badge-important { background: #fef3c7; color: #d97706; }
  .badge-normal { background: #dcfce7; color: #16a34a; }
  .badge-muted { background: #f3f4f6; color: #6b7280; }
  h2 { font-size: 13px; color: #666; text-transform: uppercase; letter-spacing: 0.5px; margin: 24px 0 10px; }
  .grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }
  .card { border: 1px solid #e5e7eb; border-radius: 10px; padding: 14px; }
  .card-label { font-size: 11px; color: #888; margin-bottom: 5px; }
  .card-value { font-size: 22px; font-weight: 700; }
  .color-critical { color: #dc2626; }
  .color-important { color: #d97706; }
  .color-normal { color: #16a34a; }
  .color-indigo { color: #4f46e5; }
  .color-gray { color: #6b7280; }
  .bar-row { margin-bottom: 10px; }
  .bar-label { display: flex; justify-content: space-between; font-size: 12px; margin-bottom: 4px; }
  .bar-track { height: 8px; background: #f3f4f6; border-radius: 4px; overflow: hidden; }
  .bar-fill { height: 100%; border-radius: 4px; }
  table { width: 100%; border-collapse: collapse; font-size: 12px; margin-top: 6px; }
  th { background: #f3f4f6; padding: 8px 10px; text-align: left; font-size: 11px; color: #555; text-transform: uppercase; letter-spacing: 0.3px; }
  td { padding: 8px 10px; border-bottom: 1px solid #f3f4f6; }
  .note { font-size: 11px; color: #666; margin-top: 6px; }
  .footer { margin-top: 40px; font-size: 11px; color: #aaa; text-align: center; }
</style>
</head>
<body>

<h1>${T.title}</h1>
<p class="subtitle">Generated: ${now} · ${scope}${windowPart} · ${effectiveTotal} total readings${patientLine}</p>

<h2>Summary</h2>
<div class="grid">
${tierCardsHtml}
${metricCardsHtml}
  <div class="card">
    <div class="card-label">Current Tier</div>
    <div class="card-value" style="font-size:16px">
      <span class="badge ${currentTierBadge}">${escapeHtml(currentTierLabel)}</span>
    </div>
  </div>
</div>

<h2>Tier Distribution</h2>
${tierBarsHtml}

${sessionTableHtml}

<h2>${T.qosHeading}</h2>
<table>
  <tr><th>Topic</th><th>QoS Level</th><th>Messages</th></tr>
  <tr><td>patient/${topicPatient}/sleep/critical</td><td>QoS 2 — Exactly once</td><td>${count('critical')}</td></tr>
  <tr style="background:#f9f9f9"><td>patient/${topicPatient}/sleep/important</td><td>QoS 1 — At least once</td><td>${count('important')}</td></tr>
  <tr><td>patient/${topicPatient}/sleep/normal</td><td>QoS 0 — Best effort</td><td>${count('normal')}</td></tr>
  <tr style="background:#f9f9f9"><td>patient/${topicPatient}/sleep/background</td><td>QoS 0 — Best effort</td><td>${count('background')}</td></tr>
</table>
<p class="note">${measuredOnly ? T.sleepOnlyNote : T.liveStatsNote}</p>

${readingsHtml}

<div class="footer">${DISCLAIMER.footer}<br/>Sleep Monitor · Auto-generated report</div>
</body>
</html>`;

  const { uri } = await Print.printToFileAsync({ html, base64: false });
  return { uri, name: pdfBaseName('SleepReport') };
}

export async function exportSleepReport(args) {
  const { uri } = await buildSleepReportPdf(args);
  await shareSleepReport(uri);
}

export async function shareSleepReport(uri) {
  await Sharing.shareAsync(uri, {
    mimeType: 'application/pdf',
    dialogTitle: 'Share Sleep Report',
    UTI: 'com.adobe.pdf',
  });
}
