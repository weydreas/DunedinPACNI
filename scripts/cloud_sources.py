"""Private, explicitly retained original series, independent of job cleanup."""
import hashlib
import json
import os
import re
import shutil
import tempfile

ID=re.compile(r"[0-9a-f]{32}\Z")
MAX_VIEW=256*1024**2
MAX_UPLOAD=2*1024**3

def key(study,catalog,series):
    values=(study,catalog,series)
    if not all(isinstance(v,str) and ID.fullmatch(v) for v in values):
        raise ValueError("Invalid source identity")
    return "-".join(values)

def digest(path):
    if path.is_symlink() or not path.is_file(): raise ValueError("Invalid source file")
    h=hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda:f.read(1024**2),b""): h.update(chunk)
    return h.hexdigest()

class Sources:
    # All public operations are serialized by the owning Store lock.
    def __init__(self,root):
        self.root=root
        root.mkdir(exist_ok=True,mode=0o700)
        if root.is_symlink() or (os.name=="posix" and root.stat().st_mode & 0o077):
            raise ValueError("Unsafe source storage")

    def path(self,study,catalog,series):
        return self.root/key(study,catalog,series)

    def descriptor(self,study,catalog,series):
        p=self.path(study,catalog,series)
        if p.is_symlink() or not p.is_dir(): raise ValueError("No retained source")
        manifest=p/"source.json"
        if manifest.is_symlink(): raise ValueError("Unsafe source manifest")
        info=json.loads(manifest.read_text(encoding="utf-8"))
        if (info["study_id"],info["catalog_id"],info["series_id"])!=(study,catalog,series):
            raise ValueError("Source identity mismatch")
        if info["format"] not in ("dicom","nifti") or info["extension"] not in (".dcm",".nii",".nii.gz"):
            raise ValueError("Invalid source format")
        if not 1<=info["count"]<=3000 or not 0<info["bytes"]<=MAX_UPLOAD or len(info["files"])!=info["count"]:
            raise ValueError("Invalid source manifest")
        if "identity_binding" in info and info["identity_binding"]!="operator_confirmed_map":raise ValueError("Invalid source binding provenance")
        for i,row in enumerate(info["files"],1):
            f=p/(f"{i:06d}"+info["extension"])
            if f.is_symlink() or not f.is_file() or f.stat().st_size!=row["bytes"]:
                raise ValueError("Missing or changed source file")
        return p,info

    def summary(self,study,catalog,series):
        p,info=self.descriptor(study,catalog,series)
        out={k:info[k] for k in ("study_id","catalog_id","series_id","format","extension","count","bytes")}
        if "identity_binding" in info:out["identity_binding"]=info["identity_binding"]
        v=p/"view.nii.gz";meta=p/"view.json"
        if v.is_file() and not v.is_symlink() and meta.is_file() and not meta.is_symlink():
            try:
                view=json.loads(meta.read_text(encoding="utf-8"))
                if 0<v.stat().st_size==view["bytes"]<=MAX_VIEW and re.fullmatch(r"[a-f0-9]{64}",view["sha256"]):
                    out["view"]=view
            except (OSError,ValueError,TypeError,KeyError): pass
        return out

    def list(self):
        rows=[]
        for p in self.root.iterdir():
            parts=p.name.split("-")
            if len(parts)!=3: continue
            try: rows.append(self.summary(*parts))
            except (OSError,ValueError,KeyError,TypeError): pass
        return rows

    def retain(self,folder,meta):
        ids=tuple(meta[k] for k in ("study_id","catalog_id","series_id"))
        target=self.path(*ids)
        src=folder/"input"
        if src.is_symlink(): raise ValueError("Unsafe input")
        rows=[]
        for i in range(1,meta["count"]+1):
            f=src/(f"{i:06d}"+meta["extension"])
            rows.append({"bytes":f.stat().st_size,"sha256":digest(f)})
        if sum(r["bytes"] for r in rows)!=meta["bytes"]: raise ValueError("Input byte count mismatch")
        info={k:meta[k] for k in ("study_id","catalog_id","series_id","format","extension","count","bytes")}
        info["files"]=rows
        if meta.get("identity_binding")=="operator_confirmed_map":info["identity_binding"]=meta["identity_binding"]
        if target.exists() or target.is_symlink():
            _,old=self.descriptor(*ids)
            if info!=old: raise ValueError("Different source already retained; no overwrite")
            for i,row in enumerate(rows,1):
                if digest(target/(f"{i:06d}"+info["extension"]))!=row["sha256"]:
                    raise ValueError("Retained source digest mismatch")
            return
        with tempfile.TemporaryDirectory(dir=self.root,prefix=".stage-") as tmp:
            stage=self.root/os.path.basename(tmp)/"source";stage.mkdir(mode=0o700)
            for i,row in enumerate(rows,1):
                name=f"{i:06d}"+info["extension"]
                f=stage/name;shutil.copyfile(src/name,f);f.chmod(0o600)
                if digest(f)!=row["sha256"]: raise ValueError("Source copy verification failed")
            (stage/"source.json").write_text(json.dumps(info),encoding="utf-8")
            (stage/"source.json").chmod(0o600)
            os.rename(stage,target)

    def reuse(self,folder,meta):
        p,info=self.descriptor(*(meta[k] for k in ("study_id","catalog_id","series_id")))
        if any(meta[k]!=info[k] for k in ("format","extension","count","bytes")):
            raise ValueError("Source does not match request")
        if "identity_binding" in info:meta["identity_binding"]=info["identity_binding"]
        for i,row in enumerate(info["files"],1):
            name=f"{i:06d}"+info["extension"]
            dst=folder/"input"/name
            shutil.copyfile(p/name,dst);dst.chmod(0o600)
            if digest(dst)!=row["sha256"]: raise ValueError("Retained source digest mismatch")

    def publish_view(self,folder,meta):
        p,_=self.descriptor(*(meta[k] for k in ("study_id","catalog_id","series_id")))
        if (p/"view.json").exists(): return  # immutable first validated conversion
        src=folder/"source-view.nii.gz"
        if src.is_symlink() or not src.is_file(): return
        size=src.stat().st_size
        if not 0<size<=MAX_VIEW: raise ValueError("Source view exceeds limit")
        info={"bytes":size,"sha256":digest(src)}
        with tempfile.TemporaryDirectory(dir=p,prefix=".view-") as tmp:
            from pathlib import Path
            t=Path(tmp);f=t/"view.nii.gz"
            shutil.copyfile(src,f);f.chmod(0o600)
            if digest(f)!=info["sha256"]: raise ValueError("View copy verification failed")
            (t/"view.json").write_text(json.dumps(info),encoding="utf-8")
            (t/"view.json").chmod(0o600)
            os.replace(f,p/"view.nii.gz")
            os.replace(t/"view.json",p/"view.json")

    def open_view(self,study,catalog,series):
        p,_=self.descriptor(study,catalog,series)
        info=self.summary(study,catalog,series).get("view")
        if not info: raise ValueError("Original preview unavailable")
        return (p/"view.nii.gz").open("rb"),info

    def delete(self,study,catalog,series):
        p=self.path(study,catalog,series)
        if p.is_symlink(): raise ValueError("Unsafe source path")
        if p.exists(): shutil.rmtree(p)
