"""Initialize ownership of the separate persistent mount, then drop root."""
import os
from pathlib import Path
import pwd
import sys

if os.getuid()==0:
    user=pwd.getpwnam('quant')
    directory=Path(os.environ.get('QUANT_LAB_DATA_DIR','/quant-data'))
    directory.mkdir(parents=True,exist_ok=True)
    os.chown(directory,user.pw_uid,user.pw_gid)
    for name in ('quant_lab.sqlite3','quant_lab.sqlite3-wal','quant_lab.sqlite3-shm','worker.lock'):
        path=directory/name
        if path.exists() and not path.is_symlink():
            os.chown(path,user.pw_uid,user.pw_gid)
    os.setgroups([])
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)
os.execvp(sys.argv[1],sys.argv[1:])
