import Toybox.Application;
import Toybox.Lang;
import Toybox.Sensor;
import Toybox.System;
import Toybox.WatchUi;

// Stage 0 spike app: foreground-only R-R listener + delivery/SpO2 probes.
class SpikeApp extends Application.AppBase {
    private var _view as SpikeView?;

    public function initialize() {
        Application.AppBase.initialize();
    }

    public function onStart(state as Dictionary?) as Void {
        System.println("SPIKE start v6");
        var options = {
            :period => 1,
            :heartBeatIntervals => {:enabled => true}
        };
        try {
            if (Sensor has :enableSensorType) {
                var en = Sensor.enableSensorType(Sensor.SENSOR_ONBOARD_HEARTRATE);
                System.println("ENABLE onboard=" + en);
            }
            Sensor.registerSensorDataListener(method(:onSensorData), options);
        } catch (e) {
            System.println("SENSORERR " + e.getErrorMessage());
        }
    }

    public function onStop(state as Dictionary?) as Void {
        Sensor.unregisterSensorDataListener();
    }

    public function getInitialView() as [Views] or [Views, InputDelegates] {
        var view = new SpikeView();
        _view = view;
        return [view, new SpikeDelegate(view)];
    }

    public function onSensorData(data as Sensor.SensorData) as Void {
        var view = _view;
        if (view != null) {
            (view as SpikeView).handleSensorData(data);
        }
    }
}
