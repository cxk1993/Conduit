"""N1 跨机 dial 侧：对远端 accept 侧的 ticket 发起 iroh 连接并计时。
用法：python n1-dial.py <ticket-string>
"""
import asyncio, sys, time, json, iroh
ALPN = b"conduit-n1-probe/0"
async def main():
    ticket_str = sys.argv[1]
    ep = await iroh.Endpoint.bind(iroh.EndpointOptions(alpns=[ALPN]))
    t0 = time.perf_counter()
    conn = await ep.connect(iroh.EndpointTicket.from_string(ticket_str).endpoint_addr(), ALPN)
    dial_ms = round((time.perf_counter()-t0)*1000, 1)
    bi = await conn.open_bi()
    t1 = time.perf_counter()
    await bi.send().write_all(b"ping"); await bi.send().finish()
    echoed = await bi.recv().read_to_end(4096)
    rtt_ms = round((time.perf_counter()-t1)*1000, 1)
    paths = [{"remote": str(p.remote_addr), "is_relay": p.is_relay}
             for p in conn.paths()]
    await ep.close()
    print(json.dumps({"dial_connect_ms": dial_ms, "roundtrip_ms": rtt_ms,
                      "echoed": echoed.decode("utf-8","replace"), "paths": paths},
                     ensure_ascii=False, default=str))
asyncio.run(main())
