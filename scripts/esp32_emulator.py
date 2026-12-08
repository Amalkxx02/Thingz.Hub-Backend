"""ESP32 device emulator for ThingzHub Backend.

Simulates an ESP32 microcontroller lifecycle:
1. Optional user sign-in + device provisioning (if --email/--password are provided).
2. Edge handshake via POST /api/v1/devices/edge/auth/verify.
3. Thing registration via POST /api/v1/things.
4. Live bidirectional WebSocket telemetry & command handling via WS /api/v1/websocket/device.

Usage examples:
  # Using an existing device_id and api_key:
  python scripts/esp32_emulator.py --device-id <UUID> --api-key <API_KEY>

  # Auto-login and provision a new emulated ESP32 device:
  python scripts/esp32_emulator.py --email user@example.com --password Password@123
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import signal
import sys
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx
import websockets
from websockets.exceptions import ConnectionClosed

# Mirror backend enums (app/module/devices/schemas.py & app/module/things/schemas.py)
DEVICE_TYPE_MAP = {"hub": 0, "node": 1}

DATA_INT = 0
DATA_FLOAT = 1
DATA_BOOL = 2
DATA_VECTOR3 = 3
DATA_STRING = 4
DATA_DICT = 5

THING_SENSOR = 0
THING_ACTUATOR = 1
THING_HYBRID = 2

THING_COUNT = 2

DEFAULT_THINGS: list[dict[str, Any]] = [
    {
        "slug": f"temp_{i:02d}",
        "hardware_address": "0",
        "data_type": DATA_FLOAT,
        "thing_type": THING_SENSOR,
    }
    for i in range(THING_COUNT)
]


@dataclass
class ESP32State:
    """In-memory state of the emulated ESP32 hardware."""
    start_time: float = field(default_factory=time.monotonic)
    base_temps: list[float] = field(
        default_factory=lambda: [
            24.5 + random.uniform(-2.0, 2.0)
            for _ in range(THING_COUNT)
        ]
    )

    def next_telemetry(self) -> dict[str, float]:
        elapsed = time.monotonic() - self.start_time
        wave = math.sin(elapsed / 8.0) * 1.5

        return {
            f"temp_{i:02d}": round(
                base_temp + wave + random.uniform(-0.2, 0.2), 2
            )
            for i, base_temp in enumerate(self.base_temps)
        }


def build_ws_url(base_url: str, api_prefix: str) -> str:
    parsed = urlparse(base_url.rstrip("/"))
    ws_scheme = "wss" if parsed.scheme == "https" else "ws"
    return f"{ws_scheme}://{parsed.netloc}{api_prefix}/websocket/device"

async def verify_edge_device(
    client: httpx.AsyncClient,
    api_prefix: str,
    device_id: str,
    api_key: str,
    device_type: int,
    mac_address: str,
    firmware: str,
    ip_address: str,
) -> str:
    resp = await client.post(
        f"{api_prefix}/devices/edge/auth/verify",
        json={
            "id": device_id,
            "key": api_key,
            "type": device_type,
            "mac_address": mac_address,
            "firmware": firmware,
            "ip_address": ip_address,
        },
    )
    resp.raise_for_status()
    data = resp.json()
    if not data.get("verified") or not data.get("session_token"):
        raise RuntimeError("Edge verification failed (invalid device_id, api_key, type, or device revoked).")
    print(f"[AUTH] Verified device {device_id}; obtained session_token.")
    return data["session_token"]


async def register_things(
    client: httpx.AsyncClient,
    api_prefix: str,
    device_id: str,
    session_token: str,
) -> None:
    resp = await client.post(
        f"{api_prefix}/things",
        json=DEFAULT_THINGS,
        headers={"x-device-id": device_id, "x-device-token": session_token},
    )
    resp.raise_for_status()
    print(f"[THINGS] Registered {len(DEFAULT_THINGS)} emulated sensors/actuators.")


async def run_emulator(args: argparse.Namespace) -> None:
    device_type = DEVICE_TYPE_MAP[args.type]
    state = ESP32State()
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    async with httpx.AsyncClient(base_url=args.base_url.rstrip("/"), timeout=15.0) as client:
        device_id = args.device_id
        api_key = args.api_key

        if not device_id or not api_key:
            if not (args.email and args.password):
                raise SystemExit("Provide either (--device-id and --api-key) or (--email and --password).")
            device_id, api_key = await provision_device(
                client, args.api_prefix, args.email, args.password, args.name, device_type
            )

        session_token = await verify_edge_device(
            client,
            args.api_prefix,
            device_id,
            api_key,
            device_type,
            args.mac,
            args.firmware,
            args.ip,
        )
        await register_things(client, args.api_prefix, device_id, session_token)

        ws_url = build_ws_url(args.base_url, args.api_prefix)

        while not stop_event.is_set():
            try:
                print(f"[WS] Connecting to {ws_url} ...")
                async with websockets.connect(
                    ws_url,
                    additional_headers={
                        "x-device-id": device_id,
                        "x-device-token": session_token,
                    },
                ) as ws:
                    print("[WS] Connected. Streaming live telemetry (Ctrl+C to stop).")

                    async def telemetry_loop() -> None:
                        while not stop_event.is_set():
                            payload = state.next_telemetry()
                            await ws.send(json.dumps(payload))
                            print(f"[TX] {payload}")
                            try:
                                await asyncio.wait_for(stop_event.wait(), timeout=args.interval)
                            except asyncio.TimeoutError:
                                continue

                    async def command_loop() -> None:
                        async for raw in ws:
                            msg = json.loads(raw)
                            event = msg.get("event")
                            if event == "command":
                                updated = state.apply_command(msg.get("slug", ""), msg.get("value"))
                                if updated:
                                    await ws.send(json.dumps(updated))
                                    print(f"[TX ACK STATE] {updated}")
                            elif event == "error":
                                print(f"[WS ERROR] {msg}")
                            elif event == "pong":
                                print("[WS] pong")
                            else:
                                print(f"[RX] {msg}")

                    sender = asyncio.create_task(telemetry_loop())
                    receiver = asyncio.create_task(command_loop())
                    stop_waiter = asyncio.create_task(stop_event.wait())
                    done, pending = await asyncio.wait(
                        {sender, receiver, stop_waiter},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for task in pending:
                        task.cancel()
                    for task in done:
                        if task is not stop_waiter:
                            exc = task.exception()
                            if exc is not None:
                                raise exc

            except ConnectionClosed as exc:
                print(f"[WS] Disconnected (code={exc.code}, reason={exc.reason!r}).")
                if stop_event.is_set():
                    break
                if exc.code == 1008:
                    print("[AUTH] Session rejected/expired; attempting re-verification...")
                    session_token = await verify_edge_device(
                        client,
                        args.api_prefix,
                        device_id,
                        api_key,
                        device_type,
                        args.mac,
                        args.firmware,
                        args.ip,
                    )
                await asyncio.sleep(args.reconnect_delay)
            except OSError as exc:
                if stop_event.is_set():
                    break
                print(f"[WS] Connection error: {exc}. Retrying in {args.reconnect_delay}s...")
                await asyncio.sleep(args.reconnect_delay)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Emulate an ESP32 device for ThingzHub.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Backend HTTP base URL")
    parser.add_argument("--api-prefix", default="/api/v1", help="API v1 prefix")
    parser.add_argument("--device-id", help="Existing device UUID")
    parser.add_argument("--api-key", help="Existing device API key")
    parser.add_argument("--name", default="ESP32-Emulator", help="Device name when auto-provisioning")
    parser.add_argument("--type", choices=["hub", "node"], default="node", help="Device type")
    parser.add_argument("--mac", default="AA:BB:CC:DD:EE:01", help="Emulated MAC address")
    parser.add_argument("--firmware", default="esp32-emu-1.0.0", help="Emulated firmware version")
    parser.add_argument("--ip", default="192.168.1.50", help="Emulated local IPv4 address")
    parser.add_argument("--interval", type=float, default=1.0, help="Telemetry interval in seconds")
    parser.add_argument("--reconnect-delay", type=float, default=3.0, help="Reconnect delay in seconds")
    return parser.parse_args(argv)


def main() -> None:
    args = parse_args()
    try:
        asyncio.run(run_emulator(args))
    except KeyboardInterrupt:
        print("\n[ESP32] Stopped.")
        sys.exit(0)


if __name__ == "__main__":
    main()
