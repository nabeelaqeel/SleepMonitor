import {
  View, Text, StyleSheet,
  ScrollView,
} from 'react-native';
import { useSleep } from '../../context/SleepContext';
import { topicDisplayLabel, QOS_LEVEL_TEXT } from '../../config/displayText';
import { getMqttEndpoint } from '../../config/appConfig';

// Resolved once per build from the extra → env → default chain; the card must
// show what the app actually connects to, never a hardcoded host.
const BROKER_ENDPOINT = (() => {
  try {
    const { host, port } = getMqttEndpoint();
    return `${host}:${port}`;
  } catch {
    return 'Not configured';
  }
})();

function formatLatency(ms) {
  if (ms === null || ms === undefined) return '—';
  if (ms < 10) return `${ms.toFixed(2)} ms`;
  return `${Math.round(ms)} ms`;
}

function formatDelivery(delivery) {
  return (delivery === null || delivery === undefined) ? '—' : `${delivery}%`;
}

export default function NetworkScreen() {
  const { networkStats, networkStatsBySession, patientStates, latencyStats } = useSleep();

  const totalMessages = Object.values(patientStates)
    .reduce((sum, st) => sum + (st.sessionStats?.total || 0), 0);

  const sessions = Object.values(networkStatsBySession)
    .sort((a, b) => b.lastSeen - a.lastSeen);

  // `name`/`tierKey` are real system identifiers — the card shows the centralized display topic instead.
  const topics = [
    {
      name:      'sleep/critical',
      qos:       2,
      tierKey:   'critical',
      qosLabel:  'QoS 2 — guaranteed',
      color:     '#f87171',
      badgeBg:   '#3d1010',
    },
    {
      name:      'sleep/important',
      qos:       1,
      tierKey:   'important',
      qosLabel:  'QoS 1 — at least once',
      color:     '#fbbf24',
      badgeBg:   '#2d1f07',
    },
    {
      name:      'sleep/normal',
      qos:       0,
      tierKey:   'normal',
      qosLabel:  'QoS 0 — best effort',
      color:     '#4ade80',
      badgeBg:   '#0a2010',
    },
    {
      name:      'sleep/background',
      qos:       0,
      tierKey:   'background',
      qosLabel:  'QoS 0 — batch',
      color:     '#9ca3af',
      badgeBg:   '#1a1a1a',
    },
  ];

  const criticalLatency = latencyStats[2]?.ms ?? null;

  return (
    <View style={styles.container}>
      <ScrollView
        contentContainerStyle={styles.scroll}
        showsVerticalScrollIndicator={false}
      >
        {/* Broker status card */}
        <View style={styles.brokerCard}>
          <View style={styles.brokerTop}>
            <View>
              <Text style={styles.brokerLabel}>Broker address</Text>
              <Text style={styles.brokerAddress}>{BROKER_ENDPOINT}</Text>
            </View>
            <View style={[
              styles.statusBadge,
              { backgroundColor: networkStats.connected ? '#0a2010' : '#3d1010' }
            ]}>
              <View style={[
                styles.statusDot,
                { backgroundColor: networkStats.connected ? '#22c55e' : '#ef4444' }
              ]} />
              <Text style={[
                styles.statusText,
                { color: networkStats.connected ? '#4ade80' : '#f87171' }
              ]}>
                {networkStats.connected ? 'Connected' : 'Waiting...'}
              </Text>
            </View>
          </View>

          <View style={styles.divider} />

          {/* Summary stats */}
          <View style={styles.statRow}>
            <StatBox label="Total messages" value={totalMessages} />
            <StatBox label="Active topics"  value={4}             />
            <StatBox
              label="Est. latency (RTT/2)"
              value={formatLatency(criticalLatency)}
              color="#4ade80"
            />
          </View>
        </View>

        {/* Topic cards */}
        <Text style={styles.sectionLabel}>Topic delivery rates</Text>
        {topics.map(topic => (
          <TopicCard
            key={topic.name}
            topic={topic}
            stats={networkStats[topic.tierKey] || { count: 0, delivery: null }}
            latency={latencyStats[topic.qos] || { ms: null, samples: 0 }}
          />
        ))}

        {/* Per-stream delivery breakdown (dual-stream demo: one row per session) */}
        {sessions.length > 0 && (
          <>
            <Text style={styles.sectionLabel}>Per-stream delivery</Text>
            {sessions.map(s => (
              <View key={s.sessionKey} style={styles.streamCard}>
                <Text style={styles.streamTitle}>
                  {s.deviceId || s.patientId || 'Unattributed stream'}
                </Text>
                <Text style={styles.streamMeta} numberOfLines={2}>
                  {[s.patientId, s.sessionId].filter(Boolean).join(' · ') || s.sessionKey}
                </Text>
                <View style={styles.streamTiers}>
                  {topics.map(t => (
                    <Text key={t.tierKey} style={styles.streamTier}>
                      {topicDisplayLabel(t.name)}: {formatDelivery(s[t.tierKey]?.delivery)} ({s[t.tierKey]?.count ?? 0})
                    </Text>
                  ))}
                </View>
              </View>
            ))}
          </>
        )}

        {/* QoS comparison table */}
        <Text style={styles.sectionLabel}>QoS level comparison</Text>
        <View style={styles.compareCard}>
          <CompareRow
            level="QoS 2"
            color="#f87171"
            delivery={formatDelivery(networkStats.critical?.delivery)}
            latency={formatLatency(latencyStats[2]?.ms)}
            useCase={QOS_LEVEL_TEXT.qos2.useCase}
          />
          <View style={styles.compareDivider} />
          <CompareRow
            level="QoS 1"
            color="#fbbf24"
            delivery={formatDelivery(networkStats.important?.delivery)}
            latency={formatLatency(latencyStats[1]?.ms)}
            useCase={QOS_LEVEL_TEXT.qos1.useCase}
          />
          <View style={styles.compareDivider} />
          <CompareRow
            level="QoS 0"
            color="#4ade80"
            delivery={formatDelivery(networkStats.normal?.delivery)}
            latency={formatLatency(latencyStats[0]?.ms)}
            useCase={QOS_LEVEL_TEXT.qos0.useCase}
          />
        </View>

        {/* Why QoS matters — for your panel */}
        <Text style={styles.sectionLabel}>Why QoS matters</Text>
        <View style={styles.explainCard}>
          <ExplainRow
            level="QoS 2"
            color="#f87171"
            desc={QOS_LEVEL_TEXT.qos2.explain}
          />
          <ExplainRow
            level="QoS 1"
            color="#fbbf24"
            desc={QOS_LEVEL_TEXT.qos1.explain}
          />
          <ExplainRow
            level="QoS 0"
            color="#9ca3af"
            desc={QOS_LEVEL_TEXT.qos0.explain}
          />
        </View>

        <Text style={styles.disclaimer}>
          Latency is an app-side estimate (RTT/2); delivery is an app-side
          demo diagnostic. Authoritative figures come from the single-clock
          benchmark.
        </Text>

      </ScrollView>
    </View>
  );
}

function StatBox({ label, value, color = '#ffffff' }) {
  return (
    <View style={styles.statBox}>
      <Text style={[styles.statValue, { color }]}>{value}</Text>
      <Text style={styles.statLabel}>{label}</Text>
    </View>
  );
}

function TopicCard({ topic, stats, latency }) {
  return (
    <View style={[styles.topicCard, { borderLeftColor: topic.color }]}>
      <View style={styles.topicTop}>
        <Text style={styles.topicName}>{topicDisplayLabel(topic.name)}</Text>
        <View style={[styles.qosBadge, { backgroundColor: topic.badgeBg }]}>
          <Text style={[styles.qosBadgeText, { color: topic.color }]}>
            {topic.qosLabel}
          </Text>
        </View>
      </View>

      <View style={styles.topicStats}>
        <TopicStat label="Messages" value={stats.count} />
        <TopicStat label="Delivery"  value={formatDelivery(stats.delivery)} />
        <TopicStat
          label={latency.samples > 0 ? `Est. latency (RTT/2) · n=${latency.samples}` : 'Est. latency (RTT/2)'}
          value={formatLatency(latency.ms)}
        />
      </View>

      <View style={styles.deliveryTrack}>
        <View style={[styles.deliveryFill, {
          width:           `${stats.delivery ?? 0}%`,
          backgroundColor: topic.color,
        }]} />
      </View>
    </View>
  );
}

function TopicStat({ label, value }) {
  return (
    <View>
      <Text style={styles.topicStatValue}>{value}</Text>
      <Text style={styles.topicStatLabel}>{label}</Text>
    </View>
  );
}

function CompareRow({ level, color, delivery, latency, useCase }) {
  return (
    <View style={styles.compareRow}>
      <View style={[styles.levelBadge, { backgroundColor: color + '20' }]}>
        <Text style={[styles.levelText, { color }]}>{level}</Text>
      </View>
      <View style={styles.compareDetails}>
        <Text style={styles.compareUseCase}>{useCase}</Text>
        <View style={styles.compareMetrics}>
          <Text style={styles.compareMetric}>Delivery: {delivery}</Text>
          <Text style={styles.compareMetric}>Est. latency (RTT/2): {latency}</Text>
        </View>
      </View>
    </View>
  );
}

function ExplainRow({ level, color, desc }) {
  return (
    <View style={styles.explainRow}>
      <View style={[styles.explainBadge, { backgroundColor: color + '20' }]}>
        <Text style={[styles.explainLevel, { color }]}>{level}</Text>
      </View>
      <Text style={styles.explainDesc}>{desc}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  container:       { flex: 1, backgroundColor: '#0a0a0f' },
  scroll:          { padding: 20, paddingBottom: 40 },
  sectionLabel:    {
    fontSize: 11, color: '#555', marginBottom: 10,
    letterSpacing: 0.5, textTransform: 'uppercase',
  },

  brokerCard:      {
    backgroundColor: '#13131f', borderRadius: 14,
    padding: 16, marginBottom: 24,
    borderWidth: 0.5, borderColor: '#1e1e30',
  },
  brokerTop:       {
    flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center',
  },
  brokerLabel:     { fontSize: 11, color: '#555', marginBottom: 4 },
  brokerAddress:   { fontSize: 14, color: '#e5e5e5', fontFamily: 'monospace' },
  statusBadge:     {
    flexDirection: 'row', alignItems: 'center',
    gap: 6, paddingVertical: 6,
    paddingHorizontal: 10, borderRadius: 20,
  },
  statusDot:       { width: 7, height: 7, borderRadius: 4 },
  statusText:      { fontSize: 12, fontWeight: '600' },
  divider:         { height: 0.5, backgroundColor: '#1e1e30', marginVertical: 14 },
  statRow:         { flexDirection: 'row', justifyContent: 'space-around' },
  statBox:         { alignItems: 'center', flex: 1 },
  statValue:       { fontSize: 20, fontWeight: '700', color: '#fff', marginBottom: 3 },
  statLabel:       { fontSize: 10, color: '#555', textAlign: 'center' },

  topicCard:       {
    backgroundColor: '#13131f', borderRadius: 12,
    padding: 14, marginBottom: 10,
    borderLeftWidth: 2.5, borderWidth: 0.5, borderColor: '#1e1e30',
  },

  streamCard:      {
    backgroundColor: '#13131f', borderRadius: 12,
    padding: 14, marginBottom: 10,
    borderWidth: 0.5, borderColor: '#1e1e30',
  },
  streamTitle:     { fontSize: 13, color: '#e5e5e5', fontFamily: 'monospace', fontWeight: '600' },
  streamMeta:      { fontSize: 10, color: '#666', fontFamily: 'monospace', marginTop: 2, marginBottom: 8 },
  streamTiers:     { flexDirection: 'row', flexWrap: 'wrap', gap: 6 },
  streamTier:      { fontSize: 11, color: '#9ca3af', minWidth: '45%' },
  topicTop:        {
    flexDirection: 'row', justifyContent: 'space-between',
    alignItems: 'center', marginBottom: 12,
    flexWrap: 'wrap', gap: 6,
  },
  topicName:       { fontSize: 13, color: '#e5e5e5', fontFamily: 'monospace', fontWeight: '600' },
  qosBadge:        { borderRadius: 10, paddingVertical: 3, paddingHorizontal: 8 },
  qosBadgeText:    { fontSize: 10, fontWeight: '600' },
  topicStats:      { flexDirection: 'row', gap: 24, marginBottom: 10 },
  topicStatValue:  { fontSize: 16, fontWeight: '700', color: '#fff', marginBottom: 2 },
  topicStatLabel:  { fontSize: 10, color: '#555' },
  deliveryTrack:   {
    height: 4, backgroundColor: '#1a1a2e',
    borderRadius: 2, overflow: 'hidden',
  },
  deliveryFill:    { height: '100%', borderRadius: 2 },

  compareCard:     {
    backgroundColor: '#13131f', borderRadius: 12,
    padding: 16, marginBottom: 22,
    borderWidth: 0.5, borderColor: '#1e1e30',
  },
  compareRow:      { flexDirection: 'row', alignItems: 'center', gap: 12, paddingVertical: 8 },
  compareDivider:  { height: 0.5, backgroundColor: '#1e1e30' },
  levelBadge:      {
    borderRadius: 8, paddingVertical: 4,
    paddingHorizontal: 8, minWidth: 54, alignItems: 'center',
  },
  levelText:       { fontSize: 11, fontWeight: '700' },
  compareDetails:  { flex: 1 },
  compareUseCase:  { fontSize: 12, color: '#ccc', fontWeight: '500', marginBottom: 3 },
  compareMetrics:  { flexDirection: 'row', gap: 12, flexWrap: 'wrap' },
  compareMetric:   { fontSize: 11, color: '#555' },

  explainCard:     {
    backgroundColor: '#13131f', borderRadius: 12,
    padding: 16, borderWidth: 0.5,
    borderColor: '#1e1e30', gap: 14,
  },
  explainRow:      { flexDirection: 'row', alignItems: 'flex-start', gap: 10 },
  explainBadge:    {
    borderRadius: 8, paddingVertical: 3,
    paddingHorizontal: 8, minWidth: 52, alignItems: 'center',
  },
  explainLevel:    { fontSize: 11, fontWeight: '700' },
  explainDesc:     { fontSize: 12, color: '#888', flex: 1, lineHeight: 18 },

  disclaimer:      {
    fontSize: 10, color: '#444', marginTop: 16,
    lineHeight: 15, textAlign: 'center',
  },
});
