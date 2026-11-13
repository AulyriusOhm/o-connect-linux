#!/usr/bin/env python3
"""Banc de validation du cast-service.

Enchaîne exactement ce que fait le main process officiel (cf. cast_client.py) :
spawn du service, attente de `cast_service_enable`, synchronisation de
l'accélération matérielle, puis `/start_mirror`.

  python3 run_cast.py --fake                      # plan de contrôle seul, sans média
  python3 run_cast.py --device-ip 192.168.42.12 --device-id X --resolution 1272*2772
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cast_client import CastClient  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fake", action="store_true",
                        help="plan média factice (media/fake.py) : pas de WebRTC")
    parser.add_argument("--device-ip", default=os.environ.get("CAST_PHONE_IP", ""))
    parser.add_argument("--device-id", default=os.environ.get("CAST_PHONE_ID", "test-device"))
    parser.add_argument("--device-name", default=os.environ.get("CAST_PHONE_NAME", "OPPO"))
    parser.add_argument("--device-type", type=int, default=1)
    parser.add_argument("--resolution", default="1272*2772")
    parser.add_argument("--model", default="")
    parser.add_argument("--image-quality", default="auto")
    parser.add_argument("--window", default="", help="largeurxhauteur de la fenêtre de miroir")
    parser.add_argument("--duration", type=float, default=0,
                        help="secondes avant arrêt automatique (0 = jusqu'à Ctrl-C)")
    parser.add_argument("--stop", action="store_true", help="appelle /stop_mirror après coup")
    return parser.parse_args()


async def main() -> int:
    args = parse_args()
    if args.fake:
        os.environ["CAST_MEDIA_SESSION"] = "media.fake:FakeMediaSession"

    events: list[tuple[str, dict]] = []

    def on_event(event: str, body: dict) -> None:
        events.append((event, body))

    client = CastClient(on_event=on_event)
    ok = await client.start()
    if not ok:
        await client.stop()
        return 1

    print(f"service prêt ; {len(events)} événement(s) reçu(s)")

    try:
        await client.sync_hardware_acceleration()

        width, height = (args.window.split("x") + ["", ""])[:2] if args.window else ("", "")
        await client.start_mirror(
            device_id=args.device_id,
            device_name=args.device_name,
            device_type=args.device_type,
            device_ip=args.device_ip,
            phone_resolution=args.resolution,
            phone_model=args.model,
            image_quality=args.image_quality,
            window_width=int(width) if width else int(args.resolution.split("*")[0]),
            window_height=int(height) if height else int(args.resolution.split("*")[1]),
        )

        deadline = asyncio.get_running_loop().time() + args.duration if args.duration else None
        while True:
            await asyncio.sleep(1)
            if deadline and asyncio.get_running_loop().time() >= deadline:
                break
            if args.stop:
                break
    except KeyboardInterrupt:
        pass
    finally:
        print("événements reçus : " + ", ".join(event for event, _ in events))
        if args.stop:
            print(await client.stop_mirror())
        await client.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
