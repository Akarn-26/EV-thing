"""E3: ESP32 link. One board = one EV. USB serial, one JSON object per line, 115200 baud.
  backend -> board: {"ev":1,"state":"charging","kw":7.4,"bat":60,"dt_h":0.25}
  board -> backend: {"ev":1,"soc":0.53}
Board maths: charging soc += kw*dt_h/bat; paused: unchanged; travelling: soc -= 0.005 per step."""
import json
PORTS = {}
MQTT_NODES = {}     # EV id -> node id used by Yash's firmware, e.g. {1: "ESP32_EV_01"}; broker below
BROKER = "localhost"          # EV id -> USB port, e.g. {1: "COM3", 2: "/dev/ttyUSB0"}. Any EV not listed uses the fake board.

class FakeESP32:
    def __init__(s, soc): s.soc = soc
    def step(s, ev, state, kw, bat, dt):
        if state == "charging": s.soc = min(1.0, s.soc + kw * dt / bat)
        elif state == "travelling": s.soc = max(0.0, s.soc - 0.005)
        return s.soc

class SerialESP32(FakeESP32):
    def __init__(s, port, soc):
        import serial; super().__init__(soc); s.ser = serial.Serial(port, 115200, timeout=1)
    def step(s, ev, state, kw, bat, dt):
        s.ser.write((json.dumps(dict(ev=ev, state=state, kw=round(kw, 2), bat=bat, dt_h=dt)) + "\n").encode())
        try: s.soc = float(json.loads(s.ser.readline())["soc"])
        except Exception: pass                      # no reply: keep last SOC
        return s.soc

class MqttESP32(FakeESP32):
    """Yash's firmware topics: publish apartment/ev/{node}/command, read current_soc from apartment/ev/{node}/telemetry."""
    def __init__(s, node, soc):
        import paho.mqtt.client as m; super().__init__(soc); s.node = node
        s.c = m.Client(m.CallbackAPIVersion.VERSION2); s.c.on_message = lambda cl, u, msg: s._rx(msg)
        s.c.connect(BROKER); s.c.subscribe(f"apartment/ev/{node}/telemetry"); s.c.loop_start()
    def _rx(s, msg):
        try: s.soc = float(json.loads(msg.payload)["current_soc"])
        except Exception: pass
    def step(s, ev, state, kw, bat, dt):      # action names other than CHARGE: confirm with the firmware owner
        s.c.publish(f"apartment/ev/{s.node}/command", json.dumps(dict(node_id=s.node, allocated_power_kw=round(kw, 2), action="CHARGE" if state == "charging" else "IDLE")))
        return s.soc

def make_board(ev, soc):
    try:
        if ev in MQTT_NODES: return MqttESP32(MQTT_NODES[ev], soc)
        return SerialESP32(PORTS[ev], soc) if ev in PORTS else FakeESP32(soc)
    except Exception: return FakeESP32(soc)         # port missing: demo still runs
