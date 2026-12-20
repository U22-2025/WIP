#!/usr/bin/env python3
"""
Minimal WIP mock server for CI connectivity testing (all three services).

Listens on UDP 4109 (location), 4110 (weather proxy), 4111 (query) and
answers with fixed data using the canonical little-endian bit-packed
packet format shared by the Python / C++ / Rust clients:

  header 16B: version(4) packet_id(12) type(3) flags(weather,temperature,
  pop,alert,disaster,ex,request_auth,response_auth = 8x1) day(3)
  reserved(2) timestamp(64) area_code(20) checksum(12)
  response payload 4B: weather_code(16 LE) temperature(8, +100 offset) pop(8)
  checksum: sum of all packet bytes (checksum bits zeroed), carry-folded
  to 12 bits, one's complement.

Request handling (by packet type, on any port):
  type 0 (coordinate lookup) -> type 1 with fixed area_code;
      on the weather port (4110) also sends a following type 3,
      mirroring the real weather_server proxy flow.
  type 2 / 6 (weather/query)  -> type 3 with fixed weather fields.
"""
from __future__ import annotations

import socket
import struct
import threading
import time

HOST = "0.0.0.0"
PORTS = (4109, 4110, 4111)
WEATHER_PORT = 4110
FIXED_AREA_CODE = 130010
WEATHER_CODE = 100
TEMPERATURE_C = 22
PRECIP_PROB = 10


def _get_bits(data: bytes, start: int, length: int) -> int:
    return (int.from_bytes(data, "little") >> start) & ((1 << length) - 1)


def _checksum12(packet: bytearray) -> int:
    # zero checksum bits 116..127, sum bytes, fold, one's complement
    for i in range(116, 128):
        packet[i // 8] &= ~(1 << (i % 8))
    total = sum(packet)
    while total >> 12:
        total = (total & 0x0FFF) + (total >> 12)
    return (~total) & 0x0FFF


def build_packet(*, packet_id: int, ptype: int, flags: int, day: int,
                 area_code: int, payload: bytes = b"") -> bytes:
    bits = (
        (1 & 0xF)                      # version @0
        | (packet_id & 0xFFF) << 4
        | (ptype & 0x7) << 16
        | (flags & 0xFF) << 19         # weather,temp,pop,alert,disaster,ex,req_auth,resp_auth
        | (day & 0x7) << 27
        | (int(time.time()) & 0xFFFFFFFFFFFFFFFF) << 32
        | (area_code & 0xFFFFF) << 96
    )
    packet = bytearray(bits.to_bytes(16, "little") + payload)
    cs = _checksum12(packet)
    bits = int.from_bytes(packet, "little") | (cs << 116)
    return bits.to_bytes(len(packet), "little")


def weather_payload() -> bytes:
    return struct.pack("<HBB", WEATHER_CODE, TEMPERATURE_C + 100, PRECIP_PROB)


def handle(data: bytes, port: int) -> list[bytes]:
    if len(data) < 16:
        return []
    packet_id = _get_bits(data, 4, 12)
    ptype = _get_bits(data, 16, 3)
    flags = _get_bits(data, 19, 8) & 0b00011111  # keep data flags, clear ex/auth
    day = _get_bits(data, 27, 3)
    area_code = _get_bits(data, 96, 20)

    if ptype == 0:  # coordinate lookup -> location response
        resp = [build_packet(packet_id=packet_id, ptype=1, flags=flags,
                             day=day, area_code=FIXED_AREA_CODE,
                             payload=weather_payload())]
        if port == WEATHER_PORT:  # proxy flow: weather response follows
            resp.append(build_packet(packet_id=packet_id, ptype=3, flags=flags,
                                     day=day, area_code=FIXED_AREA_CODE,
                                     payload=weather_payload()))
        return resp
    if ptype in (2, 6):  # weather / query request -> weather response
        return [build_packet(packet_id=packet_id, ptype=3, flags=flags,
                             day=day,
                             area_code=area_code or FIXED_AREA_CODE,
                             payload=weather_payload())]
    return []


def serve(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind((HOST, port))
        print(f"[mock-wip] listening on {HOST}:{port} (UDP)", flush=True)
        while True:
            data, addr = s.recvfrom(2048)
            for resp in handle(data, port):
                s.sendto(resp, addr)
            print(f"[mock-wip] port={port} req={len(data)}B from {addr}", flush=True)


if __name__ == "__main__":
    threads = [threading.Thread(target=serve, args=(p,), daemon=True)
               for p in PORTS]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
