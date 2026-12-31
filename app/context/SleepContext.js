import { createContext, useContext, useState, useEffect, useRef, useMemo, useCallback } from 'react';
import { AppState } from 'react-native';
import { connectMQTT, disconnectMQTT, publish, setTopics as setMqttTopics } from '../services/mqttService';
import { fetchPatients, fetchLatestReadings, fetchDaySummary } from '../auth/apiAuth';
import { INITIAL_DAY_SUMMARY, applyLiveReading, localDayWindow, mergeDaySnapshot } from './daySummary';

const SleepContext = createContext(null);

// Monotonic clock for RTT measurement — immune to wall-clock/NTP steps.
const nowMs = () =>
  (typeof performance !== 'undefined' && performance.now)
    ? performance.now()
    : Date.now();

const PING_INTERVAL_MS  = 1000;   // one ping per tick, cycling QoS 2 → 1 → 0
const PING_TIMEOUT_MS   = 5000;   // drop a ping that never returns (memory guard)
const SAMPLE_TTL_MS     = 15000;  // forget completed samples older than this → "—"
const MAX_SAMPLES       = 21;     // hard cap per QoS window
const QoS_CYCLE         = [2, 1, 0];
const TIER_KEYS         = ['critical', 'important', 'normal', 'background'];
const DAY_REFRESH_MS    = 10000;  // server truth refresh cadence for the day summary

const ADMIN_SUBSCRIPTION_TOPICS = [
  'patient/+/sleep/#',
  'patient/+/session/#',
  'patient/+/recommendation',
];

const NAMESPACED_TOPIC_RE = /^patient\/([^/]+)\/(sleep|session|qos)\/([^/]+)$/;
const RECOMMENDATION_TOPIC_RE = /^patient\/([^/]+)\/recommendation$/;

function invalidPatientSegment(id) {
  return !id || id === '+' || id === '#';
}

export function parseTopic(topic) {
  if (typeof topic !== 'string' || topic.length === 0) return null;

  const match = NAMESPACED_TOPIC_RE.exec(topic);
  if (match) {
    const patientId = match[1].toLowerCase();
    if (invalidPatientSegment(patientId)) return null;
    const kind = match[2];
    const leaf = match[3];
    if (kind === 'sleep') {
      if (!TIER_KEYS.includes(leaf)) return null;
      return { patientId, kind, tier: leaf, leaf };
    }
    if (kind === 'session') {
      return leaf === 'start' || leaf === 'end' ? { patientId, kind, leaf } : null;
    }
    if (kind === 'qos') {
      return leaf === 'ping' || leaf === 'pong' ? { patientId, kind, leaf } : null;
    }
    return null;
  }

  const recMatch = RECOMMENDATION_TOPIC_RE.exec(topic);
  if (recMatch) {
    const patientId = recMatch[1].toLowerCase();
    if (invalidPatientSegment(patientId)) return null;
    return { patientId, kind: 'recommendation', leaf: '' };
  }
  return null;
}

// A patient counts as "live" while messages bearing its patientId keep arriving; after this the roster shows "last seen".
export const PATIENT_LIVE_WINDOW_MS = 10000;

const INSTANCE_ID = Math.random().toString(36).slice(2, 8);

const INITIAL_CURRENT_DATA = {
  tier:        'Normal',
  spo2:        97,
  heartRate:   56,
  hrv:         35,
  motion:      0,
  timestamp:   '--:-- --',
  lastUpdated: 'Waiting...',
  reason:      '',
};

const INITIAL_SESSION_STATS = {
  critical:   0,
  important:  0,
  normal:     0,
  background: 0,
  total:      0,
};

const INITIAL_SPO2_HISTORY = Array(10).fill(97);

// Event-log ids derive from the ingest timestamp, which can collide in a burst
// (QoS 1/2 redelivery after reconnect, fast replay) — duplicate React keys.
let eventIdCounter = 0;

function median(sorted) {
  const n = sorted.length;
  if (n === 0) return null;
  const mid = Math.floor(n / 2);
  const m = n % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
  return Math.round(m * 100) / 100;
}

const AWAITING_AI_RECOMMENDATION = {
  band: null,
  disclaimer: 'Awaiting nightly analysis.',
};

function readingEpoch(reading) {
  const epoch = reading.publishedAt || Date.parse(reading.ts);
  return Number.isFinite(epoch) ? epoch : Date.now();
}

function formatTime(ms) {
  const date = new Date(ms);
  return Number.isNaN(date.getTime())
    ? '--:-- --'
    : date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function buildPersistedPatientState(account, session) {
  const latest = session.latest;
  const readings = Array.isArray(session.readings) ? session.readings : [];
  const stats = session.stats || {};
  const latestPublishedAt = latest.publishedAt ?? null;

  const spo2Values = readings.slice(-10).map(r => r.spo2);
  const persistedEvents = readings
    .filter(r => r.tier === 'Critical' || r.tier === 'Important')
    .slice()
    .reverse()
    .slice(0, 50)
    .map(r => {
      const tsMs = readingEpoch(r);
      return {
        id:        `persisted-${session.sessionId}-${r.seq}`,
        order:     r.seq,
        tier:      r.tier,
        time:      formatTime(tsMs),
        spo2:      r.spo2,
        hr:        r.heartRate,
        duration:  '—',
        topic:     r.topic,
        reason:    r.reason || '',
        patientId: account,
        deviceId:  session.deviceId,
        sessionId: session.sessionId,
        tsMs,
      };
    });

  return {
    patientId:       account,
    deviceId:        session.deviceId,
    sessionId:       session.sessionId,
    lastSeen:        Date.now(),
    lastPublishedAt: latestPublishedAt,
    currentData: {
      tier:        latest.tier,
      spo2:        latest.spo2,
      heartRate:   latest.heartRate,
      hrv:         latest.hrv,
      motion:      latest.motion ?? 0,
      timestamp:   formatTime(readingEpoch(latest)),
      lastUpdated: 'Last synced',
      reason:      latest.reason || '',
    },
    sessionStats: {
      critical:   stats.critical ?? 0,
      important:  stats.important ?? 0,
      normal:     stats.normal ?? 0,
      background: stats.background ?? 0,
      total:      stats.total ?? 0,
    },
    spo2History: spo2Values.length ? spo2Values : INITIAL_SPO2_HISTORY,
    sleepTimeline: readings.slice(-120).map(r => {
      const ts = readingEpoch(r);
      return {
        ts,
        time:      formatTime(ts),
        spo2:      r.spo2,
        heartRate: r.heartRate,
        hrv:       r.hrv,
        motion:    r.motion ?? 0,
        tier:      r.tier,
      };
    }),
    eventLog: persistedEvents,
  };
}

function tierDelivery(acc) {
  const out = {};
  for (const tier of TIER_KEYS) {
    const count = acc.count[tier] || 0;
    const expected = acc.denom[tier] || 0;
    out[tier] = {
      count,
      expected,
      delivery: expected > 0
        ? Math.min(100, Math.round((count / expected) * 100))
        : null,
    };
  }
  return out;
}

const pickTier = t => ({
  count: t?.count || 0,
  delivery: t?.delivery ?? null,
});

export function SleepProvider({
  children,
  patientId = null,
  role = null,
  mqttCredentials = null,
}) {
  const activeRole = role || (patientId ? 'patient' : 'admin');

  // Per-patient/stream view state: currentData, sessionStats, sleepTimeline,
  // spo2History, eventLog. Keyed by payload patientId (deviceId fallback).
  const [patientStates, setPatientStates] = useState({});

  // Per-session delivery accumulators (QoS 0/1/2 topics + background).
  const [networkStatsBySession, setNetworkStatsBySession] = useState({});

  const [brokerConnected, setBrokerConnected] = useState(false);

  // Estimated latency (RTT/2) per QoS level, as { ms, samples }.
  const [latencyStats, setLatencyStats] = useState({
    0: { ms: null, samples: 0 },
    1: { ms: null, samples: 0 },
    2: { ms: null, samples: 0 },
  });

  // Last reading per payload patientId — powers the roster's LIVE badge; only the streaming patient updates here.
  const [patientSnapshots, setPatientSnapshots] = useState({});

  // Same snapshots, additionally indexed by payload deviceId — the doctor roster
  // joins GET /patients devices[].device_id against this (publisher T4 contract
  // puts deviceId on every message). The patientId index above is what the
  // patient's own views read; it is intentionally untouched.
  const [deviceSnapshots, setDeviceSnapshots] = useState({});

  // Optional AI recommendation (post-night guidance band, non QoS tier)
  const [aiRecommendations, setAiRecommendations] = useState({});

  // Day-scoped summary backed by GET /readings/day, with live increments between fetches.
  const [daySummary, setDaySummary] = useState(INITIAL_DAY_SUMMARY);

  // Measurement state as refs, so per-message churn never re-renders.
  const pendingRef  = useRef({});                       // pingId → { t0, qos, at }
  const samplesRef  = useRef({ 0: [], 1: [], 2: [] });  // qos → [{ t, value }]

  // MQTT callbacks read the current account/role through refs so a late
  // callback or prop update never sees a stale closure value.
  const patientIdRef = useRef(patientId);
  patientIdRef.current = patientId;
  const roleRef = useRef(activeRole);
  roleRef.current = activeRole;
  const doctorRosterInFlightRef = useRef(false);
  const latestReadingInFlightRef = useRef(false);
  const dayInFlightRef = useRef(false);
  const dayIssuedAtRef = useRef(0);
  const dayDateKeyRef = useRef(null);

  // sessionKey → accumulator. seq is per-session, so accumulators must never
  // share state across concurrent publishers.
  const deliveryRef = useRef(new Map());

  const applyDoctorPatientIds = useCallback((ids) => {
    if (roleRef.current !== 'doctor') return;
    const unique = [...new Set(
      (Array.isArray(ids) ? ids : []).filter(id => typeof id === 'string' && id.length > 0)
    )];
    setMqttTopics(unique.map(id => `patient/${id}/#`));
  }, []);

  const refreshDoctorSubscriptions = useCallback(async () => {
    if (roleRef.current !== 'doctor' || doctorRosterInFlightRef.current) return;
    doctorRosterInFlightRef.current = true;
    try {
      const roster = await fetchPatients();
      if (roleRef.current !== 'doctor') return;
      applyDoctorPatientIds((roster || []).map(p => p && p.id));
    } catch {
      // Keep current subscriptions; reconnect or the roster screens retry.
    } finally {
      doctorRosterInFlightRef.current = false;
    }
  }, [applyDoctorPatientIds]);

  const refreshLatestReading = useCallback(async () => {
    const accountNow = patientIdRef.current;
    if (roleRef.current !== 'patient' || !accountNow) return;
    if (latestReadingInFlightRef.current) return;
    latestReadingInFlightRef.current = true;
    try {
      const body = await fetchLatestReadings();
      const session = body && body.session;
      if (!session || !session.latest) return;
      // Account/role may have changed while the request was in flight.
      if (roleRef.current !== 'patient' || patientIdRef.current !== accountNow) return;

      const seeded = buildPersistedPatientState(accountNow, session);
      const fetchedPublishedAt = session.latest.publishedAt ?? null;
      setPatientStates(prev => {
        const prior = prev[accountNow];
        if (prior && prior.lastPublishedAt != null
            && !(fetchedPublishedAt != null && fetchedPublishedAt >= prior.lastPublishedAt)) {
          return prev;
        }
        return { ...prev, [accountNow]: { ...(prior || {}), ...seeded } };
      });
    } catch {
      // Best-effort restore: 401/offline keeps the live-only behaviour intact.
    } finally {
      latestReadingInFlightRef.current = false;
    }
  }, []);

  const refreshDaySummary = useCallback(async () => {
    const accountNow = patientIdRef.current;
    if (roleRef.current !== 'patient' || !accountNow) return;
    if (dayInFlightRef.current) return;
    dayInFlightRef.current = true;
    const now = Date.now();
    const { dateKey, fromIso, toIso } = localDayWindow(now);
    // Set before awaiting: handleMessage reads these refs synchronously.
    dayDateKeyRef.current = dateKey;
    dayIssuedAtRef.current = now;
    try {
      const body = await fetchDaySummary(fromIso, toIso);
      // Account/role may have changed while the request was in flight.
      if (roleRef.current !== 'patient' || patientIdRef.current !== accountNow) return;
      // A rollover during the fetch superseded this day's window.
      if (dayDateKeyRef.current !== dateKey) return;
      setDaySummary(prev => mergeDaySnapshot(prev, body, dateKey, now));
    } catch {
      // Keep the last known summary; the interval retries and live increments continue.
    } finally {
      dayInFlightRef.current = false;
    }
  }, []);

  const recomputeLatency = () => {
    const next = {};
    for (const q of [0, 1, 2]) {
      const vals = samplesRef.current[q].map(s => s.value).sort((a, b) => a - b);
      next[q] = { ms: median(vals), samples: vals.length };
    }
    setLatencyStats(next);
  };

  // Delivery is the delta since this app joined the session (pre-join publishes
  // excluded), so a late joiner starts near 100%. Each session keeps its own
  // baseline/seq/count; a second publisher's session must not reset it.
  const recordDelivery = (data, now) => {
    const key = (data.tier || 'Normal').toLowerCase();
    const sid = data.sessionId;
    const mapKey = (sid !== undefined && sid !== null)
      ? `session:${sid}`
      : `stream:${data.patientId || data.deviceId || 'unknown'}`;

    let acc = deliveryRef.current.get(mapKey);
    const pruned = [];
    if (!acc) {
      // A new session for the same patient/device supersedes its predecessor;
      // keep per-stream breakdown free of stale session accumulators.
      if (sid !== undefined && sid !== null) {
        for (const [k, a] of deliveryRef.current) {
          const samePatient = data.patientId && a.patientId === data.patientId;
          const sameDevice  = data.deviceId && a.deviceId === data.deviceId;
          if (a.sessionId !== sid && (samePatient || sameDevice)) pruned.push(k);
        }
        for (const k of pruned) deliveryRef.current.delete(k);
      }
      acc = {
        sessionId: sid ?? null,
        patientId: null,
        deviceId: null,
        base:  {},   // tierKey → stats[tier] at (or just before) first sight
        seqs:  {},   // tierKey → Set of seq (dedup)
        count: {},   // tierKey → distinct received since base
        denom: {},   // tierKey → published delta since base
      };
      deliveryRef.current.set(mapKey, acc);
    }
    if (data.patientId) acc.patientId = data.patientId;
    if (data.deviceId) acc.deviceId = data.deviceId;

    if (acc.base[key] === undefined) {
      const published = data.stats && data.stats[key];
      // Baseline only once a payload carries the counter — a wrong denominator would understate delivery.
      if (typeof published !== 'number') {
        const tiers = tierDelivery(acc);
        return {
          pruned,
          entry: {
            sessionKey: mapKey,
            sessionId: acc.sessionId,
            patientId: acc.patientId,
            deviceId: acc.deviceId,
            lastSeen: now,
            ...tiers,
          },
        };
      }
      acc.base[key]  = published - 1;
      acc.seqs[key]  = new Set();
      acc.count[key] = 0;
      acc.denom[key] = 0;
    }

    const seen = acc.seqs[key];
    const seqKey = (data.seq !== undefined) ? data.seq : `${key}-${Date.now()}`;
    if (!seen.has(seqKey)) {
      seen.add(seqKey);
      acc.count[key] += 1;
    }

    const published = data.stats && data.stats[key];
    if (typeof published === 'number') {
      acc.denom[key] = Math.max(0, published - acc.base[key]);
    }
    const tiers = tierDelivery(acc);
    return {
      pruned,
      entry: {
        sessionKey: mapKey,
        sessionId: acc.sessionId,
        patientId: acc.patientId,
        deviceId: acc.deviceId,
        lastSeen: now,
        ...tiers,
      },
    };
  };

  const handleMessage = (topic, data) => {
    if (!data || typeof data !== 'object') return;
    const parsed = parseTopic(topic);
    if (!parsed) return;

    if (parsed.kind === 'session') return;

    const ownPatientId = roleRef.current === 'patient' && patientIdRef.current
      ? String(patientIdRef.current).toLowerCase()
      : null;

    if (parsed.kind === 'qos') {
      if (parsed.leaf !== 'pong' || !ownPatientId || parsed.patientId !== ownPatientId) return;
      const p = pendingRef.current[data.pingId];
      if (p) {
        const rtt = nowMs() - p.t0;
        samplesRef.current[p.qos].push({ t: nowMs(), value: rtt / 2 });
        if (samplesRef.current[p.qos].length > MAX_SAMPLES) {
          samplesRef.current[p.qos].shift();
        }
        delete pendingRef.current[data.pingId];
        recomputeLatency();
      }
      return;
    }

    if (parsed.kind === 'recommendation') {
      if (ownPatientId && parsed.patientId !== ownPatientId) return;
      if (data.patientId) {
        setAiRecommendations(prev => ({
          ...prev,
          [data.patientId]: data,
        }));
      }
      return;
    }

    if (parsed.kind !== 'sleep') return;

    const now = Date.now();
    // sleep/background carries two kinds: periodic statistics (no seq) and
    // genuine readings (seq, classified out-of-band) — only stats is stats-only.
    const isStatsOnly = parsed.tier === 'background' && data.seq === undefined;
    const messageTopic = data.topic || topic;

    // Patient mode shows only readings attributed to this account; doctor mode
    // (patientId null) sees the whole stream. Link diagnostics and the roster
    // snapshot indexes below stay ungated on purpose.
    const account = patientIdRef.current;
    const topicPatientMatches = !account
      || parsed.patientId === String(account).toLowerCase();
    const isOwnPatient = topicPatientMatches && (!account || data.patientId === account);

    if (isOwnPatient) {
      const stateKey = data.patientId || data.deviceId || 'unattributed';
      setPatientStates(prev => {
        const prior = prev[stateKey] || {};
        const next = {
          ...prior,
          patientId: data.patientId ?? prior.patientId ?? null,
          deviceId:  data.deviceId ?? prior.deviceId ?? null,
          sessionId: data.sessionId ?? prior.sessionId ?? null,
          lastSeen:  now,
        };
        if (data.publishedAt != null) next.lastPublishedAt = data.publishedAt;

        if (!isStatsOnly) {
          next.currentData = {
            tier:        data.tier,
            spo2:        data.spo2,
            heartRate:   data.heartRate,
            hrv:         data.hrv,
            motion:      data.motion || 0,
            timestamp:   data.timestamp,
            lastUpdated: 'Just now',
            reason:      data.reason || '',
          };

          next.spo2History = [
            ...(prior.spo2History || INITIAL_SPO2_HISTORY),
            data.spo2,
          ].slice(-10);

          next.sleepTimeline = [
            ...(prior.sleepTimeline || []),
            {
              ts:        now,
              time:      data.timestamp,
              spo2:      data.spo2,
              heartRate: data.heartRate,
              hrv:       data.hrv,
              motion:    data.motion || 0,
              tier:      data.tier,
            },
          ].slice(-120);

          if (data.tier === 'Critical' || data.tier === 'Important') {
            const order = ++eventIdCounter;
            next.eventLog = [{
              id:        `${now}-${order}`,
              order,
              tier:      data.tier,
              time:      data.timestamp,
              spo2:      data.spo2,
              hr:        data.heartRate,
              duration:  '—',
              topic:     messageTopic,
              reason:    data.reason || '',
              patientId: data.patientId || null,
              deviceId:  data.deviceId || null,
              sessionId: data.sessionId || null,
              // Publish epoch-ms: the payload timestamp is minute-precision, so
              // the doctor's Alerts tab needs this to dedupe the row against its
              // persisted GET /alerts copy.
              tsMs:      data.publishedAt,
            }, ...(prior.eventLog || [])].slice(0, 50);
          }
        }

        if (data.stats) {
          next.sessionStats = {
            critical:   data.stats.critical,
            important:  data.stats.important,
            normal:     data.stats.normal,
            background: data.stats.background,
            total:      data.stats.total,
          };
        }

        return { ...prev, [stateKey]: next };
      });

      const { entry, pruned } = recordDelivery(data, now);
      setNetworkStatsBySession(prev => {
        const next = { ...prev };
        for (const k of pruned) delete next[k];
        next[entry.sessionKey] = entry;
        return next;
      });

      if (ownPatientId && !isStatsOnly) {
        const key = localDayWindow(now).dateKey;
        if (dayDateKeyRef.current && key !== dayDateKeyRef.current) {
          // Rollover detected via ref: state updaters run later and cannot gate this message.
          dayDateKeyRef.current = key;
          setDaySummary(INITIAL_DAY_SUMMARY);
          refreshDaySummary();
        } else if (now >= dayIssuedAtRef.current) {
          setDaySummary(prev => applyLiveReading(prev, data, now));
        }
      }
    }

    // Per-patient snapshot for the doctor roster: stats-only background messages
    // refresh lastSeen only; readings (with seq) update the vitals overlay too.
    if (data.patientId) {
      setPatientSnapshots(prev => {
        const prior = prev[data.patientId] || {};
        return {
          ...prev,
          [data.patientId]: isStatsOnly
            ? { ...prior, lastSeen: now }
            : {
                ...prior,
                lastSeen:  now,
                tier:      data.tier,
                spo2:      data.spo2,
                heartRate: data.heartRate,
                hrv:       data.hrv,
                topic:     messageTopic,
                timestamp: data.timestamp,
              },
        };
      });
    }

    // Mirror of the block above, keyed by deviceId so the roster can join
    // bound watches to live traffic without touching the patientId index.
    if (data.deviceId) {
      setDeviceSnapshots(prev => {
        const prior = prev[data.deviceId] || {};
        return {
          ...prev,
          [data.deviceId]: {
            ...prior,
            ...(isStatsOnly ? {} : {
              tier:      data.tier,
              spo2:      data.spo2,
              heartRate: data.heartRate,
              hrv:       data.hrv,
              topic:     messageTopic,
              timestamp: data.timestamp,
            }),
            patientId: data.patientId ?? prior.patientId ?? null,
            deviceId:  data.deviceId,
            sessionId: data.sessionId ?? prior.sessionId ?? null,
            lastSeen:  now,
          },
        };
      });
    }
  };

  const mqttUsername = mqttCredentials?.username;
  const mqttPassword = mqttCredentials?.password;

  useEffect(() => {
    const ownPatientId = activeRole === 'patient' && patientId
      ? String(patientId)
      : null;
    let initialTopics = [];
    if (activeRole === 'patient') {
      initialTopics = ownPatientId ? [`patient/${ownPatientId}/#`] : [];
    } else if (activeRole === 'admin') {
      initialTopics = ADMIN_SUBSCRIPTION_TOPICS;
    }

    connectMQTT(handleMessage, (isConn) => {
      setBrokerConnected(isConn);
      if (isConn && activeRole === 'doctor') refreshDoctorSubscriptions();
    }, {
      username: mqttUsername,
      password: mqttPassword,
      topics: initialTopics,
    });

    if (activeRole === 'doctor') refreshDoctorSubscriptions();

    let interval = null;
    let pingSeq = 0;
    let cycleIdx = 0;

    if (activeRole === 'patient' && ownPatientId) {
      const pingTopic = `patient/${ownPatientId}/qos/ping`;
      const tick = () => {
        const now = nowMs();

        // Drop unanswered pings (memory guard when echo.py is down)
        for (const id of Object.keys(pendingRef.current)) {
          if (now - pendingRef.current[id].at > PING_TIMEOUT_MS) {
            delete pendingRef.current[id];
          }
        }

        // Expire stale samples so the median trails recent conditions and the readout flips to "—" when the echo responder stops.
        for (const q of [0, 1, 2]) {
          samplesRef.current[q] = samplesRef.current[q]
            .filter(s => now - s.t <= SAMPLE_TTL_MS);
        }
        recomputeLatency();

        const qos = QoS_CYCLE[cycleIdx % QoS_CYCLE.length];
        cycleIdx += 1;
        const pingId = `${INSTANCE_ID}-${pingSeq++}`;
        pendingRef.current[pingId] = { t0: now, qos, at: now };
        publish(pingTopic, JSON.stringify({ type: 'ping', pingId, qos }), qos);
      };
      interval = setInterval(tick, PING_INTERVAL_MS);
    }

    return () => {
      if (interval) clearInterval(interval);
      disconnectMQTT();
    };
  }, [activeRole, patientId, mqttUsername, mqttPassword, refreshDoctorSubscriptions]);

  useEffect(() => {
    if (activeRole !== 'patient' || !patientId) return;
    refreshLatestReading();
  }, [activeRole, patientId, refreshLatestReading]);

  useEffect(() => {
    if (activeRole !== 'patient' || !patientId) return undefined;
    dayDateKeyRef.current = null;
    dayIssuedAtRef.current = 0;
    setDaySummary(INITIAL_DAY_SUMMARY);
    refreshDaySummary();
    const sub = AppState.addEventListener('change', (s) => {
      if (s === 'active') refreshDaySummary();
    });
    const interval = setInterval(() => {
      if (AppState.currentState === 'active') refreshDaySummary();
    }, DAY_REFRESH_MS);
    return () => {
      if (sub && sub.remove) sub.remove();
      clearInterval(interval);
    };
  }, [activeRole, patientId, refreshDaySummary]);

  const account = patientId || null;

  const networkStats = useMemo(() => {
    const base = {
      connected:  brokerConnected,
      critical:   { count: 0, delivery: null },
      important:  { count: 0, delivery: null },
      normal:     { count: 0, delivery: null },
      background: { count: 0, delivery: null },
    };
    const entries = Object.values(networkStatsBySession);
    if (entries.length === 0) return base;

    if (account) {
      const latest = entries.reduce((a, b) => (b.lastSeen >= a.lastSeen ? b : a));
      return {
        ...base,
        critical:   pickTier(latest.critical),
        important:  pickTier(latest.important),
        normal:     pickTier(latest.normal),
        background: pickTier(latest.background),
      };
    }

    // Concurrent streams: aggregate each device's freshest session so a
    // publisher restart does not accumulate its superseded session's counts.
    const latestByStream = new Map();
    for (const entry of entries) {
      const streamKey = entry.deviceId || entry.patientId || entry.sessionKey;
      const prior = latestByStream.get(streamKey);
      if (!prior || entry.lastSeen >= prior.lastSeen) latestByStream.set(streamKey, entry);
    }

    for (const tier of TIER_KEYS) {
      let count = 0;
      let expected = 0;
      for (const entry of latestByStream.values()) {
        const t = entry[tier];
        if (!t) continue;
        count += t.count || 0;
        expected += t.expected || 0;
      }
      base[tier] = {
        count,
        delivery: expected > 0
          ? Math.min(100, Math.round((count / expected) * 100))
          : null,
      };
    }
    return base;
  }, [networkStatsBySession, brokerConnected, account]);

  const viewState = account
    ? (patientStates[account] || null)
    : Object.values(patientStates).reduce(
        (best, st) => (!best || st.lastSeen >= best.lastSeen ? st : best),
        null
      );

  const currentData  = viewState?.currentData  || INITIAL_CURRENT_DATA;
  const sessionStats = viewState?.sessionStats || INITIAL_SESSION_STATS;
  const spo2History  = viewState?.spo2History  || INITIAL_SPO2_HISTORY;
  const sleepTimeline = viewState?.sleepTimeline || [];

  const eventLog = useMemo(() => {
    if (account) return patientStates[account]?.eventLog || [];
    const all = [];
    for (const st of Object.values(patientStates)) {
      if (st.eventLog) all.push(...st.eventLog);
    }
    all.sort((a, b) => (b.order || 0) - (a.order || 0));
    return all.slice(0, 50);
  }, [patientStates, account]);

  return (
    <SleepContext.Provider value={{
      patientId: account,
      currentData,
      sessionStats,
      spo2History,
      eventLog,
      networkStats,
      networkStatsBySession,
      latencyStats,
      sleepTimeline,
      patientStates,
      patientSnapshots,
      deviceSnapshots,
      syncDoctorPatientIds: applyDoctorPatientIds,
      refreshLatestReading,
      daySummary: activeRole === 'patient' ? daySummary : INITIAL_DAY_SUMMARY,
      refreshDaySummary,
      // Raw per-patient map — doctor screens pick their patient's entry here
      // (aiRecommendation below is only for the patient-app provider).
      aiRecommendations,
      aiRecommendation: patientId
        ? aiRecommendations[patientId] || AWAITING_AI_RECOMMENDATION
        : AWAITING_AI_RECOMMENDATION,
    }}>
      {children}
    </SleepContext.Provider>
  );
}

export function useSleep() {
  return useContext(SleepContext);
}
