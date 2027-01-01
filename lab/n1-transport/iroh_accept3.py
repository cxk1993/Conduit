"""N1 accept v3: accept up to 3 connections, each echoed, 15-min window.

生产 relay 接入方式：RelayConfig(url=https://relay.07211993.xyz:3343, quic_port=7842)
quic_port 必须显式传（None=禁用地址发现）；relay URL 必须 https。
"""
import asyncio, iroh
ALPN = b"conduit-n1-probe/0"
RELAY = "https://relay.07211993.xyz:3343"

async def main():
    cfg = iroh.RelayConfig(url=RELAY, quic_port=7842)
    rmap = iroh.RelayMap.empty()
    rmap.insert(cfg)
    ep = await iroh.Endpoint.bind(iroh.EndpointOptions(
        alpns=[ALPN], relay_mode=iroh.RelayMode.custom(rmap)))
    print("bound", flush=True)
    for i in range(4):
        await asyncio.sleep(5)
        a = ep.addr()
        pub = [d for d in (str(d) for d in a.direct_addresses()) if not d.startswith("172.")]
        print(f"t+5*{i+1}s pub={pub}", flush=True)
        ticket = iroh.EndpointTicket.from_addr(ep.addr())
        open("/root/n1-ticket.txt", "w").write(str(ticket))
    for i in range(3):
        incoming = await ep.accept_next()
        conn = await (await incoming.accept()).connect()
        bi = await conn.accept_bi()
        data = await bi.recv().read_to_end(4096)
        await bi.send().write_all(data + b"-pong")
        await bi.send().finish()
        try:
            ps = [{"relay": p.is_relay, "remote": str(p.remote_addr)[:50]}
                  for p in conn.paths()]
        except Exception as e:
            ps = str(e)[:100]
        print(f"conn{i+1} echoed, paths={ps}", flush=True)
    await asyncio.sleep(2)
    await ep.close()

asyncio.run(main())
