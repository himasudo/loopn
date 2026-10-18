"""Trusted, standalone Code Mode stdio supervisor inside its private namespaces.

Forwards bytes unchanged. Observes only bounded, uncompressed gRPC protobuf
Execute/ExecuteEvent messages from the pinned protocol. Unknown traffic earns
no witness. Never logs/stores cell source, output, identifiers or private data.
The child receives stdio only; the private audit socket stays with this
non-dumpable supervisor and is inaccessible from the child's mount tree.
"""
import ctypes
import json
import os
import selectors
import signal
import socket
import struct
import subprocess
import sys
import time


MAX_MESSAGE=1024*1024
MAX_STREAMS=32


def fields(raw):
    if not isinstance(raw,bytes) or len(raw)>MAX_MESSAGE: raise ValueError()
    index=0;result={}
    def integer():
        nonlocal index
        value=shift=0
        for _ in range(10):
            if index>=len(raw):raise ValueError()
            byte=raw[index];index+=1;value|=(byte&127)<<shift
            if not byte&128:return value
            shift+=7
        raise ValueError()
    while index<len(raw):
        key=integer();number,wire=key>>3,key&7
        if not 1<=number<=64:raise ValueError()
        if wire==0:value=integer()
        elif wire==2:
            size=integer()
            if size>MAX_MESSAGE or index+size>len(raw):raise ValueError()
            value=raw[index:index+size];index+=size
        elif wire in (1,5):
            size=8 if wire==1 else 4
            if index+size>len(raw):raise ValueError()
            value=raw[index:index+size];index+=size
        else:raise ValueError()
        result.setdefault(number,[]).append((wire,value))
    return result


def one(value,number,wire):
    rows=value.get(number)
    if not isinstance(rows,list) or len(rows)!=1 or rows[0][0]!=wire:raise ValueError()
    return rows[0][1]


class ExecutionWitness:
    """Pure bounded parser; evidence only, never an execution/approval grant."""
    def __init__(self):
        self.streams={};self.requests={};self.started={};self.completed=False;self.disabled=False
        self.frames={False:bytearray(),True:bytearray()};self.preface=bytearray()
    def feed(self,data, *, response=False):
        if self.disabled:return
        try:self._feed(data,response)
        except (ValueError,KeyError,TypeError,UnicodeError):
            self.disabled=True;self.completed=False;self.streams.clear();self.requests.clear();self.started.clear()
            for value in self.frames.values():value.clear()
    def _feed(self,data,response):
        if not isinstance(data,bytes) or len(data)>65536:raise ValueError()
        if not response and len(self.preface)<24:
            needed=24-len(self.preface);self.preface.extend(data[:needed]);data=data[needed:]
            if not b'PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n'.startswith(self.preface):raise ValueError()
            if len(self.preface)<24:return
        frames=self.frames[response];frames.extend(data)
        if len(frames)>131072:raise ValueError()
        while len(frames)>=9:
            size=int.from_bytes(frames[:3],'big');kind,flags=frames[3:5];stream=int.from_bytes(frames[5:9],'big')&0x7fffffff
            if size>65536:raise ValueError()
            if len(frames)<9+size:return
            payload=bytes(frames[9:9+size]);del frames[:9+size]
            if kind!=0:continue  # Headers/settings/window updates are opaque, unchanged.
            if stream==0 or not stream&1:raise ValueError()
            if flags&8:
                if not payload or payload[0]>=len(payload):raise ValueError()
                payload=payload[1:len(payload)-payload[0]]
            key=(response,stream)
            if key not in self.streams:
                if len(self.streams)>=MAX_STREAMS:raise ValueError()
                self.streams[key]=bytearray()
            pending=self.streams[key];pending.extend(payload)
            if len(pending)>MAX_MESSAGE+5:raise ValueError()
            while len(pending)>=5:
                size=int.from_bytes(pending[1:5],'big')
                if pending[0]!=0 or size>MAX_MESSAGE:raise ValueError()
                if len(pending)<5+size:break
                message=bytes(pending[5:5+size]);del pending[:5+size]
                self.message(stream,message,response=response)
            if flags&1:
                if pending:raise ValueError()
                del self.streams[key]
    def message(self,stream,raw, *, response=False):
        value=fields(raw)
        if not response:
            # Only ExecuteRequest in the reviewed proto has these four
            # singular strings. Other methods are not interpreted as execution.
            if not all(n in value for n in (1,2,3,4)):return
            if set(value)-set(range(1,8)):return
            strings=[one(value,n,2) for n in (1,2,3,4)]
            if any(not 0<len(v)<=256 for v in strings[:3]) or len(strings[3])>65536:return
            for item in strings:item.decode('utf-8','strict')
            if stream in self.requests or len(self.requests)>=MAX_STREAMS:raise ValueError()
            self.requests[stream]=strings[1]  # transient execution ID only
        elif stream in self.requests:
            if set(value)=={1}:
                started=fields(one(value,1,2))
                if one(started,1,2)!=self.requests[stream]:raise ValueError()
                cell=one(started,2,2)
                if not 0<len(cell)<=256:raise ValueError()
                self.started[stream]=cell
            elif set(value)=={2}:
                outcome=fields(one(value,2,2))
                if stream not in self.started or one(outcome,1,2)!=self.started[stream]:raise ValueError()
                if 5 not in outcome or 3 in outcome or 4 in outcome:return
                completed=fields(one(outcome,5,2))
                if completed:return  # any optional error_text disqualifies completion
                self.completed=True


def main():
    process=None
    try:
        if len(sys.argv)!=2 or len(sys.argv[1])!=64 or any(c not in '0123456789abcdef' for c in sys.argv[1]):return 125
        # A Code Mode exploit must not inspect/steal the audit socket from its
        # parent via proc/mem/pidfd. This is a per-process setting, not host policy.
        libc=ctypes.CDLL(None,use_errno=True)
        if libc.prctl(4,0,0,0,0)!=0:return 125  # PR_SET_DUMPABLE=0
        os.set_inheritable(3,False)
        audit=socket.socket(fileno=3);audit.settimeout(.2)
        process=subprocess.Popen(('/host','--listen','grpc+stdio://'),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,close_fds=True,env={'PATH':'/usr/bin:/bin','HOME':'/tmp','LANG':'C.UTF-8'},cwd='/tmp')
        witness=ExecutionWitness();sent=False;end=time.monotonic()+300
        input_open=output_open=True;to_child=bytearray();to_parent=bytearray()
        for fd in (0,1,process.stdin.fileno(),process.stdout.fileno()):os.set_blocking(fd,False)
        while output_open or to_parent:
            if time.monotonic()>=end:return 125
            with selectors.DefaultSelector() as selector:
                if input_open and len(to_child)<65536:selector.register(0,selectors.EVENT_READ,'input')
                if to_child:selector.register(process.stdin,selectors.EVENT_WRITE,'child')
                if output_open and len(to_parent)<65536:selector.register(process.stdout,selectors.EVENT_READ,'output')
                if to_parent:selector.register(1,selectors.EVENT_WRITE,'parent')
                for key,_ in selector.select(.1):
                    if key.data in ('input','output'):
                        target=to_child if key.data=='input' else to_parent
                        data=os.read(key.fd,min(16384,65536-len(target)))
                        if data:
                            target.extend(data);witness.feed(data,response=key.data=='output')
                        elif key.data=='input':input_open=False
                        else:output_open=False
                    else:
                        queue=to_child if key.data=='child' else to_parent
                        try:count=os.write(key.fd,queue)
                        except BlockingIOError:continue
                        if count<=0:return 125
                        del queue[:count]
                if not input_open and not to_child and not process.stdin.closed:process.stdin.close()
                if witness.completed and not witness.disabled and not sent:
                    raw=json.dumps({'schema':'loopn.code-mode-witness.v1','nonce':sys.argv[1],'completed':True},separators=(',',':')).encode()
                    audit.sendall(struct.pack('!I',len(raw))+raw);sent=True
        return process.wait(timeout=1)
    except (OSError,ValueError,KeyError,subprocess.TimeoutExpired):return 125
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            try:process.wait(timeout=1)
            except subprocess.TimeoutExpired:pass


if __name__=='__main__':raise SystemExit(main())
