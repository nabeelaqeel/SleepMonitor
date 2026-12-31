export const DAY_READINGS_LIMIT = 2000;

export const INITIAL_DAY_SUMMARY = {
  dateKey: null,
  window: { from: null, to: null },
  stats: { critical: 0, important: 0, normal: 0, background: 0, total: 0 },
  vitals: {
    spo2: { min: null, avg: null, max: null },
    heartRate: { min: null, avg: null, max: null },
    hrv: { min: null, avg: null, max: null },
  },
  sessions: [],
  readings: [],
  truncated: false,
  totalReadings: 0,
  lastSyncedAt: null,
};

const TIER_KEYS = ['critical', 'important', 'normal', 'background'];
const METRIC_KEYS = ['spo2', 'heartRate', 'hrv'];
const round1 = (x) => Math.round(x * 10) / 10;

// Calendar day in device-local time; dateKey must not come from toISOString (UTC date).
export function localDayWindow(now) {
  const d = new Date(now);
  const midnight = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const pad = (n) => String(n).padStart(2, '0');
  return {
    dateKey: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
    fromIso: midnight.toISOString(),
    toIso: new Date(now).toISOString(),
  };
}

function mergeMetric(source) {
  const m = source && typeof source === 'object' ? source : {};
  return { min: m.min ?? null, avg: m.avg ?? null, max: m.max ?? null };
}

export function mergeDaySnapshot(prev, response, dateKey, now) {
  const body = response && typeof response === 'object' ? response : {};
  const windowIn = body.window && typeof body.window === 'object' ? body.window : {};
  const statsIn = body.stats && typeof body.stats === 'object' ? body.stats : {};
  const vitalsIn = body.vitals && typeof body.vitals === 'object' ? body.vitals : {};

  return {
    dateKey,
    window: { from: windowIn.from ?? null, to: windowIn.to ?? null },
    stats: {
      critical: statsIn.critical ?? 0,
      important: statsIn.important ?? 0,
      normal: statsIn.normal ?? 0,
      background: statsIn.background ?? 0,
      total: statsIn.total ?? 0,
    },
    vitals: {
      spo2: mergeMetric(vitalsIn.spo2),
      heartRate: mergeMetric(vitalsIn.heartRate),
      hrv: mergeMetric(vitalsIn.hrv),
    },
    sessions: Array.isArray(body.sessions) ? body.sessions : [],
    readings: Array.isArray(body.readings) ? body.readings : [],
    truncated: Boolean(body.truncated),
    totalReadings: body.totalReadings ?? 0,
    lastSyncedAt: now,
  };
}

function nextMetric(prev, value, n) {
  const min = prev && prev.min != null ? prev.min : null;
  const avg = prev && prev.avg != null ? prev.avg : null;
  const max = prev && prev.max != null ? prev.max : null;
  return {
    min: min === null ? value : Math.min(min, value),
    avg: avg === null || n === 0 ? round1(value) : round1((avg * n + value) / (n + 1)),
    max: max === null ? value : Math.max(max, value),
  };
}

export function applyLiveReading(summary, reading, receivedAt) {
  // Stats-only background payloads carry no seq and are never persisted, so they never count.
  if (!reading || reading.seq === undefined || reading.seq === null) return summary;
  const tierKey = typeof reading.tier === 'string' ? reading.tier.toLowerCase() : '';
  if (!TIER_KEYS.includes(tierKey)) return summary;

  const n = summary.stats.total;
  const vitals = { ...summary.vitals };
  for (const key of METRIC_KEYS) {
    const value = reading[key];
    if (value === null || value === undefined) continue;
    vitals[key] = nextMetric(summary.vitals[key], value, n);
  }

  const stats = {
    ...summary.stats,
    [tierKey]: (summary.stats[tierKey] || 0) + 1,
    total: n + 1,
  };

  const readings = summary.readings.length < DAY_READINGS_LIMIT
    ? [...summary.readings, {
        seq: reading.seq,
        sessionId: reading.sessionId ?? null,
        ts: new Date(reading.publishedAt ?? receivedAt).toISOString(),
        publishedAt: reading.publishedAt ?? null,
        tier: reading.tier,
        spo2: reading.spo2,
        heartRate: reading.heartRate,
        hrv: reading.hrv,
        motion: reading.motion ?? 0,
      }]
    : summary.readings;

  const totalReadings = summary.totalReadings + 1;
  return {
    ...summary,
    stats,
    vitals,
    readings,
    totalReadings,
    truncated: Boolean(summary.truncated) || totalReadings > readings.length,
  };
}
