"""N1 dial v3: single connection, watch path convergence live for 45s.

生产 relay 接入方式：RelayConfig(url=https://relay.07211993.xyz:3343, quic_port=7842)
实测（2027-01-02 hw-bj2↔hw-gz）：约 20s 后路径收敛 is_relay=False，直连 RTT 37ms。
"""
import asyncio, sys, time, json, iroh
ALPN = b"conduit-n1-probe/0"
RELAY = "https://relay.07211993.xyz:3343"

def paths_of(conn):
    try:
        return [{"remote": str(p.remote_addr)[:60], "is_relay": p.is_relay,
                 "rtt": (p.stats.rtt_ms if p.stats else None)} for p in conn.paths()]
    except Exception as e:
        return str(e)[:100]

async def main():
    ticket_str = sys.argv[1]
    cfg = iroh.RelayConfig(url=RELAY, quic_port=7842)
    rmap = iroh.RelayMap.empty()
    rmap.insert(cfg)
    ep = await iroh.Endpoint.bind(iroh.EndpointOptions(
        alpns=[ALPN], relay_mode=iroh.RelayMode.custom(rmap)))
    await asyncio.sleep(8)
    a = ep.addr()
    print("self-direct:", [str(d) for d in a.direct_addresses()][:6], flush=True)
    t0 = time.perf_counter()
    conn = await ep.connect(iroh.EndpointTicket.from_string(ticket_str).endpoint_addr(), ALPN)
    print("dial_ms:", round((time.perf_counter()-t0)*1000, 1), flush=True)
    timeline = {}
    for sec in range(0, 50, 5):
        timeline[sec] = paths_of(conn)
        await asyncio.sleep(5)
    print(json.dumps({"timeline": timeline}, ensure_ascii=False, indent=1, default=str), flush=True)
    bi = await conn.open_bi()
    t1 = time.perf_counter()
    await bi.send().write_all(b"ping")
    await bi.send().finish()
    echoed = await bi.recv().read_to_end(4096)
    print("final roundtrip_ms:", round((time.perf_counter()-t1)*1000, 1),
          "echo:", echoed.decode(), flush=True)
    try:
        await conn.close(0, "done")
    except Exception:
        pass
    await ep.close()

asyncio.run(main())
