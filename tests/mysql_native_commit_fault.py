#!/usr/bin/env python3
"""Disposable CI: relay a real MySQL COMMIT, drop its successful acknowledgement."""
import concurrent.futures
import json
import os
import pathlib
import re
import selectors
import signal
import socket
import subprocess
import threading
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / 'benchmark-results/mysql/native-commit-fault'
OUT.mkdir(parents=True, exist_ok=True)
assert os.environ.get('TENSEKAI_BENCH_DSN') == 'mysql:host=127.0.0.1;port=13306;dbname=tensekai_ci;charset=utf8mb4'
assert os.environ.get('TENSEKAI_PROXY_UPSTREAM') == '127.0.0.1:13306'
assert os.environ.get('TENSEKAI_PROXY_DB') == 'tensekai_ci'

def sql(statement):
    return subprocess.run(['docker','exec','tensekai-runtime-ci-mysql','sh','-c',
        'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -N -B tensekai_ci -e "$1"',
        'mysql-control',statement], capture_output=True,text=True,check=True,timeout=10).stdout.strip()

class Relay:
    def __init__(self):
        self.stop = threading.Event()
        self.lost = threading.Event()
        self.count = 0
        self.errors = []
        self.lock = threading.Lock()
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1',0))
        self.listener.listen(8)
        self.listener.settimeout(.2)
        self.port = self.listener.getsockname()[1]
        self.workers = []
        self.thread = threading.Thread(target=self.serve)
        self.thread.start()
    def serve(self):
        while not self.stop.is_set():
            try:
                client,_ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                if self.stop.is_set(): return
                raise
            t = threading.Thread(target=self.forward,args=(client,))
            self.workers.append(t)
            t.start()
    def forward(self,client):
        try:
            with client, socket.create_connection(('127.0.0.1',13306),timeout=5) as server, selectors.DefaultSelector() as sel:
                client.settimeout(5); server.settimeout(5)
                sel.register(client,selectors.EVENT_READ,0)
                sel.register(server,selectors.EVENT_READ,1)
                buffers=[bytearray(),bytearray()]
                pending=False
                while not self.stop.is_set():
                    for key,_ in sel.select(.2):
                        side=key.data
                        data=key.fileobj.recv(65536)
                        if not data:return
                        buf=buffers[side];buf.extend(data)
                        while len(buf)>=4:
                            n=int.from_bytes(buf[:3],'little')
                            if len(buf)<n+4:break
                            packet=bytes(buf[:n+4]);del buf[:n+4]
                            # Fixture-only interception; runtime never parses SQL.
                            if side==0 and packet[3]==0 and packet[4:5]==b'\x03' and packet[5:].strip().upper()==b'COMMIT':
                                with self.lock:self.count+=1
                                pending=True
                            if side==1 and pending:
                                if packet[3]!=1 or packet[4]!=0:
                                    raise RuntimeError('expected actual successful commit acknowledgement')
                                self.lost.set()
                                return  # real server committed; client receives EOF instead of OK
                            (server if side==0 else client).sendall(packet)
        except (OSError,RuntimeError) as exc:
            if not self.stop.is_set():self.errors.append(type(exc).__name__)
    def close(self):
        self.stop.set();self.listener.close();self.thread.join(2)
        for t in self.workers:t.join(6)
        assert not self.thread.is_alive() and not any(t.is_alive() for t in self.workers)
        assert not self.errors,self.errors

def get(path):
    with urllib.request.urlopen('http://127.0.0.1:18088'+path,timeout=25) as response:
        return json.load(response)

def exercise(physical):
    transport='physical' if physical else 'actor'
    relay=Relay()
    env=dict(os.environ,TENSEKAI_NATIVE_MYSQL='1',TENSEKAI_NATIVE_BATCH_RESET='1',
        TENSEKAI_NATIVE_PHYSICAL=str(int(physical)),TENSEKAI_PROXY_MAX='1',
        TENSEKAI_PROXY_UPSTREAM=f'127.0.0.1:{relay.port}',
        TENSEKAI_BENCH_DSN=f'mysql:host=127.0.0.1;port={relay.port};dbname=tensekai_ci;charset=utf8mb4')
    path=OUT/f'{transport}.log'
    try:
        with path.open('wb') as log:
            proc=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),str(ROOT/'applications/native-mysql-test'),
                '18088','1','128'],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
            try:
                for _ in range(100):
                    if proc.poll() is not None:raise RuntimeError('commit test server exited')
                    if 'Tensekai listening' in path.read_text(errors='replace'):break
                    time.sleep(.1)
                else:raise RuntimeError('commit test not ready')
                original=int(get('/fault-prepare')['id'])
                assert get('/fault-commit')=={'id':original,'failed':True}
                assert relay.lost.is_set() and relay.count==1
                # Independent real connection sees exactly one committed row.
                assert sql('SELECT CONCAT(id,":",payload) FROM tensekai_native_fault')=='1:committed'
                recovered=get('/fault-commit-verify')
                assert recovered['ok'] is True and recovered['id']!=original
                assert get('/fault-commit-verify')==recovered
                assert relay.count==1
            finally:
                if proc.poll() is None:proc.send_signal(signal.SIGINT)
                try:proc.wait(timeout=30)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            assert proc.returncode==0
        m=re.search(r'MYSQL_NATIVE_STATS created=(\d+) reused=(\d+) reset=(\d+) discarded=(\d+) drained=true',path.read_text(errors='replace'))
        assert m
        created,reused,reset,discarded=map(int,m.groups())
        assert created==2 and discarded==1 and reused>0 and reset+discarded==created+reused,m.groups()
        print(f'MYSQL_NATIVE_COMMIT_FAULT_OK transport={transport} committed_once=true client_error=true discard=1 recovered=true drained=true',flush=True)
    finally:
        relay.close()

try:
    for mode in (True,False):exercise(mode)
finally:
    sql('DROP TABLE IF EXISTS tensekai_native_fault')
