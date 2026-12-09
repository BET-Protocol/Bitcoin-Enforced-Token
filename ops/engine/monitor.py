"""Single read-only status collection. External supervisor may schedule it.
No daemon install, no automatic signing, no remote status endpoint.
"""
import argparse,json,subprocess,os,tempfile,sys,time
from pathlib import Path
from audit import require

def atomic_status(path,value):
    path=Path(path);require(path.parent.is_dir() and not path.is_symlink(),'unsafe status path');fd,p=tempfile.mkstemp(prefix='.bet-status-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as f:json.dump(value,f,sort_keys=True);f.write('\n');f.flush();os.fsync(f.fileno())
        os.replace(p,path);d=os.open(path.parent,os.O_DIRECTORY);os.fsync(d);os.close(d)
    finally:
        if os.path.exists(p):os.unlink(p)

def main():
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('--store',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args();script=Path(__file__).resolve().with_name('bet_operator.py');cmd=[sys.executable,str(script),'--config',str(a.config),'--store',str(a.store),'status'];stamp=int(time.time())
    try:
        r=subprocess.run(cmd,capture_output=True,text=True,timeout=300,check=True);report=json.loads(r.stdout);require(report.get('read_only') is True and report.get('mainnet_release_authorized') is False,'bad report');value={'timestamp_unix':stamp,'status':'OBSERVED','observation':report,'signing_permitted':False}
    except Exception:value={'timestamp_unix':stamp,'status':'BLOCKED_OR_UNAVAILABLE','signing_permitted':False}
    atomic_status(a.output,value);print(value['status']);return 0 if value['status']=='OBSERVED' else 1
if __name__=='__main__':sys.exit(main())
