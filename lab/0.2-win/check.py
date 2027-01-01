"""Synthetic evidence only. No remote address or pre-existing account."""
import asyncio
from pathlib import Path
import os
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
import inbox as c

base=Path(__file__).resolve().parent
python=sys.executable
loop="127.0.0.1"


def cmd(root,*args):
    return sp.check_output([python,str(base/"inbox.py"),str(root),*map(str,args)],text=True,encoding="utf-8",timeout=12).strip()


def actor():
    where,role,port,key,mode=sys.argv[1:]
    db=c.Ledger(Path(where))
    def hook(event,ref):
        if mode=="crash" and event=="stored":
            os._exit(72)    # Already committed; no receipt sent.
        if mode=="revoke" and event=="accept":
            db.revoke(ref)
    try:
        asyncio.run(c.run(db,loop,int(port),role=="listen",None if key=="-" else key,hook))
    except Exception as e:
        if mode!="lost":
            raise
        from websockets.exceptions import ConnectionClosedError
        if not isinstance(e,ConnectionClosedError):
            raise
        sys.exit(73)
    finally:
        db.db.close()


def meet(a,b,send_a="-",send_b="-",fault="normal"):
    driver=[python,str(base/"check.py")]
    with sp.Popen(driver+[str(a),"listen","0",send_a,fault],text=True,stdout=sp.PIPE,encoding="utf-8") as p:
        try:
            port=int(p.stdout.readline())
            code=sp.run(driver+[str(b),"dial",str(port),send_b,
                                 "lost" if fault=="crash" else "normal"],timeout=10,encoding="utf-8").returncode
            pair=p.wait(timeout=8),code
            assert pair==((72,73) if fault=="crash" else (0,0)),pair
        finally:
            if p.poll() is None:
                p.kill()


def tests(t):
    a,b=t/"a",t/"b"
    fa,fb=cmd(a,"init"),cmd(b,"init")
    cmd(a,"pair",b/"public.pem",fb)
    cmd(b,"pair",a/"public.pem",fa)
    x,y=c.Ledger(a),c.Ledger(b)
    def offer(writer,reader,data,allow=True,link=None):
        m=dict(type="offer",id=c.fresh(),size=len(data),rev="r1",sha256=c.digest(data))
        if link:
            m["reply_to"]=link
        raw=writer.stage(m,data)
        if allow:
            reader.permit(raw)
        return m["id"]
    def attempts(writer,key):
        return writer.db.execute("SELECT COUNT(*) FROM log WHERE id=? AND event='attempt-body'",(key,)).fetchone()[0]
    try:
        first=c.control(cmd(a,"text","Only inspect the CSV. Do not run any attached code."))["id"]
        meet(b,a,send_b=first)
        assert x.one("out",first)[2]=="peer-stored" and y.one("in",first)
        print("01 text only; peer storage receipt")
        left=offer(x,y,b"id,minute\nA,660\nB,670\n",link=first)
        right=offer(y,x,b"one file with no accompanying message")
        meet(a,b,left,right)
        assert x.one("in",right)[1]==b"one file with no accompanying message"
        assert c.control(y.one("in",left)[0])["reply_to"]==first
        assert x.one("out",left)[2]==y.one("out",right)[2]=="peer-stored"
        print("02 simultaneous offers; both directions stored; one linked, one standalone")
        rejected=offer(y,x,b"not approved",False)
        meet(b,a,rejected)
        assert not x.one("in",rejected) and attempts(y,rejected)==0
        print("03 refusal before payload; 0 body attempts")
        revoked=offer(y,x,b"permission removed")
        meet(a,b,send_b=revoked,fault="revoke")
        assert not x.one("in",revoked) and y.one("out",revoked)[2]=="declined" and attempts(y,revoked)==1
        print("04 receiver permission revoked during transfer; 1 body attempt, 0 saved")
        key=offer(y,x,b"after crash")
        meet(a,b,send_b=key,fault="crash")
        assert x.one("in",key)[1]==b"after crash" and y.one("out",key)[2]=="unknown"
        print("05 receiver process exited after commit; sender state unknown")
        meet(b,a,key)
        assert y.one("out",key)[2]=="peer-stored" and attempts(y,key)==1
        print("06 restart, swap listener and retry; total body attempts still 1")
        revised=c.control(x.one("in",key)[0])
        revised["rev"]="r2"
        assert x.receive(c.encode(revised))=="conflict" and x.one("in",key)[1]==b"after crash"
        print("07 same id, new revision; conflict retained, first object intact")
        wrong=offer(x,y,b"abc")
        try:
            y.receive(x.one("out",wrong)[0],b"abd")
        except ValueError as e:
            assert "mismatch" in str(e)
        else:
            raise AssertionError("wrong body accepted")
        assert not y.one("in",wrong)
        print("08 digest mismatch; storage rolled back")
        for bad in ['{"id":"a","id":"b"}',c.encode({"type":"extra","id":first}),
                    c.encode({**revised,"size":True}),c.encode({**revised,"size":c.MAX+1})]:
            try:
                c.control(bad)
            except (ValueError,KeyError,TypeError):
                pass
            else:
                raise AssertionError("bad control accepted")
        print("09 duplicate field, unknown operation, bool size, oversize rejected")
        packet=cmd(a,"file",base/"sample.csv","--rev","r2")
        (t/"offer.json").write_text(packet)
        cmd(b,"allow",t/"offer.json")
        k=c.control(packet)["id"]
        meet(b,a,send_b=k)
        cmd(b,"export",k,t/"out.bin")
        assert (t/"out.bin").read_bytes()==(base/"sample.csv").read_bytes()
        print("10 CLI file stage, allow, transfer, manual export; bytes match")
        big=offer(x,y,b"u"*c.MAX)
        empty=offer(y,x,b"")
        meet(b,a,empty,big)
        assert len(y.one("in",big)[1])==c.MAX and x.one("in",empty)[1]==b""
        print("11 simultaneous 1 MiB and empty payloads stored")
        old=(a/"peer.pem").read_bytes()
        try:
            (a/"peer.pem").write_bytes((a/"public.pem").read_bytes())
            try:
                c.Ledger(a)
            except ValueError as e:
                assert "binding" in str(e)
            else:
                raise AssertionError("new peer inherited relationship")
        finally:
            (a/"peer.pem").write_bytes(old)
        print("12 changed pin on reopen; no automatic inheritance")
    finally:
        x.db.close()
        y.db.close()


if __name__=="__main__":
    os.umask(0o077)
    if not __debug__:
        raise RuntimeError("do not disable assertions")
    if len(sys.argv)>1:
        actor()
    else:
        with TemporaryDirectory() as d:
            tests(Path(d))
