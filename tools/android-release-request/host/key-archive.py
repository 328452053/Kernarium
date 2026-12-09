# SPDX-License-Identifier: GPL-2.0-or-later
"""Deterministic in-memory ustar and the sealed names/types manifest."""
import hashlib
import io
import os
from pathlib import Path
import random
import re
import stat
import sys
import tarfile


def records(path):
    root=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_DIRECTORY)
    try:
        info=os.fstat(root)
        if info.st_uid!=os.getuid() or info.st_mode&0o077:
            raise ValueError("key source permissions")
        result={}
        for name in sorted(os.listdir(root)):
            info=os.stat(name,dir_fd=root,follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                result[name]=(True,os.readlink(name,dir_fd=root))
            elif stat.S_ISREG(info.st_mode) and not info.st_mode&0o077:
                with os.fdopen(os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=root),"rb") as f:
                    result[name]=(False,f.read(1<<20))
            else:
                raise ValueError("invalid key member metadata")
        return result
    finally:
        os.close(root)


def dummy(seed):
    generator=random.Random(seed)
    result={f"{name}.{extension}":(False,generator.randbytes(size))
            for name in ["releasekey",*[f"fixture{i:02d}" for i in range(66)]]
            for extension,size in (("pk8",1217),("x509.pem",1675))}
    for ext in ("pk8","x509.pem"):
        result["testkey."+ext]=(True,"releasekey."+ext)
    return result


def archive(members):
    if sum(link for link,_ in members.values())!=2 or len(members)!=136:
        raise ValueError("key member count")
    for name,(link,value) in members.items():
        if not re.fullmatch(r"[A-Za-z0-9_.-]+",name) or name in (".","..") or (link and (value not in members or members[value][0])):
            raise ValueError("key member or link shape")
    out=io.BytesIO()
    with tarfile.open(fileobj=out,mode="w",format=tarfile.USTAR_FORMAT) as bundle:
        for name,(link,value) in sorted(members.items()):
            member=tarfile.TarInfo(name)
            member.mode=0o600
            if link:
                member.type=tarfile.SYMTYPE
                member.linkname=value
                bundle.addfile(member)
            else:
                member.size=len(value)
                bundle.addfile(member,io.BytesIO(value))
    head="".join(f"{'l' if link else 'f'} {name}\n" for name,(link,_) in sorted(members.items())).encode()
    return out.getvalue(),head+b"self="+hashlib.sha256(head).hexdigest().encode()+b"\n"


if __name__=="__main__":
    mode,*args=sys.argv[1:]
    data,manifest=archive(dummy(args[0] if args else "dry") if mode in ("--dummy","--check-only") else records(Path(args[0])))
    if mode=="--check-only":
        if len(data)!=317440:
            raise SystemExit("dummy archive shape")
        print("PASS dummy key archive 134+2 members, 317440 bytes")
    elif mode in ("--dummy","--manifest"):
        sys.stdout.buffer.write(manifest if mode=="--manifest" else data)
    else:
        raise SystemExit(64)
