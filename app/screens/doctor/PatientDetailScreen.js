import { useState } from 'react';
import { View, Text, ScrollView, TouchableOpacity, ActivityIndicator, StyleSheet, ToastAndroid, Alert } from 'react-native';
import * as Clipboard from 'expo-clipboard';
import { MaterialCommunityIcons } from '@expo/vector-icons';
import VitalCard from '../../components/VitalCard';
import ReportExportSheet from '../../components/ReportExportSheet';
import { useSleep } from '../../context/SleepContext';
import { useNow } from '../../hooks/useNow';
import { pickLiveDevice } from './rosterLive';
import { buildSleepReportPdf, exportSleepReport } from '../../services/exportSessionReport';
import { buildPatternReportPdf, exportPatternReport } from '../../services/exportPatternReport';
import { canSaveToDevice, savePdfToDevice, SaveCancelledError } from '../../services/saveToDevice';
import { tierLongLabel, tierShortLabel, aiBandLabel, OFFLINE_TIER_LABEL, topicDisplayLabel, EXPORT_SHEET_TEXT, DISCLAIMER } from '../../config/displayText';

const TIER_CONFIG = {
  Critical:   { bg: '#3d1010', text: '#f87171', border: '#7f1d1d',
                label: tierLongLabel('Critical'),    dot: '#ef4444' },
  Important:  { bg: '#2d1f07', text: '#fbbf24', border: '#78350f',
                label: tierLongLabel('Important'),   dot: '#f59e0b' },
  Normal:     { bg: '#0a2010', text: '#4ade80', border: '#14532d',
                label: tierLongLabel('Normal'),      dot: '#22c55e' },
};

const HISTORY_TYPE_CONFIG = {
  Diagnosis:    { bg: '#1a1a3a', border: '#2a2a5a', text: '#818cf8' },
  Medication:   { bg: '#2d1f07', border: '#78350f', text: '#fbbf24' },
  'Lab Result': { bg: '#0a2010', border: '#14532d', text: '#4ade80' },
};

// Non-live records carry no current severity — show a neutral offline state instead of deriving one.
const OFFLINE_TIER = { bg: '#13131f', border: '#2a2a4a', text: '#9ca3af',
                       dot: '#6b7280', label: OFFLINE_TIER_LABEL };

const RECORD_COLOR = '#9ca3af';   // neutral grey for non-live (record) values

const EMPTY_SESSION_STATS = {
  critical:   0,
  important:  0,
  normal:     0,
  background: 0,
  total:      0,
};

const EMPTY_CURRENT_DATA = {
  tier:        'Normal',
  spo2:        0,
  heartRate:   0,
  hrv:         0,
  motion:      0,
  timestamp:   '--:-- --',
  lastUpdated: 'Waiting...',
  reason:      '',
};

function deriveTier(spo2) {
  if (spo2 < 90) return 'Critical';
  if (spo2 < 95) return 'Important';
  return 'Normal';
}

function computeBmi(weight, height) {
  const h = height / 100;
  return (weight / (h * h)).toFixed(1);
}

function bmiColor(bmi) {
  const b = parseFloat(bmi);
  if (b < 18.5) return '#fbbf24';
  if (b < 25)   return '#4ade80';
  if (b < 30)   return '#fbbf24';
  return '#f87171';
}

function MedicalHistoryItem({ record }) {
  const cfg = HISTORY_TYPE_CONFIG[record.type] || HISTORY_TYPE_CONFIG.Diagnosis;
  return (
    <View style={histStyles.item}>
      <View style={histStyles.topRow}>
        <Text style={histStyles.date}>{record.date}</Text>
        <View style={[histStyles.typeBadge, { backgroundColor: cfg.bg, borderColor: cfg.border }]}>
          <Text style={[histStyles.typeText, { color: cfg.text }]}>{record.type}</Text>
        </View>
      </View>
      <Text style={histStyles.note}>{record.note}</Text>
      <Text style={histStyles.doctor}>{record.doctor}</Text>
    </View>
  );
}

export default function PatientDetailScreen({ route }) {
  const { patient } = route.params;
  const { deviceSnapshots, patientStates, aiRecommendations } = useSleep();
  const [busyKey, setBusyKey] = useState(null); // '<report>-<share|save>' | null
  const [exportPickerOpen, setExportPickerOpen] = useState(false);
  const [idCopied, setIdCopied] = useState(false);
  const now = useNow();

  // Same registry join as the roster card: any bound device streaming makes the
  // detail header live; the freshest snapshot overlays its vitals.
  const snapshot = pickLiveDevice(patient, deviceSnapshots, now);
  const isLive   = !!snapshot;

  // Live state is scoped to this patient's streaming device — never the global
  // single-stream values, which another concurrent publisher would overwrite.
  const liveState = isLive
    ? (snapshot.patientId && patientStates[snapshot.patientId])
      || (snapshot.deviceId && patientStates[snapshot.deviceId])
      || null
    : null;

  // Roster rows can carry null readings — '--' beats "undefined%" on the cards.
  const spo2 = isLive && snapshot.spo2 != null ? Math.round(snapshot.spo2) : patient.lastSpo2;
  const hr   = isLive && snapshot.heartRate != null ? Math.round(snapshot.heartRate) : patient.lastHr;
  const criticalCount = isLive
    ? (liveState?.sessionStats?.critical ?? 0)
    : patient.criticalEvents;

  // Live: payload tier when valid, else derived from live SpO2. Not live: no severity is measured → offline banner.
  const tierKey  = isLive && TIER_CONFIG[snapshot.tier] ? snapshot.tier : deriveTier(spo2);
  const tier     = isLive ? TIER_CONFIG[tierKey] : OFFLINE_TIER;

  const spo2Color = !isLive ? RECORD_COLOR
                  : spo2 == null ? RECORD_COLOR
                  : spo2 < 90 ? '#f87171'
                  : spo2 < 95 ? '#fbbf24' : '#4ade80';
  const hrColor   = !isLive ? RECORD_COLOR
                  : hr == null ? RECORD_COLOR
                  : hr < 40 || hr > 100 ? '#f87171' : '#4ade80';
  // Roster rows carry no weight/height — BMI renders '—' instead of NaN.
  const hasBodyMetrics = patient.weight != null && patient.height != null;
  const bmi       = hasBodyMetrics ? computeBmi(patient.weight, patient.height) : null;
  // Chip shows only the UUID tail; the clipboard below always gets the full value.
  const idShort   = patient.id ? `ID …${patient.id.slice(-4)}` : null;
  const reportPatientId = patient.id || patient.patientId || null;
  // One chip per unified watch; fall back to flat device rows against an older API.
  const watchChips = (patient.watches || []).length > 0
    ? patient.watches.map(w => ({ key: w.watch_id, label: w.display_name || 'Watch' }))
    : (patient.devices || []).map(d => ({ key: d.device_id, label: d.display_name || d.device_id }));

  // Reuses the patient-side session report; it can only cover this patient if
  // they streamed during this app run, so the row stays disabled otherwise.
  const canExport = !!snapshot;

  // Nightly pattern band is stored per payload patientId (the account UUID,
  // which roster rows carry as `id`; `patientId` is kept as a mock fallback).
  const recommendation = aiRecommendations[patient.id]
    || (patient.patientId ? aiRecommendations[patient.patientId] : null)
    || (snapshot?.patientId ? aiRecommendations[snapshot.patientId] : null)
    || null;
  const patternAvailable = !!recommendation?.band;
  const patternLimitedData = !!recommendation?.limitedData;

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

  // The login UUID (AI_DEMO_PATIENT_ID) is configured by copying it from this
  // screen, so the chip keeps the full value on the clipboard, not the short label.
  const copyPatientId = async () => {
    if (!patient.id) return;
    try {
      await Clipboard.setStringAsync(patient.id);
      setIdCopied(true);
      setTimeout(() => setIdCopied(false), 2000);
    } catch {
      setIdCopied(false);
    }
  };

  const liveReadings = liveState?.sleepTimeline || [];
  const liveTotal = liveState?.sessionStats?.total ?? 0;
  const sessionArgs = {
    scopeLabel: 'Live session',
    windowLabel: '',
    stats: liveState?.sessionStats || EMPTY_SESSION_STATS,
    sessions: [],
    readings: liveReadings,
    truncated: liveReadings.length < liveTotal,
    totalReadings: liveTotal,
    currentData: liveState?.currentData || EMPTY_CURRENT_DATA,
    patientName: patient.name,
    patientId: reportPatientId,
    measuredOnly: false,
  };

  const handleShareSession = () =>
    runExport('session-share', () => exportSleepReport(sessionArgs));

  const handleSaveSession = () =>
    runExport('session-save', saveToDevice(() => buildSleepReportPdf(sessionArgs)));

  const handleSharePattern = () =>
    runExport('pattern-share', () => exportPatternReport({
      payload: recommendation,
      patientName: patient.name,
      patientId: reportPatientId,
    }));

  const handleSavePattern = () =>
    runExport('pattern-save', saveToDevice(() => buildPatternReportPdf({
      payload: recommendation,
      patientName: patient.name,
      patientId: reportPatientId,
    })));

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
      title: EXPORT_SHEET_TEXT.liveSession.title,
      subtitle: EXPORT_SHEET_TEXT.liveSession.subtitle,
      enabled: canExport,
      reason: EXPORT_SHEET_TEXT.liveSession.unavailable,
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
    <ScrollView
      style={styles.root}
      contentContainerStyle={styles.scroll}
      showsVerticalScrollIndicator={false}
    >
      {/* Patient identity — email leads; the UUID shrinks to a copyable tail chip */}
      <View style={styles.identityRow}>
        <View style={styles.avatarWrap}>
          <MaterialCommunityIcons name="account" size={28} color="#818cf8" />
        </View>
        <View style={styles.identityText}>
          <Text style={styles.patientName}>{patient.name}</Text>
          <View style={styles.metaRow}>
            {patient.email ? <Text style={[styles.patientMeta, styles.metaEmail]} numberOfLines={1}>{patient.email}</Text> : null}
            {idShort && (
              <TouchableOpacity style={styles.idChip} onPress={copyPatientId} activeOpacity={0.7}>
                <MaterialCommunityIcons
                  name={idCopied ? 'check' : 'content-copy'}
                  size={12}
                  color={idCopied ? '#4ade80' : '#818cf8'}
                />
                <Text style={[styles.idChipText, idCopied && { color: '#4ade80' }]}>
                  {idCopied ? 'Copied' : idShort}
                </Text>
              </TouchableOpacity>
            )}
          </View>
        </View>
      </View>

      {/* Bound devices — one chip per unified watch, else flat device rows */}
      {watchChips.length > 0 && (
        <View style={styles.deviceChips}>
          {watchChips.map(chip => (
            <View key={chip.key} style={styles.deviceChip}>
              <MaterialCommunityIcons name="watch-variant" size={13} color="#818cf8" />
              <Text style={styles.deviceChipText}>{chip.label}</Text>
            </View>
          ))}
        </View>
      )}

      {/* Tier status card — mirrors HomeScreen */}
      <View style={[styles.tierCard, { backgroundColor: tier.bg, borderColor: tier.border }]}>
        <View style={styles.tierLeft}>
          <View style={[styles.tierDot, { backgroundColor: tier.dot }]} />
          <Text style={[styles.tierLabel, { color: tier.text }]}>{tier.label}</Text>
        </View>
      </View>

      {/* Nightly AI assessment — stored payload; caveat when the quality gate was bypassed */}
      {recommendation?.band && (
        <View style={styles.assessmentWrap}>
          <Text style={styles.sectionLabel}>Nightly AI assessment</Text>
          <View style={styles.assessmentCard}>
            <Text style={styles.assessmentValue}>{aiBandLabel(recommendation.band)}</Text>
            {patternLimitedData && (
              <View style={styles.limitedDataBox}>
                <Text style={styles.limitedDataText}>{DISCLAIMER.limitedDataNote}</Text>
              </View>
            )}
          </View>
        </View>
      )}

      {/* Vitals grid */}
      <Text style={styles.sectionLabel}>{isLive ? 'Live readings' : 'Last recorded readings'}</Text>
      <View style={styles.grid}>
        <VitalCard
          label="SpO2"
          value={`${spo2}%`}
          color={spo2Color}
        />
        <VitalCard
          label="Heart Rate"
          value={`${hr} bpm`}
          color={hrColor}
        />
        <VitalCard
          label={`${tierShortLabel('Critical')} Events`}
          value={criticalCount == null ? '--' : `${criticalCount}`}
          color={!isLive ? RECORD_COLOR : criticalCount > 0 ? '#f87171' : '#4ade80'}
        />
        <VitalCard
          label="Status"
          value={isLive ? 'Live now' : 'Offline'}
          color={isLive ? '#4ade80' : RECORD_COLOR}
        />
      </View>

      {/* Physical metrics — roster rows carry none, so each renders '—' */}
      <Text style={styles.sectionLabel}>Physical metrics</Text>
      <View style={styles.grid}>
        <VitalCard label="Age"    value={patient.age != null ? `${patient.age} yrs` : '—'}   color="#9ca3af" />
        <VitalCard label="Weight" value={patient.weight != null ? `${patient.weight} kg` : '—'}  color="#9ca3af" />
        <VitalCard label="Height" value={patient.height != null ? `${patient.height} cm` : '—'}  color="#9ca3af" />
        <VitalCard label="BMI"    value={bmi == null ? '—' : bmi}  color={bmi == null ? '#9ca3af' : isLive ? bmiColor(bmi) : RECORD_COLOR} />
      </View>

      {/* Medical history — the roster does not include history records */}
      <Text style={styles.sectionLabel}>Medical history</Text>
      <View style={{ marginBottom: 22 }}>
        {(patient.medicalHistory || []).map(r => (
          <MedicalHistoryItem key={r.id} record={r} />
        ))}
        {(patient.medicalHistory || []).length === 0 && (
          <Text style={styles.historyEmpty}>No medical history on record</Text>
        )}
      </View>

      {/* Critical events callout */}
      {isLive && criticalCount > 0 && (
        <View style={styles.alertBox}>
          <MaterialCommunityIcons name="alert-circle" size={16} color="#f87171" />
          <View style={{ flex: 1 }}>
            <Text style={styles.alertTitle}>
              {criticalCount} {tierShortLabel('Critical').toLowerCase()} event{criticalCount > 1 ? 's' : ''} recorded
            </Text>
            <Text style={styles.alertBody}>
              SpO2 dropped below threshold during this session. Review MQTT alert log for timestamps.
            </Text>
          </View>
        </View>
      )}

      {/* Report exports — one button opens the picker sheet (session /
          nightly pattern); disabled when neither report has data yet */}
      <TouchableOpacity
        style={[styles.exportBtn, (busyKey || (!canExport && !patternAvailable)) && styles.exportBtnDisabled]}
        onPress={openExportSheet}
        disabled={!!busyKey || (!canExport && !patternAvailable)}
        activeOpacity={0.75}
      >
        {busyKey
          ? <ActivityIndicator size="small" color="#818cf8" />
          : <MaterialCommunityIcons
              name="file-pdf-box"
              size={18}
              color={canExport || patternAvailable ? '#818cf8' : '#444'}
            />
        }
        <Text
          style={[
            styles.exportText,
            !canExport && !patternAvailable && { color: '#444' },
          ]}
        >
          {busyKey
            ? 'Exporting...'
            : canExport
              ? (isLive ? 'Export PDF' : 'Export PDF (last session)')
              : patternAvailable
                ? 'Export PDF (nightly)'
                : 'No session to export'}
        </Text>
      </TouchableOpacity>

      {/* MQTT topic row — real topic stays; display name is centralized */}
      <View style={styles.mqttRow}>
        <Text style={styles.mqttLabel}>MQTT topic</Text>
        <Text style={styles.mqttTopic}>{isLive && snapshot.topic ? topicDisplayLabel(snapshot.topic) : 'no live session'}</Text>
      </View>

      {/* Live / static notice */}
      <View style={styles.phaseNotice}>
        <MaterialCommunityIcons
          name={isLive ? 'access-point' : 'information-outline'}
          size={14}
          color={isLive ? '#4ade80' : '#444'}
        />
        <Text style={[styles.phaseText, isLive && { color: '#4ade80' }]}>
          {isLive
            ? 'Streaming live from the MQTT broker'
            : patient.patientId
              ? 'No live session — showing the last recorded readings'
              : (patient.devices || []).length > 0
                ? 'No live session — readings come from the bound watch'
                : 'No device bound yet — ask the patient to connect a watch'}
        </Text>
      </View>

      {/* Which PDF to export: live session or nightly pattern report */}
      <ReportExportSheet
        visible={exportPickerOpen}
        onClose={() => setExportPickerOpen(false)}
        rows={exportRows}
      />
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  root:   { flex: 1, backgroundColor: '#0a0a0f' },
  scroll: { padding: 20, paddingBottom: 48 },

  identityRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 14,
    marginBottom: 20,
  },
  avatarWrap: {
    width: 52,
    height: 52,
    borderRadius: 16,
    backgroundColor: '#13132a',
    borderWidth: 1,
    borderColor: '#2a2a4a',
    alignItems: 'center',
    justifyContent: 'center',
  },
  patientName: {
    fontSize: 20,
    fontWeight: '700',
    color: '#e2e8f0',
  },
  identityText: {
    flex: 1,
  },
  metaRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    marginTop: 3,
  },
  metaEmail: {
    flex: 1,
  },
  patientMeta: {
    fontSize: 12,
    color: '#555',
  },
  idChip: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
    backgroundColor: '#13132a',
    borderRadius: 20,
    borderWidth: 1,
    borderColor: '#2a2a4a',
    paddingHorizontal: 8,
    paddingVertical: 3,
  },
  idChipText: {
    fontSize: 11,
    color: '#818cf8',
    fontWeight: '500',
  },
  deviceChips: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
    marginBottom: 16,
  },
  deviceChip: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 5,
    backgroundColor: '#13132a',
    borderRadius: 20,
    borderWidth: 1,
    borderColor: '#2a2a4a',
    paddingHorizontal: 10,
    paddingVertical: 5,
  },
  deviceChipText: {
    fontSize: 11,
    color: '#818cf8',
    fontWeight: '500',
  },
  historyEmpty: {
    fontSize: 13,
    color: '#555',
    fontStyle: 'italic',
  },

  tierCard: {
    borderRadius: 14,
    borderWidth: 1,
    padding: 14,
    marginBottom: 22,
  },
  tierLeft: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  tierDot: {
    width: 8,
    height: 8,
    borderRadius: 4,
  },
  tierLabel: {
    fontSize: 13,
    fontWeight: '700',
  },

  assessmentWrap: {
    marginBottom: 22,
  },
  assessmentCard: {
    backgroundColor: '#13131f',
    borderRadius: 12,
    padding: 14,
    borderWidth: 0.5,
    borderColor: '#1e1e30',
  },
  assessmentValue: {
    fontSize: 15,
    color: '#818cf8',
    fontWeight: '600',
  },
  limitedDataBox: {
    marginTop: 10,
    backgroundColor: '#2d1f07',
    borderRadius: 8,
    borderWidth: 1,
    borderColor: '#78350f',
    paddingVertical: 8,
    paddingHorizontal: 10,
  },
  limitedDataText: {
    fontSize: 11,
    color: '#fbbf24',
    lineHeight: 16,
  },

  sectionLabel: {
    fontSize: 11,
    color: '#555',
    marginBottom: 10,
    letterSpacing: 0.5,
    textTransform: 'uppercase',
  },
  grid: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 10,
    marginBottom: 22,
  },

  alertBox: {
    flexDirection: 'row',
    gap: 10,
    backgroundColor: '#1a0a0a',
    borderRadius: 12,
    padding: 14,
    borderWidth: 1,
    borderColor: '#7f1d1d',
    marginBottom: 16,
    alignItems: 'flex-start',
  },
  alertTitle: {
    fontSize: 13,
    color: '#f87171',
    fontWeight: '700',
    marginBottom: 4,
  },
  alertBody: {
    fontSize: 12,
    color: '#888',
    lineHeight: 18,
  },

  exportBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: 8,
    backgroundColor: '#13131f',
    borderWidth: 1,
    borderColor: '#2a2a4a',
    borderRadius: 10,
    paddingVertical: 12,
    marginBottom: 16,
  },
  exportBtnDisabled: {
    opacity: 0.5,
  },
  exportText: {
    fontSize: 13,
    fontWeight: '600',
    color: '#818cf8',
  },

  mqttRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    backgroundColor: '#13131f',
    borderRadius: 10,
    padding: 12,
    borderWidth: 0.5,
    borderColor: '#1e1e30',
    marginBottom: 24,
  },
  mqttLabel: { fontSize: 12, color: '#555' },
  mqttTopic: { fontSize: 12, color: '#818cf8', fontWeight: '600' },

  phaseNotice: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    justifyContent: 'center',
  },
  phaseText: {
    fontSize: 12,
    color: '#444',
    fontStyle: 'italic',
  },
});

const histStyles = StyleSheet.create({
  item: {
    backgroundColor: '#0d0d18',
    borderRadius: 12,
    borderWidth: 0.5,
    borderColor: '#1e1e30',
    padding: 14,
    marginBottom: 10,
  },
  topRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 8,
  },
  date: {
    fontSize: 12,
    color: '#555',
  },
  typeBadge: {
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 6,
    borderWidth: 1,
  },
  typeText: {
    fontSize: 10,
    fontWeight: '600',
    letterSpacing: 0.3,
  },
  note: {
    fontSize: 13,
    color: '#c4c4d4',
    lineHeight: 19,
    marginBottom: 6,
  },
  doctor: {
    fontSize: 11,
    color: '#444',
  },
});
