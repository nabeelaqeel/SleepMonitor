import { useCallback } from 'react';
import {
  View, Text, StyleSheet,
  ScrollView,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useFocusEffect } from '@react-navigation/native';
import VitalCard from '../components/VitalCard';
import { useSleep } from '../context/SleepContext';
import {
  tierLongLabel, tierShortLabel, aiBandLabel, DISCLAIMER, DAY_TEXT,
} from '../config/displayText';

const TIER_CONFIG = {
  Critical:   { bg: '#3d1010', text: '#f87171', border: '#7f1d1d',
                label: tierLongLabel('Critical'),    dot: '#ef4444' },
  Important:  { bg: '#2d1f07', text: '#fbbf24', border: '#78350f',
                label: tierLongLabel('Important'),   dot: '#f59e0b' },
  Normal:     { bg: '#0a2010', text: '#4ade80', border: '#14532d',
                label: tierLongLabel('Normal'),      dot: '#22c55e' },
  Background: { bg: '#1a1a1a', text: '#9ca3af', border: '#374151',
                label: tierLongLabel('Background'),  dot: '#6b7280' },
};
// Code identifiers (band/tier keys, currentData.tier comparisons, patient/<id>/sleep/<tier>
// topics) stay untouched — user-facing wording lives in config/displayText.js.

// No-data styling: the SleepContext initial state is a placeholder, so before
// this account's own first reading arrives everything renders explicitly empty
// in neutral gray — never placeholder values colored like real readings.
const NO_DATA_COLOR = '#6b7280';
const NO_DATA_TIER  = {
  bg: '#13131f', text: '#9ca3af', border: '#374151',
  label: '—', dot: NO_DATA_COLOR,
};

const DAY_TIER_KEYS = ['Critical', 'Important', 'Normal', 'Background'];
const DAY_VITALS = [
  { key: 'spo2',      label: DAY_TEXT.spo2Label, unit: DAY_TEXT.spo2Unit },
  { key: 'heartRate', label: DAY_TEXT.hrLabel,   unit: DAY_TEXT.hrUnit },
  { key: 'hrv',       label: DAY_TEXT.hrvLabel,  unit: DAY_TEXT.hrvUnit },
];

export default function HomeScreen() {
  const {
    currentData, spo2History, aiRecommendation, networkStats,
    daySummary, refreshDaySummary, refreshLatestReading,
  } = useSleep();

  useFocusEffect(
    useCallback(() => {
      refreshLatestReading();
      refreshDaySummary();
    }, [refreshLatestReading, refreshDaySummary])
  );

  // MQTT socket state from the connectMQTT status callback (SleepContext);
  // measured delivery/latency diagnostics stay on the admin Network screen.
  const connected = networkStats.connected;

  // 'Waiting...' is the SleepContext initial lastUpdated sentinel; it holds
  // until the first own-patient reading passes the scoping gate.
  const noData = currentData.lastUpdated === 'Waiting...';

  const tier      = noData ? NO_DATA_TIER
                  : TIER_CONFIG[currentData.tier] || TIER_CONFIG.Normal;
  const spo2Color = noData ? NO_DATA_COLOR
                  : currentData.spo2 < 90 ? '#f87171'
                  : currentData.spo2 < 95 ? '#fbbf24' : '#4ade80';
  const hrColor   = noData ? NO_DATA_COLOR
                  : currentData.heartRate < 40
                 || currentData.heartRate > 100 ? '#f87171' : '#4ade80';
  const hrvColor  = noData ? NO_DATA_COLOR
                  : currentData.hrv < 20 ? '#fbbf24' : '#4ade80';
  const sparkMin  = noData ? null : Math.min(...spo2History);
  const sparkMax  = noData ? null : Math.max(...spo2History);
  const dayStats  = daySummary.stats;
  const dayEmpty  = dayStats.total === 0;

  return (
    <SafeAreaView style={styles.container}>
      <ScrollView
        contentContainerStyle={styles.scroll}
        showsVerticalScrollIndicator={false}
      >
        {/* Header */}
        <View style={styles.header}>
          <Text style={styles.appTitle}>Sleep monitor</Text>
          <View style={styles.liveRow}>
            <View style={[styles.liveDot, { backgroundColor: tier.dot }]} />
            <Text style={styles.liveText}>
              {noData ? currentData.lastUpdated : `Live · ${currentData.lastUpdated}`}
            </Text>
          </View>
        </View>

        {/* Connection badge — small status pill, not a diagnostics screen */}
        <View style={styles.connWrap}>
          <View style={[styles.connPill, connected ? styles.connPillOn : styles.connPillOff]}>
            <View style={[styles.connDot, { backgroundColor: connected ? '#4ade80' : '#f87171' }]} />
            <Text style={[styles.connText, { color: connected ? '#4ade80' : '#f87171' }]}>
              {connected ? 'Connected' : 'Not connected'}
            </Text>
          </View>
          {!connected && (
            <Text style={styles.connHint}>Data won't reach the cloud until reconnected</Text>
          )}
        </View>

        {/* Tier status card */}
        <View style={[styles.tierCard, {
          backgroundColor: tier.bg,
          borderColor:     tier.border,
        }]}>
          <Text style={[styles.tierLabel, { color: tier.text }]}>
            {tier.label}
          </Text>
          <Text style={[styles.tierTime, { color: tier.text }]}>
            {currentData.timestamp}
          </Text>
        </View>

        {/* Reason label */}
        {currentData.reason !== '' && (
          <Text style={styles.reasonText}>{currentData.reason}</Text>
        )}

        {/* Today strip — day-scoped tier counts and vitals (GET /readings/day + live bumps) */}
        <Text style={styles.sectionLabel}>{DAY_TEXT.title}</Text>
        <View style={styles.dayCard}>
          {dayEmpty ? (
            <Text style={[styles.dayEmptyText, { color: NO_DATA_COLOR }]}>
              {DAY_TEXT.empty}
            </Text>
          ) : (
            <>
              <Text style={styles.dayTotal}>
                {`${dayStats.total} ${DAY_TEXT.readingsUnit}`}
              </Text>
              <View style={styles.dayTierRow}>
                {DAY_TIER_KEYS.map((tierKey) => (
                  <View
                    key={tierKey}
                    style={[styles.dayTierChip, { borderColor: TIER_CONFIG[tierKey].border }]}
                  >
                    <Text style={[styles.dayTierCount, { color: TIER_CONFIG[tierKey].text }]}>
                      {dayStats[tierKey.toLowerCase()]}
                    </Text>
                    <Text style={styles.dayTierLabel}>{tierShortLabel(tierKey)}</Text>
                  </View>
                ))}
              </View>
            </>
          )}
          <View style={styles.dayVitals}>
            {DAY_VITALS.map(({ key, label, unit }) => {
              const metric = daySummary.vitals[key];
              const hasValue = !dayEmpty && metric != null && metric.min != null;
              return (
                <View key={key} style={styles.dayVitalRow}>
                  <Text style={styles.dayVitalLabel}>{label}</Text>
                  <Text style={[styles.dayVitalValue, !hasValue && { color: NO_DATA_COLOR }]}>
                    {hasValue ? `${rangeText(metric)} ${unit}` : DAY_TEXT.emptyValue}
                  </Text>
                </View>
              );
            })}
          </View>
        </View>

        {/* Vitals grid */}
        <Text style={styles.sectionLabel}>Current readings</Text>
        <View style={styles.grid}>
          <VitalCard
            label="SpO2"
            value={`${noData ? 0 : currentData.spo2}%`}
            color={spo2Color}
          />
          <VitalCard
            label="Heart rate"
            value={`${noData ? 0 : currentData.heartRate} bpm`}
            color={hrColor}
          />
          <VitalCard
            label="HRV (RMSSD)"
            value={`${noData ? 0 : currentData.hrv} ms`}
            color={hrvColor}
          />
          <VitalCard
            label="Motion"
            value={noData ? '—' : (currentData.motion || 'Low')}
            color="#9ca3af"
          />
        </View>

        {/* SpO2 sparkline */}
        <Text style={styles.sectionLabel}>SpO2 trend — last 10 readings</Text>
        <View style={styles.sparkCard}>
          <SparkLine data={noData ? [] : spo2History} />
          <View style={styles.sparkLegend}>
            <Text style={[styles.sparkMin, noData && { color: NO_DATA_COLOR }]}>
              Min: {sparkMin == null ? '—' : `${sparkMin}%`}
            </Text>
            <Text style={[styles.sparkMax, noData && { color: NO_DATA_COLOR }]}>
              Max: {sparkMax == null ? '—' : `${sparkMax}%`}
            </Text>
          </View>
        </View>

        {/* Alert box — only when Critical */}
        {currentData.tier === 'Critical' && (
          <View style={styles.alertBox}>
            <Text style={styles.alertTitle}>Immediate alert sent</Text>
            <Text style={styles.alertBody}>
              SpO2 dropped to {currentData.spo2}% at {currentData.timestamp}.
              Sent with the highest delivery reliability.
            </Text>
          </View>
        )}

        {/* AI sleep assessment (AI module, post-night, separate from QoS).
            Band values are what the user reads; the wording is centralized. */}
        <Text style={styles.sectionLabel}>AI sleep assessment</Text>
        <View style={styles.assessmentCard}>
          <Text style={styles.assessmentValue}>
            {aiBandLabel(aiRecommendation?.band)}
          </Text>
          {/* Inline note under the indicator (research tier, not a diagnosis) */}
          <Text style={styles.inlineNote}>
            {aiRecommendation?.band
              ? DISCLAIMER.inlineNote
              : DISCLAIMER.awaiting}
          </Text>
          {aiRecommendation?.limitedData && (
            <View style={styles.limitedDataBox}>
              <Text style={styles.limitedDataText}>{DISCLAIMER.limitedDataNote}</Text>
            </View>
          )}
        </View>

        {/* Always-visible footer — research prototype, guidance only */}
        <View style={styles.disclaimerFooter}>
          <Text style={styles.disclaimerFooterText}>{DISCLAIMER.footer}</Text>
        </View>

      </ScrollView>
    </SafeAreaView>
  );
}

function rangeText(metric) {
  return [metric.min, metric.avg, metric.max]
    .map((value) => (value == null ? DAY_TEXT.emptyValue : value))
    .join(DAY_TEXT.rangeSeparator);
}

function SparkLine({ data }) {
  const max   = Math.max(...data);
  const min   = Math.min(...data);
  const range = max - min || 1;

  return (
    <View style={spark.container}>
      {data.map((val, i) => {
        const heightPct = ((val - min) / range) * 100;
        const barColor  = val < 90 ? '#ef4444'
                        : val < 95 ? '#f59e0b' : '#4ade80';
        return (
          <View key={i} style={spark.barWrap}>
            <View style={[spark.bar, {
              height:          `${Math.max(heightPct, 10)}%`,
              backgroundColor: barColor,
            }]} />
          </View>
        );
      })}
    </View>
  );
}

const styles = StyleSheet.create({
  container:   { flex: 1, backgroundColor: '#0a0a0f' },
  scroll:      { padding: 20, paddingBottom: 40 },
  header:      { marginBottom: 16 },
  appTitle:    { fontSize: 26, fontWeight: '700', color: '#fff', marginBottom: 4 },
  liveRow:     { flexDirection: 'row', alignItems: 'center', gap: 6 },
  liveDot:     { width: 7, height: 7, borderRadius: 4 },
  liveText:    { fontSize: 12, color: '#555' },
  connWrap:    { marginBottom: 12 },
  connPill:    {
    flexDirection: 'row', alignItems: 'center', gap: 6,
    alignSelf: 'flex-start',
    borderRadius: 12, paddingVertical: 4, paddingHorizontal: 10,
    borderWidth: 0.5, borderColor: '#1e1e30',
  },
  connPillOn:  { backgroundColor: '#0a2010' },
  connPillOff: { backgroundColor: '#3d1010' },
  connDot:     { width: 7, height: 7, borderRadius: 4 },
  connText:    { fontSize: 11, fontWeight: '600' },
  connHint:    { fontSize: 11, color: '#6b7280', marginTop: 4 },
  tierCard:    {
    borderRadius: 14, borderWidth: 1, padding: 16,
    marginBottom: 10, flexDirection: 'row',
    justifyContent: 'space-between', alignItems: 'center',
  },
  tierLabel:   { fontSize: 13, fontWeight: '700', flex: 1 },
  tierTime:    { fontSize: 12, opacity: 0.7 },
  reasonText:  { fontSize: 11, color: '#555', marginBottom: 16, fontStyle: 'italic' },
  dayCard: {
    backgroundColor: '#13131f', borderRadius: 12,
    padding: 14, marginBottom: 22,
    borderWidth: 0.5, borderColor: '#1e1e30',
  },
  dayEmptyText: { fontSize: 12 },
  dayTotal: { fontSize: 12, color: '#9ca3af', fontWeight: '600', marginBottom: 8 },
  dayTierRow: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  dayTierChip: {
    flexDirection: 'row', alignItems: 'center', gap: 4,
    borderRadius: 8, borderWidth: 0.5,
    paddingVertical: 2, paddingHorizontal: 6,
  },
  dayTierCount: { fontSize: 12, fontWeight: '700' },
  dayTierLabel: { fontSize: 10, color: '#9ca3af' },
  dayVitals: {
    marginTop: 10, paddingTop: 10,
    borderTopWidth: 0.5, borderTopColor: '#1e1e30',
    gap: 6,
  },
  dayVitalRow: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' },
  dayVitalLabel: { fontSize: 11, color: '#9ca3af' },
  dayVitalValue: { fontSize: 11, color: '#fff' },
  assessmentCard: {
    backgroundColor: '#13131f', borderRadius: 12,
    padding: 14, marginBottom: 12,
    borderWidth: 0.5, borderColor: '#1e1e30',
  },
  assessmentValue: { fontSize: 15, color: '#818cf8', fontWeight: '600' },
  limitedDataBox: {
    marginTop: 10, backgroundColor: '#2d1f07',
    borderRadius: 8, borderWidth: 1, borderColor: '#78350f',
    paddingVertical: 8, paddingHorizontal: 10,
  },
  limitedDataText: { fontSize: 11, color: '#fbbf24', lineHeight: 16 },
  inlineNote:  { fontSize: 10, color: '#555', marginTop: 8, fontStyle: 'italic', lineHeight: 15 },
  sectionLabel:{ fontSize: 11, color: '#555', marginBottom: 10,
                 letterSpacing: 0.5, textTransform: 'uppercase' },
  grid:        { flexDirection: 'row', flexWrap: 'wrap', gap: 10, marginBottom: 22 },
  sparkCard:   {
    backgroundColor: '#0d0d18', borderRadius: 12,
    padding: 14, marginBottom: 16,
    borderWidth: 0.5, borderColor: '#1e1e30',
  },
  sparkLegend: { flexDirection: 'row', justifyContent: 'space-between', marginTop: 8 },
  sparkMin:    { fontSize: 11, color: '#f87171' },
  sparkMax:    { fontSize: 11, color: '#4ade80' },
  alertBox:    {
    backgroundColor: '#1a0a0a', borderRadius: 12,
    padding: 14, borderWidth: 1,
    borderColor: '#7f1d1d', marginBottom: 16,
  },
  alertTitle:  { fontSize: 13, color: '#f87171', fontWeight: '700', marginBottom: 4 },
  alertBody:   { fontSize: 12, color: '#888', lineHeight: 18 },
  disclaimerFooter: {
    marginTop: 16, paddingTop: 12,
    borderTopWidth: 0.5, borderTopColor: '#1e1e30',
  },
  disclaimerFooterText: {
    fontSize: 10, color: '#4b5563', textAlign: 'center', lineHeight: 15,
  },
});

const spark = StyleSheet.create({
  container: {
    flexDirection: 'row', alignItems: 'flex-end',
    height: 52, gap: 4,
  },
  barWrap: { flex: 1, height: '100%', justifyContent: 'flex-end' },
  bar:     { borderRadius: 3, minHeight: 4 },
});