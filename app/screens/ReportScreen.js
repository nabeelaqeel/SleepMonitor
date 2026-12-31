import {
  View, Text, StyleSheet,
  ScrollView, TouchableOpacity, ActivityIndicator, ToastAndroid, Alert,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { MaterialCommunityIcons } from '@expo/vector-icons';
import { useCallback, useState } from 'react';
import { useFocusEffect } from '@react-navigation/native';
import { useSleep } from '../context/SleepContext';
import { buildSleepReportPdf, exportSleepReport } from '../services/exportSessionReport';
import { buildPatternReportPdf, exportPatternReport } from '../services/exportPatternReport';
import { canSaveToDevice, savePdfToDevice, SaveCancelledError } from '../services/saveToDevice';
import ReportExportSheet from '../components/ReportExportSheet';
import { tierShortLabel, EXPORT_SHEET_TEXT, DISCLAIMER, DAY_TEXT } from '../config/displayText';

export default function ReportScreen() {
  const { currentData, aiRecommendation, patientId, daySummary, refreshDaySummary } = useSleep();
  const [exportPickerOpen, setExportPickerOpen] = useState(false);
  const [busyKey, setBusyKey] = useState(null); // '<report>-<share|save>' | null

  useFocusEffect(
    useCallback(() => {
      refreshDaySummary();
    }, [refreshDaySummary])
  );

  // Same empty-state rule as HomeScreen: before the first own-patient reading
  // the "current" cards must not show the SleepContext placeholder as real.
  const noData = currentData.lastUpdated === 'Waiting...';

  const dayStats = daySummary.stats;
  const total = dayStats.total || 1;

  const hrVitals = daySummary.vitals?.heartRate || {};
  const hrMin = hrVitals.min ?? '--';
  const hrAvg = hrVitals.avg ?? '--';
  const hrMax = hrVitals.max ?? '--';

  const chartReadings = downsample(daySummary.readings, 180);

  // Legend names from the centralized labels; the underlying stats keys stay as-is.
  const tiers = [
    {
      name:    tierShortLabel('Critical'),
      color:   '#ef4444',
      count:   dayStats.critical,
      pct:     Math.round((dayStats.critical / total) * 100),
    },
    {
      name:    tierShortLabel('Important'),
      color:   '#f59e0b',
      count:   dayStats.important,
      pct:     Math.round((dayStats.important / total) * 100),
    },
    {
      name:    tierShortLabel('Normal'),
      color:   '#22c55e',
      count:   dayStats.normal,
      pct:     Math.round((dayStats.normal / total) * 100),
    },
    {
      name:    tierShortLabel('Background'),
      color:   '#6b7280',
      count:   dayStats.background,
      pct:     Math.round((dayStats.background / total) * 100),
    },
  ];

  // Pattern report exportable only once a recommendation band has arrived.
  const patternAvailable = !!aiRecommendation?.band;
  const patternLimitedData = patternAvailable && !!aiRecommendation?.limitedData;

  function runExport(key, task) {
    if (busyKey) return; // one export at a time — the shared busyKey would race otherwise
    setBusyKey(key);
    // Sheet stays open so the tapped action shows its spinner (save may open the
    // folder picker first); closes on finished delivery, stays on errors to retry.
    task().then(() => setExportPickerOpen(false)).catch(e => {
      // Closing the folder picker is a normal "no", not a failure.
      if (e instanceof SaveCancelledError) return;
      console.error(`PDF export failed (${key}):`, e);
      // Idle-restore alone isn't enough — without an alert the user can't tell nothing was saved.
      Alert.alert('Export failed', 'The PDF export did not complete — nothing was saved or shared. Please try again.');
    }).finally(() => setBusyKey(null));
  }

  const saveToDevice = task => async () => {
    const { uri, name } = await task();
    await savePdfToDevice({ uri, baseName: name });
    ToastAndroid.show(EXPORT_SHEET_TEXT.saveToast, ToastAndroid.SHORT);
  };

  const openExportSheet = () => setExportPickerOpen(true);

  // The PDF builders read currentData directly — pass zeros/'—' instead of
  // the SleepContext placeholder when no own reading has arrived yet.
  const dayArgs = {
    scopeLabel: DAY_TEXT.title,
    windowLabel: dayWindowLabel(daySummary.window),
    stats: dayStats,
    vitals: daySummary.vitals,
    sessions: daySummary.sessions,
    readings: daySummary.readings,
    truncated: daySummary.truncated,
    totalReadings: daySummary.totalReadings,
    currentData: noData
      ? { ...currentData, tier: '—', spo2: 0, heartRate: 0 }
      : currentData,
    patientId,
  };

  const handleShareSession = () =>
    runExport('session-share', () => exportSleepReport(dayArgs));

  const handleSaveSession = () =>
    runExport('session-save', saveToDevice(() => buildSleepReportPdf(dayArgs)));

  const handleSharePattern = () =>
    runExport('pattern-share', () => exportPatternReport({ payload: aiRecommendation }));

  const handleSavePattern = () =>
    runExport('pattern-save', saveToDevice(() => buildPatternReportPdf({ payload: aiRecommendation })));

  // Share opens the OS share sheet (all platforms); Save downloads to the granted folder (Android only).
  const deliveryActions = (key, shareOnPress, saveOnPress) => [
    {
      key: 'share',
      icon: 'share-variant',
      label: EXPORT_SHEET_TEXT.actions.share,
      busy: busyKey === `${key}-share`,
      onPress: shareOnPress,
    },
    ...(canSaveToDevice() ? [{
      key: 'save',
      icon: 'download',
      label: EXPORT_SHEET_TEXT.actions.save,
      busy: busyKey === `${key}-save`,
      onPress: saveOnPress,
    }] : []),
  ];

  const exportRows = [
    {
      key: 'session',
      icon: 'clipboard-pulse-outline',
      title: EXPORT_SHEET_TEXT.session.title,
      subtitle: EXPORT_SHEET_TEXT.session.subtitle,
      enabled: dayStats.total > 0,
      reason: EXPORT_SHEET_TEXT.session.unavailable,
      actions: deliveryActions('session', handleShareSession, handleSaveSession),
    },
    {
      key: 'pattern',
      icon: 'moon-waning-crescent',
      title: EXPORT_SHEET_TEXT.pattern.title,
      subtitle: patternLimitedData
        ? EXPORT_SHEET_TEXT.pattern.limitedDataSubtitle
        : EXPORT_SHEET_TEXT.pattern.subtitle,
      enabled: patternAvailable,
      reason: EXPORT_SHEET_TEXT.pattern.unavailable,
      actions: deliveryActions('pattern', handleSharePattern, handleSavePattern),
    },
  ];

  return (
    <SafeAreaView style={styles.container}>
      <ScrollView
        contentContainerStyle={styles.scroll}
        showsVerticalScrollIndicator={false}
      >
        <View style={styles.titleRow}>
          <View>
            <Text style={styles.title}>{EXPORT_SHEET_TEXT.session.title}</Text>
            <Text style={styles.subtitle}>
              {`${DAY_TEXT.title} · ${dayStats.total} ${DAY_TEXT.readingsUnit}`}
            </Text>
          </View>
          <TouchableOpacity
            style={[styles.exportBtn, busyKey && styles.exportBtnDisabled]}
            onPress={openExportSheet}
            disabled={!!busyKey}
            activeOpacity={0.75}
          >
            {busyKey
              ? <ActivityIndicator size="small" color="#818cf8" />
              : <MaterialCommunityIcons name="file-pdf-box" size={18} color="#818cf8" />
            }
            <Text style={styles.exportBtnText}>
              {busyKey ? 'Exporting...' : 'Export PDF'}
            </Text>
          </TouchableOpacity>
        </View>

        {/* Pattern-report availability status may carry a limited-data caveat */}
        {patternLimitedData && (
          <View style={styles.limitedDataBanner}>
            <Text style={styles.limitedDataText}>{DISCLAIMER.limitedDataNote}</Text>
          </View>
        )}

        {/* Summary cards */}
        <View style={styles.grid}>
          <SummaryCard
            label={`${tierShortLabel('Critical')} events`}
            value={dayStats.critical}
            color="#f87171"
          />
          <SummaryCard
            label={`${tierShortLabel('Important')} events`}
            value={dayStats.important}
            color="#fbbf24"
          />
          <SummaryCard
            label="Current SpO2"
            value={noData ? '0%' : `${currentData.spo2}%`}
            color={noData ? '#6b7280' : (currentData.spo2 < 90 ? '#f87171' : '#4ade80')}
          />
          <SummaryCard
            label="Current HR"
            value={noData ? '0 bpm' : `${currentData.heartRate} bpm`}
            color="#9ca3af"
          />
          <SummaryCard
            label="Total readings"
            value={dayStats.total}
            color="#818cf8"
          />
          <SummaryCard
            label="Current tier"
            value={noData ? '—' : tierShortLabel(currentData.tier)}
            color="#818cf8"
          />
        </View>

        {/* Tier distribution bars */}
        <Text style={styles.sectionLabel}>Readings per tier</Text>
        <View style={styles.barsCard}>
          {tiers.map(tier => (
            <TierBar key={tier.name} tier={tier} />
          ))}
        </View>

        {/* Stacked bar */}
        <Text style={styles.sectionLabel}>{DAY_TEXT.title}</Text>
        <View style={styles.stackedCard}>
          <View style={styles.stackedBar}>
            {tiers.map(tier => (
              <View
                key={tier.name}
                style={{
                  width:           `${Math.max(tier.pct, 0)}%`,
                  height:          '100%',
                  backgroundColor: tier.color,
                }}
              />
            ))}
          </View>
          <View style={styles.stackLegend}>
            {tiers.map(t => (
              <View key={t.name} style={styles.legendItem}>
                <View style={[styles.legendDot, { backgroundColor: t.color }]} />
                <Text style={styles.legendText}>{t.name} ({t.pct}%)</Text>
              </View>
            ))}
          </View>
        </View>

        {/* SpO2 today */}
        <Text style={styles.sectionLabel}>{DAY_TEXT.spo2Label}</Text>
        <View style={styles.timelineCard}>
          <TimelineChart
            data={chartReadings}
            valueKey="spo2"
            colorFn={v => v < 90 ? '#ef4444' : v < 95 ? '#f59e0b' : '#4ade80'}
          />
        </View>

        {/* Heart rate today */}
        <Text style={styles.sectionLabel}>{DAY_TEXT.hrLabel}</Text>
        <View style={styles.timelineCard}>
          <View style={{ flexDirection: 'row', justifyContent: 'space-around', marginBottom: 12 }}>
            <Text style={{ fontSize: 12, color: '#555' }}>
              Min <Text style={{ color: '#818cf8' }}>{hrMin}</Text>
            </Text>
            <Text style={{ fontSize: 12, color: '#555' }}>
              Avg <Text style={{ color: '#818cf8' }}>{hrAvg}</Text>
            </Text>
            <Text style={{ fontSize: 12, color: '#555' }}>
              Max <Text style={{ color: '#818cf8' }}>{hrMax}</Text>
            </Text>
          </View>
          <TimelineChart
            data={chartReadings}
            valueKey="heartRate"
            barColor="#818cf8"
          />
        </View>

      </ScrollView>

      {/* Which PDF to export: live session or nightly pattern report */}
      <ReportExportSheet
        visible={exportPickerOpen}
        onClose={() => setExportPickerOpen(false)}
        rows={exportRows}
      />
    </SafeAreaView>
  );
}

// Full-day series is too heavy to render bar-by-bar.
function downsample(rows, max = 180) {
  if (!Array.isArray(rows) || rows.length <= max) return Array.isArray(rows) ? rows : [];
  const step = Math.ceil(rows.length / max);
  const out = [];
  for (let i = 0; i < rows.length; i += step) out.push(rows[i]);
  return out;
}

function clockHm(value) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? null
    : date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function dayWindowLabel(window) {
  const from = clockHm(window?.from);
  const to = clockHm(window?.to);
  return from && to ? `${from} → ${to}` : '';
}

function SummaryCard({ label, value, color }) {
  return (
    <View style={styles.summaryCard}>
      <Text style={styles.summaryLabel}>{label}</Text>
      <Text style={[styles.summaryValue, { color }]}>{value}</Text>
    </View>
  );
}

function TierBar({ tier }) {
  return (
    <View style={styles.barRow}>
      <View style={styles.barMeta}>
        <Text style={[styles.barName, { color: tier.color }]}>{tier.name}</Text>
        <Text style={styles.barTime}>{tier.count} readings ({tier.pct}%)</Text>
      </View>
      <View style={styles.barTrack}>
        <View style={[styles.barFill, {
          width:           `${Math.max(tier.pct, 1)}%`,
          backgroundColor: tier.color,
        }]} />
      </View>
    </View>
  );
}

function TimelineChart({ data, valueKey, colorFn, barColor, height = 80 }) {
  const rows = Array.isArray(data) ? data : [];
  const values = rows
    .map(d => d[valueKey])
    .filter(v => typeof v === 'number' && Number.isFinite(v));
  if (values.length === 0) {
    return (
      <View style={{ height: 80, alignItems: 'center', justifyContent: 'center' }}>
        <Text style={{ fontSize: 12, color: '#555', fontStyle: 'italic' }}>
          Waiting for readings...
        </Text>
      </View>
    );
  }
  const min = values.reduce((a, b) => (b < a ? b : a));
  const max = values.reduce((a, b) => (b > a ? b : a));
  const range = max - min || 1;
  return (
    <ScrollView horizontal showsHorizontalScrollIndicator={false}>
      <View>
        <View style={{ flexDirection: 'row', alignItems: 'flex-end', height }}>
          {rows.map((entry, i) => {
            const val = entry[valueKey];
            const numeric = typeof val === 'number' && Number.isFinite(val);
            const barH = numeric ? ((val - min) / range) * 100 : 0;
            const color = numeric ? (colorFn ? colorFn(val) : barColor) : '#333';
            return (
              <View key={i} style={{ width: 6, marginRight: 2, height: '100%', justifyContent: 'flex-end' }}>
                <View style={{ height: `${Math.max(barH, 8)}%`, backgroundColor: color, borderRadius: 2 }} />
              </View>
            );
          })}
        </View>
        <View style={{ flexDirection: 'row', marginTop: 4 }}>
          {rows.map((entry, i) => (
            <View key={i} style={{ width: 6, marginRight: 2 }}>
              {i % 15 === 0 && (
                <Text style={{ fontSize: 8, color: '#555', width: 36, marginLeft: -15 }} numberOfLines={1}>
                  {entry.time ?? clockHm(entry.ts) ?? '--:-- --'}
                </Text>
              )}
            </View>
          ))}
        </View>
      </View>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  container:    { flex: 1, backgroundColor: '#0a0a0f' },
  scroll:       { padding: 20, paddingBottom: 40 },
  titleRow: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    justifyContent: 'space-between',
    marginBottom: 22,
  },
  title:        { fontSize: 26, fontWeight: '700', color: '#fff', marginBottom: 4 },
  subtitle:     { fontSize: 13, color: '#555' },
  exportBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    backgroundColor: '#13131f',
    borderWidth: 1,
    borderColor: '#2a2a4a',
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 8,
  },
  exportBtnDisabled: {
    opacity: 0.5,
  },
  exportBtnText: {
    fontSize: 12,
    fontWeight: '600',
    color: '#818cf8',
  },
  limitedDataBanner: {
    backgroundColor: '#2d1f07',
    borderRadius: 10,
    borderWidth: 1,
    borderColor: '#78350f',
    paddingVertical: 10,
    paddingHorizontal: 12,
    marginBottom: 18,
  },
  limitedDataText: {
    fontSize: 11,
    color: '#fbbf24',
    lineHeight: 16,
  },
  sectionLabel: {
    fontSize: 11, color: '#555', marginBottom: 10,
    letterSpacing: 0.5, textTransform: 'uppercase',
  },
  grid:         { flexDirection: 'row', flexWrap: 'wrap', gap: 10, marginBottom: 24 },
  summaryCard:  {
    width: '47%', backgroundColor: '#13131f',
    borderRadius: 12, padding: 14,
    borderWidth: 0.5, borderColor: '#1e1e30',
  },
  summaryLabel: { fontSize: 11, color: '#666', marginBottom: 6 },
  summaryValue: { fontSize: 22, fontWeight: '700' },
  barsCard:     {
    backgroundColor: '#13131f', borderRadius: 12,
    padding: 16, marginBottom: 22,
    borderWidth: 0.5, borderColor: '#1e1e30', gap: 14,
  },
  barRow:       { gap: 6 },
  barMeta:      { flexDirection: 'row', justifyContent: 'space-between', marginBottom: 4 },
  barName:      { fontSize: 12, fontWeight: '600' },
  barTime:      { fontSize: 12, color: '#555' },
  barTrack:     { height: 6, backgroundColor: '#1a1a2e', borderRadius: 3, overflow: 'hidden' },
  barFill:      { height: '100%', borderRadius: 3 },
  stackedCard:  {
    backgroundColor: '#13131f', borderRadius: 12,
    padding: 16, marginBottom: 22,
    borderWidth: 0.5, borderColor: '#1e1e30',
  },
  stackedBar:   {
    height: 20, borderRadius: 6,
    flexDirection: 'row', overflow: 'hidden', marginBottom: 12,
  },
  stackLegend:  { flexDirection: 'row', flexWrap: 'wrap', gap: 12 },
  legendItem:   { flexDirection: 'row', alignItems: 'center', gap: 5 },
  legendDot:    { width: 7, height: 7, borderRadius: 4 },
  legendText:   { fontSize: 11, color: '#888' },
  timelineCard: {
    backgroundColor: '#13131f',
    borderRadius: 12,
    padding: 16,
    marginBottom: 22,
    borderWidth: 0.5,
    borderColor: '#1e1e30',
    overflow: 'hidden',
  },
});