"""Windows-only local pipe with explicit, single-client capability."""
import json
import secrets
import sys
import os
import time

MAX_FRAME=65536
def api():
    # pip --target does not process pywin32.pth automatically.
    import site
    for base in tuple(sys.path):
        if base and os.path.isdir(os.path.join(base,"win32")):
            site.addsitedir(base)
            dll=os.path.join(base,"pywin32_system32")
            if os.path.isdir(dll):
                # Keep the DLL search handle alive.
                _dll_handles.append(os.add_dll_directory(dll))
    import win32pipe, win32file, win32security, win32api, win32con, pywintypes
    return win32pipe,win32file,win32security,win32api,win32con,pywintypes

_dll_handles=[]

def frame(value):
    data=json.dumps(value,ensure_ascii=False,separators=(",",":")).encode("utf-8")+b"\n"
    if len(data)>MAX_FRAME:raise ValueError("MESSAGE_TOO_LARGE")
    return data

class Broker:
    def __init__(self,session):
        self.session=session
        self.handle=None
        self.connected=False
        self.pending=b""
        self.name="LifeTrace-MCP-"+secrets.token_hex(24)
        self.token=secrets.token_urlsafe(32)
        pipe,file,sec,win,con,types=api()
        token=sec.OpenProcessToken(win.GetCurrentProcess(),con.TOKEN_QUERY)
        try:
            groups=sec.GetTokenInformation(token,sec.TokenGroups)
            sid=next(s for s,flags in groups if flags&0xc0000000==0xc0000000)
        finally:token.Close()
        acl=sec.ACL()
        # Do not grant FILE_CREATE_PIPE_INSTANCE (0x4).
        acl.AddAccessAllowedAce(sec.ACL_REVISION, 0x100000|0x1|0x2|0x80|0x100, sid)
        sd=sec.SECURITY_DESCRIPTOR()
        sd.SetSecurityDescriptorDacl(1,acl,0)
        sa=types.SECURITY_ATTRIBUTES()
        sa.SECURITY_DESCRIPTOR=sd
        self.handle=pipe.CreateNamedPipe(r"\\.\pipe"+chr(92)+self.name,
              3|0x80000, 1|8,1,MAX_FRAME,MAX_FRAME,0,sa)
        self.api=(pipe,file,sec,win,con,types)

    def stop(self):
        self.session.stop()
        if self.handle:
            self.handle.Close()
            self.handle=None
        self.pending=b""
        self.token=""

    def pump(self):
        if not self.handle:return
        try:
            self.session.check()
            pipe,file,*_=self.api
            if not self.connected:
                try:pipe.ConnectNamedPipe(self.handle,None)
                except self.api[-1].error as exc:
                    if exc.winerror==536:return
                    if exc.winerror!=535:raise
                self.connected=True
            # Peek distinguishes an idle connection from a broken pipe. Failure revokes.
            _,available,_=pipe.PeekNamedPipe(self.handle,0)
            if not available:return
            _,data=file.ReadFile(self.handle,min(available,MAX_FRAME))
            self.pending+=data
            if len(self.pending)>MAX_FRAME:raise ValueError("MESSAGE_TOO_LARGE")
            if b"\n" not in self.pending:return
            line,extra=self.pending.split(b"\n",1)
            if extra:raise ValueError("PIPE_PROTOCOL")
            self.pending=b""
            try:
                req=json.loads(line)
                if not isinstance(req,dict) or not secrets.compare_digest(req.get("token",""),self.token):
                    self.stop()
                    return
                result={"result":self.session.run(req.get("name"),req.get("args"))}
            except (ValueError,TypeError,KeyError) as exc:
                from mcp_memory import Denied
                result={"error":str(exc) if isinstance(exc,Denied) else "INVALID_REQUEST"}
            self.session.check()
            packet=frame(result)
            status,written=file.WriteFile(self.handle,packet)
            if status or written!=len(packet):raise ValueError("PIPE_WRITE")
        except Exception:
            self.stop()

class Client:
    def __init__(self,name,token):
        import re
        if not re.fullmatch(r"LifeTrace-MCP-[0-9a-f]{48}",name):
            raise ValueError("INVALID_PIPE")
        self.api=api()
        self.token=token
        self.h=self.api[1].CreateFile(r"\\.\pipe"+chr(92)+name,0x100000|0x1|0x2|0x80|0x100,0,None,3,0,None)

    def close(self):
        if self.h:self.h.Close();self.h=None

    def call(self,name,args):
        f=self.api[1]
        f.WriteFile(self.h,frame({"name":name,"args":args,"token":self.token}))
        data=b""
        while b"\n" not in data:
            _,chunk=f.ReadFile(self.h,MAX_FRAME)
            if not chunk:raise ValueError("ACCESS_REVOKED")
            data+=chunk
            if len(data)>MAX_FRAME:raise ValueError("MESSAGE_TOO_LARGE")
        res=json.loads(data)
        if "error" in res:raise ValueError(res["error"])
        return res["result"]
