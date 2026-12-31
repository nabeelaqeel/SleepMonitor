import Toybox.Application.Properties;
import Toybox.Communications;
import Toybox.Graphics;
import Toybox.Lang;
import Toybox.Math;
import Toybox.Sensor;
import Toybox.SensorHistory;
import Toybox.System;
import Toybox.Time;
import Toybox.Timer;
import Toybox.WatchUi;

class SpikeView extends WatchUi.View {
    private const WINDOW_MS = 60000;
    private const LOG_FLUSH_MS = 30000;
    private const POST_ATTEMPTS = 10;
    private const PROBE_COUNT = 6;

    private var _startMs as Number;
    private var _beats as Number = 0;
    private var _callbacks as Number = 0;
    private var _hdNull as Number = 0;
    private var _hiEmpty as Number = 0;
    private var _rrOkLogged as Boolean = false;
    private var _lastCallbackMs as Number? = null;
    private var _maxGapMs as Number = 0;

    private var _rrValues as Array<Number>;
    private var _rrTimes as Array<Number>;
    private var _rmssdMs as Float = 0.0;
    private var _hrBpm as Float = 0.0;

    // Compact interval log buffer: flushed every LOG_FLUSH_MS to stay inside the
    // 5 KiB device app-log cap on API 5.2 (Venu 3).
    private var _logBuffer as Array<Number>;
    private var _logCbCount as Number = 0;
    private var _lastLogMs as Number;

    private var _txActive as Boolean = false;
    private var _txSeq as Number = 0;
    private var _txSent as Number = 0;
    private var _txOk as Number = 0;
    private var _txLastLatencyMs as Number = 0;
    private var _txMaxLatencyMs as Number = 0;
    private var _txLastCode as Number = 0;
    private var _txStartMs as Number = 0;

    private var _probing as Boolean = false;
    private var _probeIndex as Number = 0;
    private var _probeStartMs as Number = 0;
    private var _probeStatus as String = "";

    private var _spo2Count as Number = 0;
    private var _spo2AgeSec as Number = -1;
    private var _spo2GapSec as Number = -1;
    private var _spo2Error as String = "";

    private var _timer as Timer.Timer? = null;

    public function initialize() {
        WatchUi.View.initialize();
        _startMs = System.getTimer();
        _lastLogMs = _startMs;
        _rrValues = [];
        _rrTimes = [];
        _logBuffer = [];
    }

    public function onShow() as Void {
        if (_timer == null) {
            _timer = new Timer.Timer();
            _timer.start(method(:onTick), 1000, true);
        }
    }

    public function onHide() as Void {
        var timer = _timer;
        if (timer != null) {
            (timer as Timer.Timer).stop();
            _timer = null;
        }
    }

    public function onTick() as Void {
        var now = System.getTimer();
        if (now - _lastLogMs >= LOG_FLUSH_MS) {
            _flushIntervalLog(now);
        }
        WatchUi.requestUpdate();
    }

    public function handleSensorData(data as Sensor.SensorData) as Void {
        var now = System.getTimer();
        _callbacks += 1;
        _logCbCount += 1;

        var last = _lastCallbackMs;
        if (last != null) {
            var gap = now - (last as Number);
            if (gap > _maxGapMs) {
                _maxGapMs = gap;
            }
        }
        _lastCallbackMs = now;

        if (data has :heartRateData) {
            var hrData = data.heartRateData;
            if (hrData != null) {
                var intervals = hrData.heartBeatIntervals;
                if (intervals == null || intervals.size() == 0) {
                    _hiEmpty += 1;
                } else {
                    var firstRr = 0;
                    for (var i = 0; i < intervals.size(); i++) {
                        var rr = intervals[i];
                        if (rr != null && rr > 0) {
                            if (firstRr == 0) {
                                firstRr = rr;
                            }
                            _beats += 1;
                            _rrValues.add(rr);
                            _rrTimes.add(now);
                            _logBuffer.add(rr);
                        }
                    }
                    if (!_rrOkLogged) {
                        _rrOkLogged = true;
                        System.println(Lang.format("RROK t=$1$s n=$2$ first=$3$", [_elapsedSec(), intervals.size(), firstRr]));
                    }
                }
            } else {
                _hdNull += 1;
            }
        } else {
            _hdNull += 1;
        }

        _pruneAndCompute(now);
        WatchUi.requestUpdate();
    }

    private function _pruneAndCompute(now as Number) as Void {
        var drop = 0;
        while (drop < _rrTimes.size() && (now - _rrTimes[drop]) > WINDOW_MS) {
            drop += 1;
        }
        if (drop > 0) {
            var keep = _rrValues.size() - drop;
            var newValues = new Array<Number>[keep];
            var newTimes = new Array<Number>[keep];
            for (var i = 0; i < keep; i++) {
                newValues[i] = _rrValues[i + drop];
                newTimes[i] = _rrTimes[i + drop];
            }
            _rrValues = newValues;
            _rrTimes = newTimes;
        }

        var n = _rrValues.size();
        if (n == 0) {
            _rmssdMs = 0.0;
            _hrBpm = 0.0;
            return;
        }
        if (n == 1) {
            _rmssdMs = 0.0;
            _hrBpm = 60000.0 / _rrValues[0].toFloat();
            return;
        }

        var sum = 0.0;
        var sumSq = 0.0;
        for (var i = 0; i < n; i++) {
            sum += _rrValues[i].toFloat();
            if (i > 0) {
                var diff = (_rrValues[i] - _rrValues[i - 1]).toFloat();
                sumSq += diff * diff;
            }
        }
        var mean = sum / n.toFloat();
        _hrBpm = 60000.0 / mean;
        _rmssdMs = Math.sqrt(sumSq / (n - 1).toFloat()).toFloat();
    }

    private function _flushIntervalLog(now as Number) as Void {
        var elapsedSec = ((now - _startMs).toFloat() / 1000.0).format("%.0f");
        var rrText = "";
        for (var i = 0; i < _logBuffer.size(); i++) {
            if (i > 0) {
                rrText += " ";
            }
            rrText += _logBuffer[i].format("%d");
        }
        if (rrText.length() == 0) {
            rrText = "-";
        }
        var batText = System.getSystemStats().battery.format("%.1f");
        System.println(Lang.format("RRLOG t=$1$s cb=$2$ bat=$3$s hdn=$4$ hie=$5$ rr=$6$", [elapsedSec, _logCbCount, batText, _hdNull, _hiEmpty, rrText]));
        _logBuffer = [];
        _logCbCount = 0;
        _lastLogMs = now;
    }

    public function startPostBurst() as Void {
        if (_txActive || _probing) {
            return;
        }
        _txActive = true;
        _txSeq += 1;
        _txSent = 0;
        _txOk = 0;
        _txLastLatencyMs = 0;
        _txMaxLatencyMs = 0;
        _txLastCode = 0;
        System.println(Lang.format("POSTBURST t=$1$s seq=$2$", [_elapsedSec(), _txSeq]));
        _sendNextPost();
    }

    private function _sendNextPost() as Void {
        if (_txSent >= POST_ATTEMPTS) {
            _txActive = false;
            WatchUi.requestUpdate();
            return;
        }

        var endpoint = "";
        try {
            endpoint = Properties.getValue("endpoint") as String;
        } catch (e) {
            _txActive = false;
            System.println("POSTERR " + e.getErrorMessage());
            WatchUi.requestUpdate();
            return;
        }
        if (endpoint.length() == 0) {
            _txActive = false;
            System.println("POSTERR empty endpoint");
            WatchUi.requestUpdate();
            return;
        }

        _txSent += 1;
        _txStartMs = System.getTimer();
        var body = _buildBody(_txStartMs - _startMs);
        // v6: custom Content-Type header + :body returns code 0 on Venu 3
        // (POSTBODYH 0 vs POSTBODYNH 200); omit :headers.
        var options = {
            :method => Communications.HTTP_REQUEST_METHOD_POST,
            :body => body,
            :responseType => Communications.HTTP_RESPONSE_CONTENT_TYPE_JSON
        };
        try {
            Communications.makeWebRequest(endpoint, null, options, method(:onWebResponse));
        } catch (e) {
            _txActive = false;
            _txLastLatencyMs = System.getTimer() - _txStartMs;
            _txLastCode = -1;
            System.println(Lang.format("POSTERR t=$1$s n=$2$ $3$", [_elapsedSec(), _txSent, e.getErrorMessage()]));
        }
        WatchUi.requestUpdate();
    }

    public function onWebResponse(responseCode as Number, data as Communications.ContentType or Null) as Void {
        var elapsed = System.getTimer() - _txStartMs;
        _txLastLatencyMs = elapsed;
        _txLastCode = responseCode;
        if (elapsed > _txMaxLatencyMs) {
            _txMaxLatencyMs = elapsed;
        }
        if (responseCode >= 200 && responseCode < 300) {
            _txOk += 1;
        }
        System.println(Lang.format("POST t=$1$s n=$2$ code=$3$ ms=$4$", [_elapsedSec(), _txSent, responseCode, elapsed]));
        if (_txSent < POST_ATTEMPTS) {
            _sendNextPost();
        } else {
            _txActive = false;
        }
        WatchUi.requestUpdate();
    }

    private function _buildBody(elapsedMs as Number) as String {
        return Lang.format(
            "{\"seq\":$1$,\"elapsedMs\":$2$,\"beats\":$3$,\"callbacks\":$4$,\"maxGapMs\":$5$,\"hrBpm\":$6$,\"rmssdMs\":$7$,\"spo2Samples\":$8$}",
            [_txSeq, elapsedMs, _beats, _callbacks, _maxGapMs, _hrBpm.format("%.1f"), _rmssdMs.format("%.1f"), _spo2Count]
        );
    }

    // v4 diagnostic: isolate whether any makeWebRequest succeeds vs the POST shape.
    public function startProbe() as Void {
        if (_txActive || _probing) {
            return;
        }
        _probing = true;
        _probeIndex = 0;
        _probeStatus = Lang.format("prb 0/$1$", [PROBE_COUNT]);
        System.println(Lang.format("PROBE start t=$1$s", [_elapsedSec()]));
        _sendNextProbe();
        WatchUi.requestUpdate();
    }

    private function _probeTagName(idx as Number) as String {
        switch (idx) {
            case 0:
                return "GETJSON";
            case 1:
                return "GETTEXT";
            case 2:
                return "POSTPARAMS";
            case 3:
                return "POSTBODYNH";
            case 4:
                return "POSTBODYH";
            default:
                return "GETHTTPBIN";
        }
    }

    private function _dataTypeName(data as Communications.ContentType or Null) as String {
        if (data == null) {
            return "null";
        }
        if (data instanceof Dictionary) {
            return "dict";
        }
        if (data instanceof String) {
            return "string";
        }
        return "other";
    }

    private function _probeSyncFail(idx as Number) as Void {
        var ms = System.getTimer() - _probeStartMs;
        System.println(Lang.format("PROBE $1$ $2$ code=-1 ms=$3$ dtype=null", [idx + 1, _probeTagName(idx), ms]));
        _probeStatus = Lang.format("prb $1$/$2$ c=-1", [idx + 1, PROBE_COUNT]);
        _probeIndex += 1;
        _sendNextProbe();
        WatchUi.requestUpdate();
    }

    private function _sendNextProbe() as Void {
        if (_probeIndex >= PROBE_COUNT) {
            _probing = false;
            System.println(Lang.format("PROBE done t=$1$s", [_elapsedSec()]));
            WatchUi.requestUpdate();
            return;
        }

        var idx = _probeIndex;
        _probeStartMs = System.getTimer();
        switch (idx) {
            case 0:
                try {
                    Communications.makeWebRequest("https://postman-echo.com/get", null, {
                        :method => Communications.HTTP_REQUEST_METHOD_GET,
                        :responseType => Communications.HTTP_RESPONSE_CONTENT_TYPE_JSON
                    }, method(:onProbeResponse));
                } catch (e) {
                    _probeSyncFail(idx);
                }
                break;
            case 1:
                try {
                    Communications.makeWebRequest("https://postman-echo.com/get", null, {
                        :method => Communications.HTTP_REQUEST_METHOD_GET,
                        :responseType => Communications.HTTP_RESPONSE_CONTENT_TYPE_TEXT_PLAIN
                    }, method(:onProbeResponse));
                } catch (e) {
                    _probeSyncFail(idx);
                }
                break;
            case 2:
                try {
                    Communications.makeWebRequest("https://postman-echo.com/post", {"probe" => "1"}, {
                        :method => Communications.HTTP_REQUEST_METHOD_POST,
                        :responseType => Communications.HTTP_RESPONSE_CONTENT_TYPE_JSON
                    }, method(:onProbeResponse));
                } catch (e) {
                    _probeSyncFail(idx);
                }
                break;
            case 3:
                try {
                    Communications.makeWebRequest("https://postman-echo.com/post", null, {
                        :method => Communications.HTTP_REQUEST_METHOD_POST,
                        :body => _buildBody(System.getTimer() - _startMs),
                        :responseType => Communications.HTTP_RESPONSE_CONTENT_TYPE_JSON
                    }, method(:onProbeResponse));
                } catch (e) {
                    _probeSyncFail(idx);
                }
                break;
            case 4:
                try {
                    Communications.makeWebRequest("https://postman-echo.com/post", null, {
                        :method => Communications.HTTP_REQUEST_METHOD_POST,
                        :headers => {"Content-Type" => Communications.REQUEST_CONTENT_TYPE_JSON},
                        :body => _buildBody(System.getTimer() - _startMs),
                        :responseType => Communications.HTTP_RESPONSE_CONTENT_TYPE_JSON
                    }, method(:onProbeResponse));
                } catch (e) {
                    _probeSyncFail(idx);
                }
                break;
            default:
                try {
                    Communications.makeWebRequest("https://httpbin.org/get", null, {
                        :method => Communications.HTTP_REQUEST_METHOD_GET,
                        :responseType => Communications.HTTP_RESPONSE_CONTENT_TYPE_JSON
                    }, method(:onProbeResponse));
                } catch (e) {
                    _probeSyncFail(idx);
                }
                break;
        }
    }

    public function onProbeResponse(responseCode as Number, data as Communications.ContentType or Null) as Void {
        var idx = _probeIndex;
        var ms = System.getTimer() - _probeStartMs;
        System.println(Lang.format("PROBE $1$ $2$ code=$3$ ms=$4$ dtype=$5$", [idx + 1, _probeTagName(idx), responseCode, ms, _dataTypeName(data)]));
        _probeStatus = Lang.format("prb $1$/$2$ c=$3$", [idx + 1, PROBE_COUNT, responseCode]);
        _probeIndex += 1;
        _sendNextProbe();
        WatchUi.requestUpdate();
    }

    public function measureSpo2() as Void {
        try {
            var options = {
                :period => new Time.Duration(86400),
                :order => SensorHistory.ORDER_NEWEST_FIRST
            };
            var iter = SensorHistory.getOxygenSaturationHistory(options);
            var sample = iter.next();
            var count = 0;
            var newestSec = -1;
            var prevSec = -1;
            while (sample != null) {
                var s = sample as SensorHistory.SensorSample;
                if (s.data != null) {
                    var sec = s.when.value();
                    count += 1;
                    if (newestSec < 0) {
                        newestSec = sec;
                    } else if (prevSec < 0) {
                        prevSec = sec;
                    }
                }
                sample = iter.next();
            }
            var nowSec = Time.now().value();
            _spo2Count = count;
            _spo2AgeSec = -1;
            _spo2GapSec = -1;
            if (newestSec >= 0) {
                _spo2AgeSec = nowSec - newestSec;
                if (prevSec >= 0 && newestSec >= prevSec) {
                    _spo2GapSec = newestSec - prevSec;
                }
            }
            _spo2Error = "";
            System.println(Lang.format("SPO2 t=$1$s n=$2$ age=$3$s gap=$4$s", [_elapsedSec(), _spo2Count, _spo2AgeSec, _spo2GapSec]));
        } catch (e) {
            _spo2Error = e.getErrorMessage() as String;
            System.println(Lang.format("SPO2ERR t=$1$s $2$", [_elapsedSec(), _spo2Error]));
        }
        WatchUi.requestUpdate();
    }

    private function _elapsedSec() as String {
        return ((System.getTimer() - _startMs).toFloat() / 1000.0).format("%.0f");
    }

    private function _formatDuration(sec as Number) as String {
        if (sec < 0) {
            return "--";
        }
        if (sec < 120) {
            return Lang.format("$1$s", [sec]);
        }
        return Lang.format("$1$m", [(sec.toFloat() / 60.0).format("%.0f")]);
    }

    public function onUpdate(dc as Graphics.Dc) as Void {
        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_BLACK);

        var now = System.getTimer();
        var elapsedMin = (now - _startMs).toFloat() / 60000.0;
        var battery = System.getSystemStats().battery;

        var last = _lastCallbackMs;
        var currentGap = 0;
        if (last != null) {
            currentGap = now - (last as Number);
        }

        var spo2GapLine = Lang.format("spo2 gap $1$", [_formatDuration(_spo2GapSec)]);
        if (_spo2Error.length() > 0) {
            spo2GapLine += " ERR";
        }

        var txLine = Lang.format("tx $1$/10 ok $2$", [_txSent, _txOk]);
        if (_probeStatus.length() > 0) {
            txLine += " " + _probeStatus;
        }

        var lines = [
            "SLEEP SPIKE",
            Lang.format("t $1$m bat $2$%", [elapsedMin.format("%.1f"), battery.format("%.1f")]),
            Lang.format("beats $1$ cb $2$", [_beats, _callbacks]),
            Lang.format("gap max $1$ms now $2$ms", [_maxGapMs, currentGap]),
            Lang.format("HR $1$ RMSSD $2$", [_hrBpm.format("%.0f"), _rmssdMs.format("%.1f")]),
            txLine,
            Lang.format("lat $1$ max $2$ code $3$", [_txLastLatencyMs, _txMaxLatencyMs, _txLastCode]),
            Lang.format("spo2 n $1$ age $2$", [_spo2Count, _formatDuration(_spo2AgeSec)]),
            spo2GapLine,
            "hold-menu PROBE sel POST"
        ];

        var font = Graphics.FONT_XTINY;
        var lineH = dc.getFontHeight(font) + 3;
        var y = (dc.getHeight() - (lines.size() * lineH)) / 2;
        for (var i = 0; i < lines.size(); i++) {
            dc.drawText(dc.getWidth() / 2, y, font, lines[i], Graphics.TEXT_JUSTIFY_CENTER);
            y += lineH;
        }
    }
}
