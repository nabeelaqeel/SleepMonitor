import { useCallback, useState } from 'react';
import { View, Text, StyleSheet } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useFocusEffect } from '@react-navigation/native';
import EventLog from '../../components/EventLog';
import { useSleep, PATIENT_LIVE_WINDOW_MS } from '../../context/SleepContext';
import { useNow } from '../../hooks/useNow';
import { useRoster } from './rosterLive';
import { mergeAlerts, eventPatientLabel } from './alertHistory';
import { fetchAlertHistory } from '../../auth/apiAuth';
import { alertSubtitleCounts } from '../../config/displayText';

// The doctor's alert inbox: persisted history (GET /alerts) merged with the
// live eventLog, labelled per patient — the row's patientId/deviceId joins
// back to the roster, and per-stream counts come from each patient's state.
export default function DoctorAlertsScreen() {
  const { eventLog, patientStates } = useSleep();
  const now = useNow();
  const roster = useRoster();

  // Persisted alert history. null = first fetch still in flight or it failed —
  // the screen then shows the live log alone, as before (degrade, never block).
  const [history, setHistory] = useState(null);

  useFocusEffect(useCallback(() => {
    let cancelled = false;
    fetchAlertHistory()
      .then(rows => { if (!cancelled) setHistory(rows); })
      .catch(() => { /* keep whatever history we have; live rows still show */ });
    return () => { cancelled = true; };
  }, []));

  const streams = Object.values(patientStates).map(st => {
    const rosterPatient = (st.patientId && roster.find(p => p.id === st.patientId))
      || (st.deviceId && roster.find(p => (p.devices || []).some(d => d.device_id === st.deviceId)))
      || null;
    return {
      key:       st.patientId || st.deviceId || 'unattributed',
      label:     rosterPatient ? rosterPatient.name : (st.deviceId || 'Unbound device'),
      deviceId:  st.deviceId || null,
      live:      (now - st.lastSeen) < PATIENT_LIVE_WINDOW_MS,
      lastSeen:  st.lastSeen,
      critical:  st.sessionStats?.critical || 0,
      important: st.sessionStats?.important || 0,
    };
  });

  const liveStreams = streams
    .filter(s => s.live)
    .sort((a, b) => b.lastSeen - a.lastSeen);
  const visibleStreams = liveStreams.length
    ? liveStreams
    : (streams.length
        ? [streams.reduce((a, b) => (b.lastSeen >= a.lastSeen ? b : a))]
        : []);

  const events = mergeAlerts(eventLog, history, roster);

  return (
    <SafeAreaView style={styles.container}>
      <View style={styles.header}>
        <Text style={styles.title}>Alerts</Text>
        {visibleStreams.length > 0 ? visibleStreams.map(s => (
          <View key={s.key} style={styles.sessionRow}>
            <View style={[styles.sessionDot, { backgroundColor: s.live ? '#22c55e' : '#6b7280' }]} />
            <Text style={styles.sessionText}>
              {`${s.live ? 'Live session' : 'Session ended'} — ${s.label}`
                + `${s.deviceId ? ` · ${s.deviceId}` : ''}`
                + ` · ${alertSubtitleCounts(s.critical, s.important)}`}
            </Text>
          </View>
        )) : (
          <Text style={styles.subtitle}>{alertSubtitleCounts(0, 0)}</Text>
        )}
      </View>

      <EventLog
        events={events}
        patientLabel={event => eventPatientLabel(event, roster)}
        emptyMessage="No alerts recorded yet — Critical/Important events appear here."
      />
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  container:   { flex: 1, backgroundColor: '#0a0a0f' },
  header:      { paddingHorizontal: 20, paddingTop: 20, paddingBottom: 12 },
  title:       { fontSize: 26, fontWeight: '700', color: '#fff', marginBottom: 4 },
  subtitle:    { fontSize: 13, color: '#555' },
  sessionRow:  { flexDirection: 'row', alignItems: 'center', gap: 6, marginTop: 6 },
  sessionDot:  { width: 7, height: 7, borderRadius: 4 },
  sessionText: { fontSize: 12, color: '#888', flex: 1 },
});
