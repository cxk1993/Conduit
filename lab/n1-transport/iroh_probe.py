"""N1 下半段 · iroh 官方 Python 绑定探针（探索稿，未入库）。

场景：单进程内两个 iroh Endpoint（相当于两台机器的最小切片），
测：建连耗时 / QUIC RTT / 双向流往返。默认关 relay 强制直连路径。
"""
import asyncio
import json
import time

import iroh

ALPN = b"conduit-n1-probe/0"


async def accept_side(ep, results):
    incoming = await ep.accept_next()
    accepting = await incoming.accept()
    conn = await accepting.connect()
    results["accept_connect_done"] = time.perf_counter()
    bi = await conn.accept_bi()
    recv, send = bi.recv(), bi.send()
    data = await recv.read_to_end(4096)
    results["echo_rx"] = data
    await send.write_all(data + b"-pong")
    await send.finish()


async def main():
    results = {}
    # 两个端点，默认 relay 模式（builder 默认即 n0 relay；回环同机通常直连优先）
    a = await iroh.Endpoint.bind(iroh.EndpointOptions(alpns=[ALPN]))
    b = await iroh.Endpoint.bind(iroh.EndpointOptions(alpns=[ALPN]))
    results["a_id"] = str(a.id())
    results["b_id"] = str(b.id())

    ticket = iroh.EndpointTicket.from_addr(b.addr())
    acc = asyncio.ensure_future(accept_side(b, results))

    t0 = time.perf_counter()
    conn = await a.connect(ticket.endpoint_addr(), ALPN)
    dial_ms = (time.perf_counter() - t0) * 1000
    results["dial_connect_ms"] = round(dial_ms, 1)

    bi = await conn.open_bi()
    send, recv = bi.send(), bi.recv()
    t1 = time.perf_counter()
    await send.write_all(b"ping")
    await send.finish()
    echoed = await recv.read_to_end(4096)
    rtt_ms = (time.perf_counter() - t1) * 1000
    results["roundtrip_ms"] = round(rtt_ms, 1)
    results["echoed"] = echoed.decode("utf-8", "replace")

    try:
        results["rtt_quic_ms"] = conn.rtt()
    except Exception as e:
        results["rtt_quic_err"] = str(e)[:120]
    try:
        results["paths"] = [str(p) for p in conn.paths()][:5]
    except Exception as e:
        results["paths_err"] = str(e)[:120]

    await acc
    await a.close()
    await b.close()
    print(json.dumps(results, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    asyncio.run(main())
