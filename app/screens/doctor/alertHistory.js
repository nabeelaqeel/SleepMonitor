// Merging the persisted alert history (GET /alerts) into the live eventLog —
// pure functions so the dedupe stays unit-checkable outside React Native.
// GET /alerts ts is ISO-8601 UTC; live rows display the payload's UTC
// 'HH:MM AM/PM' stamp — history rows are formatted the same way so both
// sources read alike.
export function alertTimeLabel(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  const h24 = d.getUTCHours();
  const h = String(h24 % 12 || 12).padStart(2, '0');
  return `${h}:${String(d.getUTCMinutes()).padStart(2, '0')} ${h24 >= 12 ? 'PM' : 'AM'}`;
}

// Live and persisted copies of the same alert dedupe on
// (patient, severity, publish second, spo2, hr) — patient-scoped so two
// streams cannot suppress each other's coincident alert. Live rows carry the
// publish epoch (tsMs, what the DB stores as readings.published_at); history
// rows get theirs from the endpoint's ts. Live entries win: they are fresher.
const secondBucket = ms => Math.floor(ms / 1000);

export function dedupeKey({ tier, tsMs, spo2, hr, patientId }) {
  return `${patientId || ''}|${tier}|${Number.isFinite(tsMs) ? secondBucket(tsMs) : ''}|${spo2}|${hr}`;
}

// Newest first across both sources; a live row without a publish stamp
// counts as freshest (it was just received).
export const msOf = e => (Number.isFinite(e.tsMs) ? e.tsMs : Date.now());

/** Resolves the display name for a live or persisted alert row. */
export function eventPatientLabel(event, roster = []) {
  if (event.patientName) return event.patientName;
  const byId = event.patientId && roster.find(p => p.id === event.patientId);
  if (byId) return byId.name;
  const byDevice = event.deviceId
    && roster.find(p => (p.devices || []).some(d => d.device_id === event.deviceId));
  if (byDevice) return byDevice.name;
  if (event.deviceId) return event.deviceId;
  if (event.patientId) return `Patient …${event.patientId.slice(-4)}`;
  return 'Unknown patient';
}

/** Maps one GET /alerts row into an EventLog-compatible entry. */
export function mapHistoryRow(row, roster) {
  const rosterName = row.patient_id
    ? roster.find(p => p.id === row.patient_id)?.name
    : null;
  return {
    id:       `hist-${row.alert_id}`,
    tier:     row.severity,
    time:     alertTimeLabel(row.ts),
    spo2:     row.spo2 ?? '—',
    hr:       row.heart_rate ?? '—',
    duration: '—',
    // severity ↔ topic is a fixed pipeline mapping (patient/<id>/sleep/<tier key>).
    topic:    row.patient_id
      ? `patient/${row.patient_id}/sleep/${row.severity === 'Critical' ? 'critical' : 'important'}`
      : (row.severity === 'Critical' ? 'sleep/critical' : 'sleep/important'),
    // No alert reason in the history payload — the patient chip carries the name instead.
    reason:   '—',
    patientId:   row.patient_id ?? null,
    patientName: row.patient_name || rosterName || null,
    deviceId:    null,
    tsMs:     Date.parse(row.ts),
  };
}

/** Live eventLog + history rows → one newest-first list; live entries win on
 *  a dedupe collision. A null/failed history keeps the live log untouched. */
export function mergeAlerts(eventLog, history, roster) {
  if (!history) return eventLog;
  const liveKeys = new Set(eventLog.map(dedupeKey));
  const historyEntries = history
    .filter(row => !liveKeys.has(dedupeKey({
      tier:      row.severity,
      tsMs:      Date.parse(row.ts),
      spo2:      row.spo2,
      hr:        row.heart_rate,
      patientId: row.patient_id,
    })))
    .map(row => mapHistoryRow(row, roster));
  return [...eventLog, ...historyEntries].sort((a, b) => msOf(b) - msOf(a));
}
