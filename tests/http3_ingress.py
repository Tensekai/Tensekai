#!/usr/bin/env python3
"""Independent aioquic HTTP/3 client, verified TLS, no TCP fallback in H3 tests."""
import asyncio, json, pathlib, signal, socket, ssl, subprocess, tempfile, time, http.client, os
from aioquic.asyncio import connect, QuicConnectionProtocol
from aioquic.h3.connection import H3Connection, H3_ALPN
from aioquic.h3.events import HeadersReceived, DataReceived
from aioquic.quic.configuration import QuicConfiguration
from aioquic.quic.events import ConnectionTerminated, ProtocolNegotiated, StreamReset
ROOT=pathlib.Path(__file__).resolve().parents[1]
BIN=ROOT/'target/release/tensekai-runtime'
DATA=bytes(range(256))*1024

class MethodAwareH3(H3Connection):
    """aioquic 1.3.0 fixture adapter: RFC 9114 §4.1.2 for HEAD only.

    Keep all ordinary parser checks. A HEAD response advertises the GET
    representation size, but must carry zero content bytes. The test below
    independently asserts the exact original Content-Length and empty body.
    """
    def __init__(self,quic):
        super().__init__(quic)
        self.head_streams=set()

    def _check_content_length(self,stream):
        if stream.stream_id in self.head_streams:
            if stream.content_length != 0:
                raise AssertionError('HEAD response illegally contained data')
            return
        return super()._check_content_length(stream)

class Client(QuicConnectionProtocol):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.h3=None
        self.pending={}
    def quic_event_received(self,event):
        if isinstance(event,ProtocolNegotiated):
            assert event.alpn_protocol=='h3'
            self.h3=MethodAwareH3(self._quic)
            print('CLIENT_HTTP3_NEGOTIATED',flush=True)
        if isinstance(event,StreamReset):
            pending=self.pending.pop(event.stream_id,None)
            if pending and not pending[0].done():pending[0].set_exception(ConnectionError(f'H3 stream reset code={event.error_code}'))
            return
        if isinstance(event,ConnectionTerminated):
            for future,_,_ in self.pending.values():
                if not future.done():future.set_exception(ConnectionError(f'QUIC closed code={event.error_code} reason={event.reason_phrase}'))
            return
        if self.h3 is None:return
        for e in self.h3.handle_event(event):
            if not isinstance(e,(HeadersReceived,DataReceived)):continue
            if e.stream_id not in self.pending:continue
            future,headers,body=self.pending[e.stream_id]
            if isinstance(e,HeadersReceived):headers.extend(e.headers)
            else:body.extend(e.data)
            if e.stream_ended:
                self.pending.pop(e.stream_id)
                if not future.done():future.set_result((dict(headers),bytes(body)))
    async def request(self,path,method='GET',headers=(),data=b'',authority='h3.test'):
        sid=self._quic.get_next_available_stream_id()
        future=asyncio.get_running_loop().create_future()
        self.pending[sid]=(future,[],bytearray())
        if method=='HEAD':self.h3.head_streams.add(sid)
        self.h3.send_headers(sid,[(b':method',method.encode()),(b':scheme',b'https'),(b':authority',authority.encode()),(b':path',path.encode()),*headers],end_stream=not data)
        if data:self.h3.send_data(sid,data,end_stream=True)
        self.transmit()
        # The request body server timeout is 15s; let the client observe the
        # resulting rejection rather than masking it with an earlier timeout.
        try:
            h,b=await asyncio.wait_for(future,22)
            return int(h[b':status']),h,b
        finally:
            self.h3.head_streams.discard(sid)
            self.pending.pop(sid,None)

async def run(port,cert):
    cfg=QuicConfiguration(is_client=True,alpn_protocols=H3_ALPN,server_name='h3.test',verify_mode=ssl.CERT_REQUIRED)
    cfg.load_verify_locations(cafile=str(cert))
    async with connect('127.0.0.1',port,configuration=cfg,create_protocol=Client) as client:
        s,h,b=await client.request('/api')
        assert s==200 and json.loads(b)=={'protocol':'HTTP/3.0','scheme':'https','peer':'127.0.0.1','body':''},(s,b)
        payload=b'hello-quic'
        s,h,b=await client.request('/api','POST',[(b'content-type',b'application/octet-stream'),(b'content-length',str(len(payload)).encode())],payload)
        assert s==200 and json.loads(b)['body']==payload.decode(),(s,b)
        payload=b'a'*524288
        s,h,b=await client.request('/api','POST',[(b'content-type',b'application/octet-stream'),(b'content-length',str(len(payload)).encode())],payload)
        assert s==200 and json.loads(b)['body']==payload.decode(),(s,len(b))
        assert (await client.request('/asset.txt'))[::2]==(200,DATA)
        s,h,b=await client.request('/asset.txt','HEAD')
        assert s==200 and b==b'' and int(h[b'content-length'])==len(DATA)
        s,h,b=await client.request('/asset.txt',headers=[(b'range',b'bytes=100-199')])
        assert s==206 and b==DATA[100:200],(s,len(b))
        assert (await client.request('/download'))[0]==403
        auth=[(b'authorization',b'Bearer fixture')]
        s,h,b=await client.request('/download',headers=auth)
        assert s==200 and b==DATA and b'x-server-internal' not in h and b'no-store' in h[b'cache-control'],(s,h)
        s,h,b=await client.request('/issue',headers=auth)
        assert s==200,(s,b)
        url=json.loads(b)['url'];assert isinstance(url,str),b
        assert (await client.request(url))[0]==404
        cookie=[(b'cookie',h[b'set-cookie'].split(b';',1)[0])]
        assert (await client.request(url,headers=cookie))[::2]==(200,DATA)
        assert (await client.request(url,headers=cookie))[0]==404
        results=await asyncio.gather(*[client.request('/api') for _ in range(8)])
        assert all(s==200 and json.loads(b)['protocol']=='HTTP/3.0' for s,_,b in results)
        assert (await client.request('/api',authority='wrong.test'))[0] in (400,421)

if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='server-http3-') as td:
        base=pathlib.Path(td);app=base/'app';public=app/'public';private=app/'private'
        public.mkdir(parents=True);private.mkdir()
        (public/'asset.txt').write_bytes(DATA);(private/'report.pdf').write_bytes(DATA)
        (public/'index.php').write_text("""<?php
    $path = parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH);
    if ($path === '/download' || $path === '/issue') {
        if (($_SERVER['HTTP_AUTHORIZATION'] ?? '') !== 'Bearer fixture') {http_response_code(403);return;}
        if ($path === '/download') {header('X-Server-Internal: files/report.pdf');return;}
        header('Content-Type: application/json');
        echo json_encode(['url'=>server_create_download('files/report.pdf')]);return;
    }
    header('Content-Type: application/json');
    echo json_encode(['protocol'=>$_SERVER['SERVER_PROTOCOL'],'scheme'=>$_SERVER['REQUEST_SCHEME'],'peer'=>$_SERVER['REMOTE_ADDR'],'body'=>file_get_contents('php://input')]);
    """)
        cert=base/'cert.pem';key=base/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','2','-subj','/CN=h3.test','-addext','subjectAltName=DNS:h3.test,IP:127.0.0.1','-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
        with socket.socket() as s:
            s.bind(('127.0.0.1',0));port=s.getsockname()[1]
        config=base/'site.toml'
        config.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nhosts=["h3.test"]\nphp_threads=2\n[server.tls]\ncertificate={json.dumps(str(cert))}\nprivate_key={json.dumps(str(key))}\n[server.http3]\nmax_streams=16\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\n[private_delivery]\nallow_php=true\nghost_links=true\n[private_delivery.mappings]\nfiles="private"\n')
        log=base/'log'
        def tcp():
            c=http.client.HTTPSConnection('127.0.0.1',port,context=ssl.create_default_context(cafile=str(cert)),timeout=3)
            try:
                c.request('GET','/api',headers={'Host':'h3.test'});r=c.getresponse()
                return r.status,r.getheader('Alt-Svc'),json.loads(r.read())
            finally:c.close()
        with log.open('wb') as out:
            p=subprocess.Popen([str(BIN),'--config',str(config)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT,env={**os.environ,'TENSEKAI_HTTP3_TEST_TRACE':'1'})
            try:
                for _ in range(200):
                    if p.poll() is not None:raise RuntimeError(log.read_text())
                    try:
                        status,alt,b=tcp()
                        if status==200:break
                    except (OSError,http.client.HTTPException):pass
                    time.sleep(.05)
                else:raise AssertionError('readiness')
                assert b['protocol']=='HTTP/1.1' and alt==f'h3=":{port}"; ma=60',(b,alt)
                asyncio.run(asyncio.wait_for(run(port,cert),45))
                assert tcp()[0]==200
            except Exception:
                print(log.read_text(),flush=True);raise
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                p.wait(timeout=20)
            assert p.returncode==0,log.read_text()
    print('SERVER_HTTP3_INGRESS_OK',flush=True)
