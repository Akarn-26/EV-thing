"""
Hardware Communication Bridge.
Dispatches charging commands and setpoints to hardware nodes (ESP32) over MQTT and Serial channels.
Includes a MockDispatcher for bench testing without physical hardware connected.
"""

import json
import time
from typing import Dict, Any, Optional
from .models import EVSchedule

try:
    import paho.mqtt.client as mqtt
    MQTT_AVAILABLE = True
except ImportError:
    MQTT_AVAILABLE = False

try:
    import serial
    SERIAL_AVAILABLE = True
except ImportError:
    SERIAL_AVAILABLE = False


class HardwareBridge:
    """
    Manages communication channels (MQTT and Serial) between Central Scheduler and ESP32 Nodes.
    """

    def __init__(
        self,
        broker_host: str = "localhost",
        broker_port: int = 1883,
        use_mock: bool = True,
        mock_log_file: Optional[str] = "data/hardware_dispatch_log.jsonl",
    ):
        """
        :param broker_host: MQTT broker IP / hostname
        :param broker_port: MQTT broker port (standard 1883)
        :param use_mock: If True, operates in simulation mode without requiring live broker
        :param mock_log_file: Path to record transmitted hardware packets
        """
        self.broker_host = broker_host
        self.broker_port = broker_port
        self.use_mock = use_mock
        self.mock_log_file = mock_log_file
        self.mqtt_client = None

        if not self.use_mock and MQTT_AVAILABLE:
            self._init_mqtt_client()

    def _init_mqtt_client(self):
        """Initializes and connects the Paho MQTT client."""
        try:
            self.mqtt_client = mqtt.Client(client_id="Central_EMS_Scheduler")
            self.mqtt_client.connect(self.broker_host, self.broker_port, keepalive=60)
            self.mqtt_client.loop_start()
            print(f"[HardwareBridge] Connected to MQTT Broker at {self.broker_host}:{self.broker_port}")
        except Exception as e:
            print(f"[HardwareBridge WARNING] Failed to connect to MQTT broker ({e}). Falling back to Mock mode.")
            self.use_mock = True

    def build_command_packet(
        self,
        node_id: str,
        slot_idx: int,
        slot_time_str: str,
        power_kw: float,
        target_soc: float,
        urgency_score: float,
        credit_balance: float = 0.0,
    ) -> Dict[str, Any]:
        """
        Builds the standardized JSON payload for an ESP32 EV simulator node
        according to Section 4.3 of workflow.md.
        """
        action = "CHARGE" if power_kw > 0.05 else "IDLE"
        return {
            "node_id": node_id,
            "timestamp": int(time.time()),
            "slot_index": slot_idx,
            "slot_time": slot_time_str,
            "allocated_power_kw": round(power_kw, 2),
            "action": action,
            "target_soc": round(target_soc, 3),
            "urgency_score": round(urgency_score, 3),
            "credit_balance": round(credit_balance, 2),
        }

    def dispatch_slot_command(self, packet: Dict[str, Any]) -> bool:
        """
        Sends a command packet to a specific ESP32 node.
        """
        node_id = packet["node_id"]
        topic = f"apartment/ev/{node_id}/command"
        payload_str = json.dumps(packet)

        if not self.use_mock and self.mqtt_client is not None:
            result = self.mqtt_client.publish(topic, payload_str, qos=1)
            return result.rc == mqtt.MQTT_ERR_SUCCESS
        else:
            # Mock mode: Record packet to log file and simulate transmission
            if self.mock_log_file:
                with open(self.mock_log_file, "a") as f:
                    f.write(payload_str + "\n")
            return True

    def dispatch_full_schedule_to_node(
        self, schedule: EVSchedule, slot_time_fn
    ) -> int:
        """
        Iterates through the 96 slots of an EV schedule and dispatches all active charging setpoints.
        Returns the number of packets sent.
        """
        packets_sent = 0
        for slot_idx, p_kw in enumerate(schedule.power_profile_kw):
            time_str = slot_time_fn(slot_idx)
            # Send packet for all slots during dwell time
            packet = self.build_command_packet(
                node_id=schedule.node_id,
                slot_idx=slot_idx,
                slot_time_str=time_str,
                power_kw=p_kw,
                target_soc=schedule.target_soc,
                urgency_score=schedule.urgency_score,
                credit_balance=schedule.credits_earned,
            )
            self.dispatch_slot_command(packet)
            packets_sent += 1
        return packets_sent

    def close(self):
        """Cleanly disconnects the MQTT loop if active."""
        if self.mqtt_client is not None:
            self.mqtt_client.loop_stop()
            self.mqtt_client.disconnect()
