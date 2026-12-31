import Toybox.Application;
import Toybox.Lang;
import Toybox.Sensor;
import Toybox.System;
import Toybox.WatchUi;

// Stage 1 collector app: foreground-only R-R + accelerometer listener, 1-min rows.
class CollectorApp extends Application.AppBase {
    private var _view as CollectorView?;

    public function initialize() {
        Application.AppBase.initialize();
    }

    public function onStart(state as Dictionary?) as Void {
        System.println("COLLECTOR start");
        var options = {
            :period => 1,
            :heartBeatIntervals => {:enabled => true},
            :accelerometer => {:enabled => true, :sampleRate => 25}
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
        var view = _view;
        if (view != null) {
            (view as CollectorView).onSessionEnd();
        }
        Sensor.unregisterSensorDataListener();
    }

    public function getInitialView() as [Views] or [Views, InputDelegates] {
        var view = new CollectorView();
        _view = view;
        return [view, new CollectorDelegate(view)];
    }

    public function onSensorData(data as Sensor.SensorData) as Void {
        var view = _view;
        if (view != null) {
            (view as CollectorView).handleSensorData(data);
        }
    }
}
