import os,secrets,socket,subprocess,sys,tempfile,time,urllib.request,json
from pathlib import Path
from cryptography.fernet import Fernet

root=Path.cwd(); out=root/'artifacts/product-reset'
children=[]; logs=[]
for port in (8100,3100):
 with socket.socket() as sock:assert sock.connect_ex(('127.0.0.1',port))!=0,f'Port {port} already in use; preserve existing listener.'
env={k:v for k,v in os.environ.items() if k.upper() in ('PATH','SYSTEMROOT','WINDIR','TEMP','TMP','COMSPEC','PATHEXT','LOCALAPPDATA','APPDATA','USERPROFILE','PROGRAMFILES','PROGRAMFILES(X86)')}
with tempfile.TemporaryDirectory(prefix='mercurivops-p0-',ignore_cleanup_errors=True) as tmp:
 env.update(PYTHONPATH=str(root),MERCURIVOPS_DATABASE='sqlite:///'+str(Path(tmp)/'review.sqlite3').replace('\\','/'),MERCURIVOPS_PERSISTENCE_MODE='test',MERCURIVOPS_WEB_ORIGIN='http://127.0.0.1:3100',MERCURIVOPS_ENCRYPTION_KEY=Fernet.generate_key().decode(),MERCURIVOPS_LOCAL_VAULT_DIR=str(Path(tmp)/'vault'),NEXT_TELEMETRY_DISABLED='1')
 try:
  for cmd,cwd,name,url in [([sys.executable,'-m','uvicorn','foundation.app:app','--host','127.0.0.1','--port','8100','--no-access-log'],root,'ux-api','http://127.0.0.1:8100/health'),(['node','node_modules/next/dist/bin/next','start','--hostname','127.0.0.1','--port','3100'],root/'apps/web','ux-web','http://127.0.0.1:3100')]:
   log=(out/(name+'.log')).open('w');logs.append(log)
   child=subprocess.Popen(cmd,cwd=cwd,env=env,stdout=log,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW);children.append(child)
   deadline=time.monotonic()+45
   while time.monotonic()<deadline:
    assert child.poll() is None,f'{name} exited; inspect local log'
    try:
     with urllib.request.urlopen(url,timeout=1) as response:
      if response.status==200:break
    except Exception:time.sleep(.25)
   else:raise TimeoutError(name)
  probe=out/(sys.argv[1] if len(sys.argv)>1 else 'ux-probe.mjs')
  assert probe.resolve().is_relative_to(out.resolve())
  result=subprocess.run(['node',str(probe)],cwd=root,env=env,timeout=100)
  if result.returncode:raise RuntimeError(f'UX probe exit {result.returncode}')
 finally:
  for child in reversed(children):
   child.terminate()
  for child in children:
   try:child.wait(timeout=10)
   except subprocess.TimeoutExpired:child.kill();child.wait()
  for log in logs:log.close()
  # Retry only files inside this exact disposable directory after owned processes exit.
  for suffix in ('','-wal','-shm','-journal'):
   target=Path(tmp)/('review.sqlite3'+suffix)
   assert target.resolve().is_relative_to(Path(tmp).resolve())
   for attempt in range(10):
    try:target.unlink(missing_ok=True);break
    except PermissionError:time.sleep(.2)
  (out/'ux-cleanup.json').write_text(json.dumps({'owned_servers_stopped':all(c.poll() is not None for c in children),'customer_state_touched':False,'database':'Disposable synthetic SQLite, test mode; no PostgreSQL qualification claimed.'},indent=2)+'\n')
