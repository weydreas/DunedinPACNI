"""Private single-operator hybrid MRI server. Use VPN + TLS or SSH forwarding."""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import threading
import time
import cloud_progress
import cloud_followup as followup
from cloud_sources import Sources, digest
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

CODE=Path(__file__).resolve().parents[1]
ID=re.compile(r"[0-9a-f]{32}\Z")
METHODS={"native","synthsr","supersynth","supersynth_isolated","clinical","clinical_fs74"}
CLINICAL_METHODS={"clinical","clinical_fs74"}
RETAINABLE_METHODS=METHODS-{"native"}
BATCH_METHODS={"native","synthsr","supersynth_isolated","clinical_fs74"}


def report_type(r):
    """Read-time compatibility for legacy brain-age reports; never rewrite them."""
    if "report_type" in r:
        value=r["report_type"]
        return value if isinstance(value,str) and value else "unknown"
    return "brain_age" if r.get("method") in METHODS else "unknown"

MODEL_ACTIONS={"status":("print_cloud_snapshot()",""),"download-super":("download_super()",""),
               "install-synthsr-image":("sr.prepare_image()",""),
               "download-synthsr-weights":("sr.download_model()",""),
               "restore-fs82-image":("restore_fs82_image()","DOWNLOAD 8.2\n"),
               "install-runtime":("install_runtime()","DOWNLOAD 8.2\n"),
               "prepare-synthsr":("sr.prepare()",""),
               "delete-synthsr":("remove_cache('synthsr')","DELETE synthsr\n"),
               "delete-super":("remove_cache('supersynth')","DELETE supersynth\n"),
               "delete-synthsr-image":("remove_synthsr_image()","DELETE IMAGE\n"),
               "delete-fs82-image":("remove_fs82_image()","DELETE FS82\n")}
MAX_UPLOAD=2*1024**3
MAX_FILES=3000
MAX_RECONSTRUCTION=256*1024**2
EXTRA_CONTRASTS=("T2","FLAIR")
SUPER_RETAIN_METHODS={"supersynth","supersynth_isolated"}

def retained_limit(meta):
    return MAX_RECONSTRUCTION*(3 if meta["method"] in SUPER_RETAIN_METHODS else 1) if meta.get("retain_reconstruction") else 0
ACTIVE={"uploading","running"}
ITERATIONS=600_000
MIN_PASSWORD_LENGTH=12


def now(): return datetime.now(timezone.utc).isoformat()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path,obj):
    tmp=path.with_name("."+path.name+"-"+secrets.token_hex(8))
    try:
        with tmp.open("x",encoding="utf-8") as f:
            json.dump(obj,f,ensure_ascii=False,allow_nan=False)
            f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


def checked_id(value):
    if not isinstance(value,str) or not ID.fullmatch(value):
        raise ValueError("Invalid identifier")
    return value


def private_root(path):
    root=path.expanduser().resolve()
    if root==CODE or CODE in root.parents or root in CODE.parents:
        raise ValueError("Data directory must be outside source checkout")
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    if root.stat().st_mode & 0o077:
        raise ValueError("Data directory must be private (chmod 700)")
    return root


def password_hash(password,salt):
    return hashlib.pbkdf2_hmac("sha256",password.encode(),salt,ITERATIONS).hex()


def initialize(root):
    path=root/"auth.json"
    if path.exists(): raise ValueError("Auth already configured")
    pw=getpass.getpass(f"Web password ({MIN_PASSWORD_LENGTH}+ characters): ")
    if not MIN_PASSWORD_LENGTH<=len(pw)<=1024:
        raise ValueError(f"Password must contain {MIN_PASSWORD_LENGTH}-1024 characters")
    if getpass.getpass("Repeat: ")!=pw:
        raise ValueError("Passwords do not match")
    salt=secrets.token_bytes(32)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as f: json.dump({"salt":salt.hex(),"hash":password_hash(pw,salt)},f)
    print("Username: pacni")


def authenticated(header,auth):
    try:
        if not header or not header.startswith("Basic ") or len(header)>4096: return False
        user,sep,pw=base64.b64decode(header[6:],validate=True).decode().partition(":")
        return bool(sep and user=="pacni" and len(pw)<=1024 and
                    hmac.compare_digest(password_hash(pw,bytes.fromhex(auth["salt"])),auth["hash"]))
    except (ValueError,TypeError,KeyError,UnicodeError): return False


def rootless_available():
    result=subprocess.run(["docker","info","--format","{{json .SecurityOptions}}"],
                          capture_output=True,text=True,timeout=25)
    if result.returncode or "name=rootless" not in result.stdout:
        raise ValueError("Use isolated rootless Docker for cloud operations")


def no_active_job_container(id):
    result=subprocess.run(["docker","ps","-q","--filter","label=pacni.cloud.job="+checked_id(id)],
                          capture_output=True,text=True,timeout=25)
    if result.returncode or result.stdout.strip():
        raise ValueError("Check Docker: job containers may still be active")


def clean_request(req):
    if not isinstance(req,dict): raise ValueError("Invalid request")
    study=checked_id(req.get("study_id"))
    exam=req.get("exam_date")
    if not isinstance(exam,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",exam):
        raise ValueError("Explicit examination date required")
    if date.fromisoformat(exam)>date.today(): raise ValueError("Examination date in future")
    method=req.get("method")
    contrast=req.get("contrast")
    fmt=req.get("format")
    ext=req.get("extension")
    count=req.get("count");total=req.get("bytes")
    if method not in METHODS or contrast not in {"T1","T2","FLAIR","other"} or fmt not in {"nifti","dicom"}:
        raise ValueError("Invalid method/contrast/format")
    if method=="native" and contrast!="T1": raise ValueError("Native reconstruction requires T1")
    if type(count)!=int or not 1<=count<=MAX_FILES or type(total)!=int or not 0<total<=MAX_UPLOAD:
        raise ValueError("Upload exceeds pilot limits (2 GiB / 3000 files)")
    if fmt=="nifti" and (count!=1 or ext not in (".nii",".nii.gz")):
        raise ValueError("One NIfTI file required")
    if fmt=="dicom": ext=".dcm"
    if req.get("confirm") is not True: raise ValueError("Explicit transfer confirmation required")
    clean={"study_id":study,"exam_date":exam,"method":method,"contrast":contrast,
           "format":fmt,"extension":ext,"count":count,"bytes":total}
    retain=req.get("retain_reconstruction",False)
    if type(retain)!=bool or (retain and method not in RETAINABLE_METHODS):
        raise ValueError("Invalid reconstruction retention request")
    clean["retain_reconstruction"]=retain
    work=req.get("retain_clinical_work",False)
    if type(work)!=bool:
        raise ValueError("Invalid clinical working data retention request")
    if work: clean["retain_clinical_work"]=True
    if "catalog_id" in req or "series_id" in req:
        clean.update(catalog_id=checked_id(req.get("catalog_id")),series_id=checked_id(req.get("series_id")))
    for flag in ("retain_source","reuse_source"):
        value=req.get(flag,False)
        if type(value)!=bool or (value and "catalog_id" not in clean):
            raise ValueError("Source storage requires a registered series")
        if value: clean[flag]=True
    if clean.get("retain_source") and clean.get("reuse_source"):
        raise ValueError("Choose upload or reuse")
    if "identity_binding" in req:
        if req["identity_binding"]!="operator_confirmed_map" or "catalog_id" not in clean or clean.get("reuse_source"):
            raise ValueError("Invalid operator-confirmed source binding")
        clean["identity_binding"]=req["identity_binding"]
    refine=req.get("flair_refine",False)
    if type(refine)!=bool or ("flair" in req and not refine):
        raise ValueError("Invalid FLAIR refinement request")
    clean["flair_refine"]=refine
    retain_stats=req.get("retain_morphometry_stats",False)
    if type(retain_stats)!=bool or (retain_stats and refine):
        raise ValueError("Separate morphometry statistics retention requires explicit non-FLAIR experiment")
    if retain_stats:clean["retain_morphometry_stats"]=True
    defer=req.get("defer_score",False)
    if type(defer)!=bool or (defer and (not refine or method!="native" or "batch_methods" in req)):
        raise ValueError("Separate measured refinement requires one native T1")
    if defer: clean.update(defer_score=True,operation="flair_refine")
    if refine:
        if method in CLINICAL_METHODS or contrast!="T1" or "catalog_id" not in clean:
            raise ValueError("FLAIR refinement requires registered T1 and standard recon-all")
        flair=req.get("flair")
        required={"series_id","format","extension","count","bytes","reuse_source"}
        if not isinstance(flair,dict) or not required<=set(flair)<=required|{"identity_binding"}:
            raise ValueError("Select measured 3D FLAIR from the same examination")
        fid=checked_id(flair["series_id"])
        ff,fe,fc,fb=flair["format"],flair["extension"],flair["count"],flair["bytes"]
        if fid==clean["series_id"] or ff not in ("dicom","nifti") or type(flair["reuse_source"])!=bool:
            raise ValueError("Invalid distinct FLAIR source")
        if type(fc)!=int or not 1<=fc<=MAX_FILES-count or type(fb)!=int or not 0<fb<=MAX_UPLOAD-total:
            raise ValueError("Combined T1/FLAIR exceeds pilot upload limits")
        if ff=="nifti" and (fc!=1 or fe not in (".nii",".nii.gz")):
            raise ValueError("One FLAIR NIfTI required")
        if ff=="dicom": fe=".dcm"
        clean["flair"]={"study_id":study,"catalog_id":clean["catalog_id"],"series_id":fid,
                        "format":ff,"extension":fe,"count":fc,"bytes":fb,"reuse_source":flair["reuse_source"]}
        if "identity_binding" in flair:
            if flair["identity_binding"]!="operator_confirmed_map" or flair["reuse_source"]:
                raise ValueError("Invalid operator-confirmed FLAIR binding")
            clean["flair"]["identity_binding"]=flair["identity_binding"]
    if "batch_methods" in req:
        plan=req["batch_methods"]
        if not isinstance(plan,list) or not 2<=len(plan)<=3 or "catalog_id" not in clean or contrast not in {"T1","T2","FLAIR"}:
            raise ValueError("A series of 2-3 methods requires registered measured T1, T2 or FLAIR")
        methods=[]
        for item in plan:
            if (not isinstance(item,dict) or set(item)!={"method","retain_reconstruction"} or
                not isinstance(item["method"],str) or item["method"] not in BATCH_METHODS or
                type(item["retain_reconstruction"])!=bool or (item["method"]=="native" and item["retain_reconstruction"])):
                raise ValueError("Invalid experiment method or retention")
            methods.append(item["method"])
        if contrast!="T1" and "native" in methods:raise ValueError("Native requires measured T1")
        if refine and any(m in CLINICAL_METHODS for m in methods):raise ValueError("Clinical requires separate FLAIR refinement of its saved T1")
        if len(set(methods))!=len(methods) or plan[0]!={"method":method,"retain_reconstruction":retain}:
            raise ValueError("Experiment methods must be distinct and match first job")
        clean["batch_methods"]=plan
    if work and not any(m in CLINICAL_METHODS for m in ([item["method"] for item in clean["batch_methods"]] if "batch_methods" in clean else [method])):
        raise ValueError("Clinical working data retention requires a Clinical method")
    return clean


CATALOG_REASONS={"metadata_missing","unsupported_dicom","heterogeneous","geometry_missing","duplicate_or_gap",
                 "coverage_or_dimensions","non_anatomical","high_resolution","resolution_or_contrast",
                 "manual_review","derived_source","unreadable","mixed_study","incomplete_group","upload_limit"}
CATALOG_KEYS={"series_id","format","count","exam_date","contrast","agent","acquisition","shape","voxel_mm",
              "thickness_mm","quality","recommendation","reason","selectable"}


def clean_catalog(req):
    # Fixed allowlist: never persist client paths, raw tags, UIDs, descriptions,
    # arbitrary strings or pixel data. Exact dates are still sensitive.
    import math
    def require(ok):
        if not ok: raise ValueError("Invalid series catalog")
    def enum(x,values):
        require(isinstance(x,str) and x in values)
        return x
    def scalar(x):
        require(type(x) in (int,float) and 0<x<=10000 and math.isfinite(x))
        return x
    def vector(x,element):
        if x is None: return None
        require(isinstance(x,list) and len(x)==3)
        return [element(v) for v in x]
    def dim(x):
        require(type(x)==int and 1<=x<=65535)
        return x
    required={"schema","study_id","catalog_id","homogeneity","series","confirm"}
    require(isinstance(req,dict) and required<=set(req)<=required|{"patient_code","study_code"})
    patient_code=req.get("patient_code")
    if patient_code is not None: patient_code=checked_id(patient_code)
    study_code=req.get("study_code")
    if study_code is not None: study_code=checked_id(study_code)
    require(type(req["schema"])==int and req["schema"]==1 and req["confirm"] is True)
    study=checked_id(req["study_id"]);revision=checked_id(req["catalog_id"])
    homogeneous=enum(req["homogeneity"],{"single_study","mixed","unverified"})
    if study_code is not None: require(homogeneous=="single_study")
    rows=req["series"];require(isinstance(rows,list) and 1<=len(rows)<=300)
    result=[];seen=set();total=0
    for row in rows:
        require(isinstance(row,dict) and CATALOG_KEYS<=set(row)<=CATALOG_KEYS|{"synthetic","size_bytes","header_details"})
        synthetic=row.get("synthetic",False);require(type(synthetic)==bool)
        sid=checked_id(row["series_id"]);require(sid not in seen);seen.add(sid)
        fmt=enum(row["format"],{"nifti","dicom"})
        count=row["count"];require(type(count)==int and 1<=count<=6000 and (fmt!="nifti" or count==1))
        total+=count;require(total<=6000)
        size=row.get("size_bytes")
        if "size_bytes" in row: require(type(size)==int and 0<size<=2**53-1)
        exam=row["exam_date"]
        if exam is not None:
            require(isinstance(exam,str) and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}",exam)))
            require(date.fromisoformat(exam)<=date.today())
        contrast=enum(row["contrast"],{"T1","T2","FLAIR","other","unknown"})
        agent=enum(row["agent"],{"documented","absent","unknown"})
        acquisition=enum(row["acquisition"],{"2D","3D","unknown"})
        shape=vector(row["shape"],dim);voxel=vector(row["voxel_mm"],scalar)
        thickness=None if row["thickness_mm"] is None else scalar(row["thickness_mm"])
        quality=enum(row["quality"],{"native_candidate","restoration_candidate","unknown"})
        rec=row["recommendation"]
        require(rec is None or isinstance(rec,str) and rec in {"native","supersynth"})
        reason=enum(row["reason"],CATALOG_REASONS)
        selectable=row["selectable"];require(type(selectable)==bool)
        require((shape is None)==(voxel is None))
        require((quality=="native_candidate" and rec=="native" and reason=="high_resolution" and contrast=="T1" and acquisition=="3D" and agent!="documented") or
                (quality=="restoration_candidate" and rec=="supersynth" and reason=="resolution_or_contrast" and contrast in {"T1","T2","FLAIR"}) or
                (quality=="unknown" and rec is None))
        if selectable:
            require(homogeneous!="mixed" and shape is not None and voxel is not None and
                    min(shape)>=8 and math.prod(shape)<=512**3 and min(a*b for a,b in zip(shape,voxel))>=90 and
                    contrast!="other" and reason in {"high_resolution","resolution_or_contrast","manual_review"})
            if rec=="native": require(max(*voxel,thickness or 0)<=1.2 and max(voxel)/min(voxel)<=1.3)
        else: require(rec is None and quality=="unknown")
        if synthetic: require(not selectable and quality=="unknown" and rec is None)
        details=row.get("header_details")
        if "header_details" in row:
            keys={"version","encoding","series_number","tr_ms","te_ms","ti_ms","declared_spacing_mm","frame_count","flair_hint"}
            require(isinstance(details,dict) and set(details)==keys and type(details["version"])==int and details["version"]==2)
            enum(details["encoding"],{"classic_mr","enhanced_mr","other_dicom"} if fmt=="dicom" else {"nifti"})
            enum(details["flair_hint"],{"none","named","dark_fluid_timing","tirm_long_ti","review_alias"})
            for k,limit in (("series_number",2147483647),("frame_count",1000000)):
                value=details[k]
                require(value is None or type(value)==int and (1 if k=="frame_count" else 0)<=value<=limit)
            for k in ("tr_ms","te_ms","ti_ms","declared_spacing_mm"):
                value=details[k]
                require(value is None or type(value) in (int,float) and math.isfinite(value) and 0<=value<=(10000 if k=="declared_spacing_mm" else 100000))
            if details["flair_hint"] in {"dark_fluid_timing","tirm_long_ti"}:
                require(all(details[k] is not None and details[k]>=minimum for k,minimum in (("tr_ms",4000),("te_ms",60),("ti_ms",1500))))
            if details["encoding"]=="enhanced_mr":require(not selectable)
        result.append(dict(series_id=sid,format=fmt,count=count,exam_date=exam,contrast=contrast,agent=agent,
                           acquisition=acquisition,shape=shape,voxel_mm=voxel,thickness_mm=thickness,
                           quality=quality,recommendation=rec,reason=reason,selectable=selectable,**({"synthetic":True} if synthetic else {}),
                           **({"size_bytes":size} if size is not None else {}),**({"header_details":details} if details is not None else {})))
    if study_code is not None: require(any(r["format"]=="dicom" for r in result))
    return dict(schema=1,study_id=study,catalog_id=revision,homogeneity=homogeneous,series=result,
                source="client_header_inventory_unverified",saved_utc=now(),**({"patient_code":patient_code} if patient_code else {}),**({"study_code":study_code} if study_code else {}))


class Store:
    def __init__(self,root,allow_legacy_fs82=True):
        self.allow_legacy_fs82=allow_legacy_fs82
        self.root=root
        self.jobs=root/"jobs";self.reports=root/"reports";self.shared=root/"shared";self.catalogs=root/"catalogs"
        for p in (self.jobs,self.reports,self.shared,self.catalogs):
            p.mkdir(exist_ok=True,mode=0o700)
            if p.is_symlink() or (os.name=="posix" and p.stat().st_mode & 0o077): raise ValueError("Unsafe storage")
        self.sources=Sources(root/"sources")
        self.lock=threading.RLock()
        self.active=None
        self.interrupted=False
        for p in self.jobs.iterdir():
            if not ID.fullmatch(p.name) or not p.is_dir() or p.is_symlink(): continue
            try:
                meta=read(p/"job.json")
                if meta["state"]=="running":
                    meta["state"]="interrupted";write(p/"job.json",meta)
                if meta["state"]=="interrupted": self.interrupted=True
                if meta["state"] in {"uploading","batch_staging"}:
                    meta["state"]="abandoned_upload";write(p/"job.json",meta)
            except (OSError,ValueError,KeyError): self.interrupted=True


    def save_catalog(self,req):
        clean=clean_catalog(req)
        with self.lock:
            path=self.catalogs/(clean["study_id"]+".json")
            if path.is_symlink(): raise ValueError("Unsafe catalog path")
            if path.exists():
                old=read(path)
                if old["catalog_id"]!=clean["catalog_id"] or old["study_id"]!=clean["study_id"]:
                    raise ValueError("Existing catalog cannot be replaced; reconnect and reindex it")
                if old["schema"]!=clean["schema"] or old["homogeneity"]!=clean["homogeneity"]:
                    raise ValueError("Catalog identity or homogeneity changed")
                if old.get("patient_code") and old.get("patient_code")!=clean.get("patient_code"):
                    raise ValueError("Catalog patient identity changed")
                if old.get("study_code") and clean.get("study_code",old["study_code"])!=old["study_code"]:
                    raise ValueError("Catalog study fingerprint changed")
                incoming={r["series_id"]:r for r in clean["series"]}
                merged=[]
                for row in old["series"]:
                    new=incoming.pop(row["series_id"],None)
                    if new is None or any(new.get(k)!=v for k,v in row.items() if k not in {"size_bytes","header_details"}):
                        raise ValueError("Reindex would remove or modify an existing series")
                    if "size_bytes" in row and new.get("size_bytes",row["size_bytes"])!=row["size_bytes"]:
                        raise ValueError("Previously registered series size changed")
                    if "header_details" in row and new.get("header_details",row["header_details"])!=row["header_details"]:
                        raise ValueError("Previously registered header details changed")
                    merged.append({**row,**new})
                clean={**old,**clean,"series":merged+list(incoming.values())}
            if clean.get("study_code"):
                existing=self.list_catalogs()
                if existing["skipped"]: raise ValueError("Cannot verify catalog uniqueness; unreadable registered catalogs")
                if any(r["study_id"]!=clean["study_id"] and r.get("study_code")==clean["study_code"] for r in existing["catalogs"]):
                    raise ValueError("Study fingerprint already registered; use existing catalog")
            write(path,clean)
        return {"catalog_id":clean["catalog_id"],"saved_utc":clean["saved_utc"]}

    def list_catalogs(self):
        # Schema-1 catalogs already on disk are listed without any migration.
        # Only structured summary fields are returned; invalid records are counted.
        with self.lock:
            rows=[];skipped=0
            for path in self.catalogs.glob("*.json"):
                if not ID.fullmatch(path.stem) or path.is_symlink() or not path.is_file():
                    skipped+=1;continue
                try:
                    if path.stat().st_size>256*1024: raise ValueError("Catalog too large")
                    raw=read(path)
                    req={k:raw[k] for k in ("schema","study_id","catalog_id","homogeneity","series")}
                    req["confirm"]=True
                    if "patient_code" in raw:req["patient_code"]=raw["patient_code"]
                    if "study_code" in raw:req["study_code"]=raw["study_code"]
                    clean=clean_catalog(req)
                    if clean["study_id"]!=path.stem: raise ValueError("Catalog ID mismatch")
                    dates=sorted({r["exam_date"] for r in clean["series"] if r["exam_date"]})
                    rows.append({"study_id":clean["study_id"],"catalog_id":clean["catalog_id"],
                                 "patient_code":clean.get("patient_code"),"study_code":clean.get("study_code"),"exam_dates":dates,
                                 "homogeneity":clean["homogeneity"],"series_count":len(clean["series"]),"flair_summary":followup.flair_summary(clean)})
                except (ValueError,OSError,KeyError,TypeError,OverflowError):
                    skipped+=1
            rows.sort(key=lambda r:(r["exam_dates"][-1] if r["exam_dates"] else "",r["study_id"]),reverse=True)
            return {"catalogs":rows,"skipped":skipped}

    def catalog(self,study):
        with self.lock:
            path=self.catalogs/(checked_id(study)+".json")
            if path.is_symlink() or not path.is_file(): raise ValueError("No saved catalog")
            return read(path)

    def delete_catalog(self,study,confirm):
        if confirm!="DELETE": raise ValueError("Explicit DELETE confirmation required")
        with self.lock:
            checked_id(study)
            if self.active:
                job=read(self.job(self.active)/"job.json")
                if job.get("study_id")==study and job.get("retain_source"):
                    raise ValueError("Cannot remove catalog during original retention")
            if any(p.name.startswith(study+"-") for p in self.sources.root.iterdir()):
                raise ValueError("Delete retained originals explicitly before removing catalog")
            (self.catalogs/(study+".json")).unlink(missing_ok=True)

    def job(self,id):
        path=self.jobs/checked_id(id)
        if path.is_symlink() or not (path/"job.json").is_file(): raise ValueError("Unknown job")
        return path

    def queued(self):
        rows=[]
        for p in self.jobs.iterdir():
            if ID.fullmatch(p.name) and not p.is_symlink() and (p/"job.json").is_file():
                meta=read(p/"job.json")
                if meta["state"]=="queued": rows.append(meta)
        return sorted(rows,key=lambda x:(x["created_utc"],x["batch_index"]))

    def require_available(self):
        if self.active or self.interrupted or self.queued():
            raise ValueError("Active/interrupted/queued jobs must be resolved first")

    def launch_next(self):
        # Caller holds the Store lock. No launch on startup or incomplete admission.
        if self.active or self.interrupted: return None
        queue=self.queued()
        if not queue:return None
        meta=queue[0];id=meta["id"]
        parent=read(self.job(meta["batch_id"])/"job.json")
        if parent.get("batch_ready") is not True or id not in parent.get("batch_children",[]):
            raise ValueError("Incomplete batch admission; delete queued copies")
        # A previous worker must have exited, including its Docker children.
        r=subprocess.run(["docker","ps","-q","--filter","label=pacni.cloud.job"],
                         capture_output=True,text=True,timeout=25)
        if r.returncode or r.stdout.strip():raise ValueError("Resolve active cloud containers before resuming")
        folder=self.job(id)
        if shutil.disk_usage(self.root).free < 15*1024**3+retained_limit(meta):
            raise ValueError("Insufficient disk to start queued experiment")
        expected=meta.get("batch_input_hashes")
        if not isinstance(expected,dict):raise ValueError("Missing queued input manifest")
        actual={}
        for relative,part in (("input",meta),("flair/input",meta.get("flair"))):
            if part is None:continue
            for i in range(1,part["count"]+1):
                name=relative+"/"+f"{i:06d}"+part["extension"]
                actual[name]=digest(folder/name)
        if actual!=expected:raise ValueError("Queued input digest mismatch; delete and replan")
        meta.update(state="running",started_utc=now());write(folder/"job.json",meta)
        self.active=id;self.launch(folder,meta)
        return meta

    def resume_queue(self,confirm):
        if confirm is not True:raise ValueError("Explicit queue resume required")
        with self.lock:
            if self.active or self.interrupted:raise ValueError("Resolve active/interrupted job first")
            return self.launch_next()

    def stage_batch(self,folder,meta):
        plan=meta.get("batch_methods")
        if not plan:return []
        size=meta["bytes"]+meta.get("flair",{}).get("bytes",0)
        if shutil.disk_usage(self.root).free < size*(len(plan)-1)+15*1024**3+max(MAX_RECONSTRUCTION*len(plan),sum(retained_limit(item) for item in plan))+(len(plan)*len(followup.STATS)*followup.MAX_STATS if meta.get("retain_morphometry_stats") else 0):
            raise ValueError("Insufficient disk for independent queued input copies")
        # All children are prepared before the parent's atomic ready marker.
        # An interrupted staging operation never automatically launches a child.
        children=[]
        try:
            for index,item in enumerate(plan[1:],2):
                id=secrets.token_hex(16);dest=self.jobs/id;dest.mkdir(mode=0o700);children.append(id)
                child=json.loads(json.dumps(meta))
                for key in ("batch_methods","retain_source","reuse_source","retain_clinical_work"):
                    child.pop(key,None)
                child.update(item,id=id,state="batch_staging",batch_id=meta["id"],batch_index=index,batch_total=len(plan))
                if meta.get("retain_clinical_work") and child["method"] in CLINICAL_METHODS:child["retain_clinical_work"]=True
                write(dest/"job.json",child)
                hashes={}
                for relative,part in (("input",meta),("flair/input",meta.get("flair"))):
                    if part is None:continue
                    target=dest/relative;target.mkdir(parents=True,mode=0o700)
                    for i in range(1,part["count"]+1):
                        name=f"{i:06d}"+part["extension"];src=folder/relative/name;dst=target/name
                        expected=digest(src);shutil.copyfile(src,dst);dst.chmod(0o600)
                        if digest(dst)!=expected:raise ValueError("Queued input copy failed verification")
                        hashes[relative+"/"+name]=expected
                child.update(state="queued",batch_input_hashes=hashes);write(dest/"job.json",child)
            return children
        except BaseException:
            for id in children:shutil.rmtree(self.jobs/id)
            raise

    def create(self,req):
        clean=clean_request(req)
        with self.lock:
            self.require_available()
            if not self.allow_legacy_fs82 and clean["method"] in {"supersynth","clinical"}:
                raise ValueError("FS8.2 controls are retired; select the independent replacement")
            if "catalog_id" in clean:
                inventory=self.catalog(clean["study_id"])
                if inventory["catalog_id"]!=clean["catalog_id"]:
                    raise ValueError("Catalog changed; rescan and save again")
                rows=[r for r in inventory["series"] if r["series_id"]==clean["series_id"]]
                if len(rows)!=1 or not rows[0]["selectable"] or rows[0]["format"]!=clean["format"] or rows[0]["count"]!=clean["count"]:
                    raise ValueError("Selected series does not match the saved catalog")
                clean["source_inventory"]={"catalog_id":inventory["catalog_id"],"series":rows[0],"source":inventory["source"]}
                if clean.get("batch_methods"):
                    row=rows[0]
                    if (inventory["homogeneity"]=="mixed" or row["contrast"]!=clean["contrast"] or row.get("synthetic") or
                        row["exam_date"]!=clean["exam_date"] or row.get("size_bytes",clean["bytes"])!=clean["bytes"]):
                        raise ValueError("Experiment batch requires the same measured contrast and examination")
                    if any(m["method"]=="native" for m in clean["batch_methods"]) and (
                        row["acquisition"]!="3D" or not row["voxel_mm"] or max(*row["voxel_mm"],row["thickness_mm"] or 0)>1.5):
                        raise ValueError("Recon-all requires measured high-resolution 3D T1; remove it from this batch")
                if clean["flair_refine"]:
                    flair=clean["flair"]; primary=rows[0]
                    candidates=[r for r in inventory["series"] if r["series_id"]==flair["series_id"]]
                    if len(candidates)!=1 or inventory["homogeneity"]=="mixed" or primary["contrast"]!="T1" or primary.get("synthetic") or primary["exam_date"]!=clean["exam_date"] or primary.get("size_bytes",clean["bytes"])!=clean["bytes"]:
                        raise ValueError("T1 and FLAIR must be from the same registered examination")
                    row=candidates[0]
                    if (not row["selectable"] or row.get("synthetic") or row["contrast"]!="FLAIR" or row["acquisition"]!="3D" or
                        row["exam_date"]!=clean["exam_date"] or row["format"]!=flair["format"] or row["count"]!=flair["count"] or
                        row.get("size_bytes",flair["bytes"])!=flair["bytes"] or not row["voxel_mm"] or max(*row["voxel_mm"],row["thickness_mm"] or 0)>1.5):
                        raise ValueError("Measured high-resolution 3D FLAIR required (max 1.5 mm)")
                    flair["inventory"]=row
            if clean.get("retain_source") or clean.get("reuse_source"):
                row=clean["source_inventory"]["series"]
                if row.get("size_bytes",clean["bytes"])!=clean["bytes"]:
                    raise ValueError("Source size does not match registered series")
            copies=len(clean.get("batch_methods",[None]))
            if shutil.disk_usage(self.root).free < clean["bytes"]*(copies+(1 if clean.get("retain_source") else 0))+clean.get("flair",{}).get("bytes",0)*copies+15*1024**3+max(MAX_RECONSTRUCTION*(copies-1)+(MAX_RECONSTRUCTION if clean["retain_reconstruction"] else 0),sum(retained_limit(item) for item in clean.get("batch_methods",[clean])))+(MAX_RECONSTRUCTION if clean.get("retain_source") or clean.get("reuse_source") else 0)+(copies*len(followup.STATS)*followup.MAX_STATS if clean.get("retain_morphometry_stats") else 0):
                raise ValueError("Insufficient free data disk space")
            id=secrets.token_hex(16);folder=self.jobs/id
            folder.mkdir(mode=0o700);(folder/"input").mkdir(mode=0o700)
            meta=dict(clean,id=id,state="uploading",received=0,files=0,created_utc=now())
            try:
                if clean.get("reuse_source"):
                    self.sources.reuse(folder,meta)
                    meta.update(received=meta["bytes"],files=meta["count"])
                if clean["flair_refine"]:
                    part=meta["flair"];part.update(received=0,files=0)
                    (folder/"flair"/"input").mkdir(parents=True,mode=0o700)
                    (folder/"flair").chmod(0o700)
                    if part["reuse_source"]:
                        self.sources.reuse(folder/"flair",part)
                        part.update(received=part["bytes"],files=part["count"])
                write(folder/"job.json",meta)
            except BaseException:
                shutil.rmtree(folder)
                raise
            self.active=id
            return meta

    def create_saved_refinement(self,parent_id,req):
        """Use a retained synthetic T1 exactly as saved; never invoke its network again."""
        with self.lock:
            self.require_available()
            parent_id=checked_id(parent_id)
            parent=read(self.reports/(parent_id+".json"))
            if parent.get("id")!=parent_id or parent.get("method") not in RETAINABLE_METHODS:
                raise ValueError("Not a saved synthetic reconstruction")
            inventory=self.catalog(parent["study_id"])
            origin=parent.get("source_inventory")
            candidates=followup.eligible_flairs(inventory,origin,parent["exam_date"])
            if not isinstance(req,dict) or req.get("confirm") is not True:
                raise ValueError("Explicit paired-source confirmation required")
            fid=checked_id(req.get("series_id"))
            matches=[r for r in candidates if r["series_id"]==fid]
            if len(matches)!=1:raise ValueError("No matching measured 3D FLAIR in registered examination")
            row=matches[0]
            handle,info=self.open_reconstruction(parent_id)
            with handle:
                part={k:req.get(k) for k in ("series_id","format","extension","count","bytes","reuse_source")}
                if "identity_binding" in req:part["identity_binding"]=req["identity_binding"]
                clean=clean_request({"study_id":parent["study_id"],"exam_date":parent["exam_date"],
                    "method":"synthsr","contrast":"T1","format":"nifti","extension":".nii.gz","count":1,
                    "bytes":info["bytes"],"confirm":True,"catalog_id":origin["catalog_id"],
                    "series_id":origin["series"]["series_id"],"flair_refine":True,"flair":part})
                flair=clean["flair"]
                if row["format"]!=flair["format"] or row["count"]!=flair["count"] or row.get("size_bytes",flair["bytes"])!=flair["bytes"]:
                    raise ValueError("FLAIR does not match registered metadata")
                flair["inventory"]=row
                if shutil.disk_usage(self.root).free < clean["bytes"]+flair["bytes"]+15*1024**3:
                    raise ValueError("Insufficient free data disk space")
                id=secrets.token_hex(16);folder=self.jobs/id;folder.mkdir(mode=0o700)
                try:
                    (folder/"input").mkdir(mode=0o700);(folder/"flair"/"input").mkdir(parents=True,mode=0o700)
                    dst=folder/"input"/"000001.nii.gz"
                    with dst.open("xb") as out:shutil.copyfileobj(handle,out,1024**2)
                    dst.chmod(0o600)
                    if digest(dst)!=info["sha256"]:raise ValueError("Saved reconstruction digest mismatch")
                    meta=dict(clean,id=id,method=parent["method"],state="uploading",received=clean["bytes"],files=1,created_utc=now(),
                              operation="flair_refine",defer_score=True,reconstruction_parent_id=parent_id,
                              reconstruction_sha256=info["sha256"],source_inventory=origin)
                    if parent.get("identity_binding")=="operator_confirmed_map":meta["identity_binding"]=parent["identity_binding"]
                    flair.update(received=0,files=0)
                    if flair["reuse_source"]:
                        self.sources.reuse(folder/"flair",flair);flair.update(received=flair["bytes"],files=flair["count"])
                    write(folder/"parent-report.json",parent);write(folder/"job.json",meta)
                except BaseException:
                    shutil.rmtree(folder);raise
            self.active=id;return meta

    def create_saved_score(self,parent_id,confirm):
        with self.lock:
            self.require_available()
            if confirm is not True:raise ValueError("Explicit PACNI confirmation required")
            parent_id=checked_id(parent_id);parent=read(self.reports/(parent_id+".json"))
            if parent.get("id")!=parent_id or parent.get("method") not in METHODS or parent.get("operation")!="flair_refine" or parent.get("structural_qc")!="pass" or parent.get("flair_refinement",{}).get("status")!="applied":
                raise ValueError("Verified FLAIR refinement required before PACNI")
            manifest=parent.get("score_stats")
            parent_folder=self.job(parent_id)
            if read(parent_folder/"job.json").get("state") not in {"pacni_blocked","complete"}:raise ValueError("Refinement job not finished")
            src=parent_folder/"score-stats"
            followup.verify_stats(src,manifest)
            id=secrets.token_hex(16);folder=self.jobs/id;folder.mkdir(mode=0o700)
            try:
                followup.copy_stats(src,folder/"score-input",manifest)
                write(folder/"parent-report.json",parent)
                meta={"id":id,"method":parent["method"],"study_id":parent["study_id"],"exam_date":parent["exam_date"],
                      "operation":"pacni_score","refinement_parent_id":parent_id,"state":"running","created_utc":now(),"started_utc":now(),"retain_reconstruction":False}
                write(folder/"job.json",meta)
            except BaseException:
                shutil.rmtree(folder);raise
            self.active=id;self.launch(folder,meta);return meta

    def upload(self,id,index,size,stream,role="primary"):
        with self.lock:
            folder=self.job(id);meta=read(folder/"job.json")
            if self.active!=id or meta["state"]!="uploading": raise ValueError("Job not accepting upload")
            if role=="primary": part=meta;input_dir=folder/"input"
            elif role=="flair" and meta.get("flair_refine") is True: part=meta["flair"];input_dir=folder/"flair"/"input"
            else: raise ValueError("Unexpected input role")
            if index!=part["files"]+1 or index>part["count"] or not 0<size<=part["bytes"]-part["received"]:
                raise ValueError("Unexpected upload index or length")
            target=input_dir/(f"{index:06d}"+part["extension"]);tmp=target.with_suffix(".part")
            if target.exists(): raise ValueError("File already uploaded")
            try:
                with tmp.open("xb") as out:
                    remaining=size
                    while remaining:
                        chunk=stream.read(min(1024**2,remaining))
                        if not chunk: raise ValueError("Incomplete upload")
                        out.write(chunk);remaining-=len(chunk)
                os.replace(tmp,target)
                part["files"]+=1;part["received"]+=size
                write(folder/"job.json",meta)
            finally: tmp.unlink(missing_ok=True)
            return meta

    def start(self,id):
        with self.lock:
            folder=self.job(id);meta=read(folder/"job.json")
            if self.active!=id or meta["state"]!="uploading" or meta["received"]!=meta["bytes"] or meta["files"]!=meta["count"]:
                raise ValueError("Upload is incomplete")
            if meta.get("flair_refine") is True:
                part=meta["flair"]
                if part["received"]!=part["bytes"] or part["files"]!=part["count"]: raise ValueError("FLAIR upload is incomplete")
            if meta.get("retain_source"): self.sources.retain(folder,meta)
            children=self.stage_batch(folder,meta)
            if children:
                meta.update(batch_id=id,batch_index=1,batch_total=len(children)+1,batch_children=children,batch_ready=True)
            meta.update(state="running",started_utc=now())
            try:write(folder/"job.json",meta)
            except BaseException:
                for child in children:shutil.rmtree(self.jobs/child)
                raise
            self.launch(folder,meta)
            return meta

    def model(self,req):
        action=req.get("action") if isinstance(req,dict) else None
        confirmed = req.get("confirm") if isinstance(req,dict) else None
        if action not in MODEL_ACTIONS or (action=="delete-fs82-image" and confirmed!="DELETE FS82") or (action=="restore-fs82-image" and confirmed!="RESTORE FS82") or (action not in {"status","delete-fs82-image","restore-fs82-image"} and confirmed is not True):
            raise ValueError("Unknown/unconfirmed model action")
        with self.lock:
            self.require_available()
            if action=="install-runtime" and not self.allow_legacy_fs82:
                raise ValueError("FS8.2 control installation is disabled")
            if action=="delete-fs82-image" and self.allow_legacy_fs82:
                raise ValueError("Disable legacy FS8.2 controls before decommissioning")
            id=secrets.token_hex(16);folder=self.jobs/id;folder.mkdir(mode=0o700)
            meta={"id":id,"kind":"model","action":action,"state":"running","started_utc":now(),"created_utc":now()}
            write(folder/"job.json",meta);self.active=id;self.launch(folder,meta)
            return meta

    def launch(self,folder,meta):
        try: threading.Thread(target=self.worker,args=(folder,meta),daemon=False).start()
        except BaseException:
            meta["state"]="interrupted";write(folder/"job.json",meta)
            self.active=None;self.interrupted=True;raise

    def worker(self,folder,meta):
        id=meta["id"]
        try:
            env=os.environ.copy();env.update(PYTHONUNBUFFERED="1",PACNI_VERBOSE="0")
            if meta.get("kind")=="model":
                if meta["action"]!="status": rootless_available()
                expr,stdin=MODEL_ACTIONS[meta["action"]]
                command=[sys.executable,"-c","import model_center as m; m."+expr+("; m.print_cloud_snapshot()" if meta["action"]!="status" else "")]
            else:
                command=[sys.executable,str(CODE/"scripts"/"cloud_server.py"),"--worker",str(folder),str(self.shared)]
                stdin=""
            with (folder/"console.log").open("xb") as log:
                result=subprocess.run(command,cwd=CODE/"scripts",env=env,input=stdin.encode(),
                                      stdout=log,stderr=subprocess.STDOUT,check=False)
            if meta.get("retain_source") or meta.get("reuse_source"):
                try:
                    no_active_job_container(id)
                    with self.lock: self.sources.publish_view(folder,meta)
                except (OSError,ValueError,KeyError,subprocess.SubprocessError) as e:
                    meta["source_view_error"]=type(e).__name__
            if result.returncode:
                meta.update(state="failed",exit_code=result.returncode)
            elif meta.get("kind")=="model":
                meta["state"]="command_exited"
            else:
                report=read(folder/"report.json")
                if report["id"]!=id or report["status"] not in {"complete","pacni_blocked"}:
                    raise ValueError("Invalid worker report")
                cloud_progress.mark(folder,meta["method"],"publish",meta.get("operation"))
                retain_failed=False
                if meta.get("retain_reconstruction"):
                    try:
                        report["reconstruction"]=self.retain_reconstruction(folder,meta)
                    except (OSError,ValueError,subprocess.SubprocessError) as e:
                        report["reconstruction_error"]=type(e).__name__
                        retain_failed=True
                if meta.get("retain_reconstruction") and meta["method"] in SUPER_RETAIN_METHODS:
                    extras={}
                    for contrast in EXTRA_CONTRASTS:
                        detail=report.get("additional_output_status",{}).get(contrast,{})
                        if detail.get("status")!="validated":continue
                        try:
                            info=self.retain_reconstruction(folder,meta,contrast)
                            extras[contrast]={**info,"geometry":detail["geometry"]}
                        except (OSError,ValueError,KeyError,subprocess.SubprocessError) as e:
                            report["additional_output_status"][contrast]={"status":"retention_failed","error":type(e).__name__}
                            retain_failed=True
                    if extras:report["additional_reconstructions"]=extras
                keep_work=meta.get("retain_clinical_work") is True and meta.get("method") in CLINICAL_METHODS and report["status"]=="pacni_blocked"
                if keep_work: report["clinical_work_retained"]=True
                if meta.get("batch_id"):
                    report.update({k:meta[k] for k in ("batch_id","batch_index","batch_total")})
                write(self.reports/(id+".json"),report)
                meta["state"]=report["status"]
                # Raw scans, reconstructed volumes, stats and logs are scratch;
                # retain only report and job metadata after successful processing.
                try:
                    if retain_failed: raise ValueError("Reconstruction retention failed; scratch preserved")
                    no_active_job_container(id)
                    for name in ("input","converted","flair","subjects","generated","scoring","logs","progress-history","report.json","console.log","source-view.nii.gz","parent-report.json","score-input"):
                        if keep_work and name in ("subjects","scoring","logs","console.log"): continue
                        path=folder/name
                        if path.is_dir() and not path.is_symlink(): shutil.rmtree(path)
                        elif path.exists() or path.is_symlink(): path.unlink()
                    meta["scratch_removed"]=not keep_work
                    if keep_work: meta["clinical_work_retained"]=True
                except (OSError,ValueError,subprocess.SubprocessError) as e:
                    # Report is already durably published. Retain scratch and
                    # surface the cleanup issue instead of hiding the score.
                    meta.update(scratch_removed=False,cleanup_error=type(e).__name__)
        except BaseException as e:
            meta.update(state="failed",error=type(e).__name__)
        finally:
            meta["finished_utc"]=now()
            with self.lock:
                try: write(folder/"job.json",meta)
                finally: self.active=None
                if meta.get("batch_id") and meta["state"] in {"complete","pacni_blocked"} and meta.get("scratch_removed") is True:
                    try:self.launch_next()
                    except (OSError,ValueError,RuntimeError,KeyError,subprocess.SubprocessError):
                        # Queue remains durable and paused; the operator can diagnose/resume.
                        pass

    def retain_reconstruction(self,folder,meta,contrast="T1"):
        # The worker validates the synthetic NIfTI geometry before publication.
        # Publish only a requested, completed reconstruction, never the input.
        if meta["method"] not in RETAINABLE_METHODS or contrast not in ("T1",*EXTRA_CONTRASTS) or (contrast!="T1" and meta["method"] not in SUPER_RETAIN_METHODS):
            raise ValueError("Not a supported synthetic reconstruction")
        no_active_job_container(meta["id"])
        generated=folder/"generated"
        src=generated/(contrast+".nii.gz")
        if generated.is_symlink() or src.is_symlink() or not src.is_file():
            raise ValueError("Missing synthetic output")
        size=src.stat().st_size
        if not 0<size<=MAX_RECONSTRUCTION: raise ValueError("Reconstruction exceeds export limit")
        with src.open("rb") as f:
            if f.read(2)!=b"\x1f\x8b": raise ValueError("Expected gzip NIfTI")
            f.seek(0)
            digest=hashlib.sha256()
            for chunk in iter(lambda:f.read(1024**2),b""): digest.update(chunk)
        target=folder/("reconstruction.nii.gz" if contrast=="T1" else "reconstruction-"+contrast+".nii.gz")
        if target.exists() or target.is_symlink(): raise ValueError("Reconstruction already retained")
        src.chmod(0o600)
        os.replace(src,target)
        return {"synthetic":True,"bytes":size,"sha256":digest.hexdigest(),
                "filename":meta["method"]+"-"+meta["id"]+("" if contrast=="T1" else "-"+contrast)+".nii.gz","available":True}

    def open_source_view(self,study,catalog,series):
        with self.lock: return self.sources.open_view(study,catalog,series)

    def delete_source(self,study,catalog,series,confirm):
        if confirm!="DELETE": raise ValueError("Explicit DELETE confirmation required")
        with self.lock:
            self.require_available()
            self.sources.delete(study,catalog,series)

    def open_reconstruction(self,id,contrast="T1"):
        if contrast not in ("T1",*EXTRA_CONTRASTS):raise ValueError("Invalid reconstruction contrast")
        with self.lock:
            folder=self.job(id);meta=read(folder/"job.json")
            if meta["state"] not in {"complete","pacni_blocked"} or self.active==id:
                raise ValueError("Reconstruction is not ready")
            report=read(self.reports/(id+".json"))
            if contrast!="T1" and meta["method"] not in SUPER_RETAIN_METHODS:raise ValueError("Unsupported contrast output")
            info=report.get("reconstruction") if contrast=="T1" else report.get("additional_reconstructions",{}).get(contrast)
            path=folder/("reconstruction.nii.gz" if contrast=="T1" else "reconstruction-"+contrast+".nii.gz")
            if not info or info.get("available") is not True or path.is_symlink() or not path.is_file():
                raise ValueError("No retained reconstruction")
            f=path.open("rb")
            size=os.fstat(f.fileno()).st_size
            if size!=info["bytes"] or not 0<size<=MAX_RECONSTRUCTION:
                f.close();raise ValueError("Invalid reconstruction size")
            return f,info

    def delete_reconstruction(self,id,confirm,contrast="T1"):
        if contrast not in ("T1",*EXTRA_CONTRASTS):raise ValueError("Invalid reconstruction contrast")
        if confirm!="DELETE": raise ValueError("Explicit DELETE confirmation required")
        with self.lock:
            folder=self.job(id);meta=read(folder/"job.json")
            if self.active==id or meta["state"] not in {"complete","pacni_blocked"}:
                raise ValueError("Reconstruction is not ready")
            report_path=self.reports/(id+".json");report=read(report_path)
            if contrast!="T1" and meta["method"] not in SUPER_RETAIN_METHODS:raise ValueError("Unsupported contrast output")
            info=report.get("reconstruction") if contrast=="T1" else report.get("additional_reconstructions",{}).get(contrast)
            if not info:raise ValueError("No retained reconstruction")
            # Preserve each digest and provenance independently.
            (folder/("reconstruction.nii.gz" if contrast=="T1" else "reconstruction-"+contrast+".nii.gz")).unlink(missing_ok=True)
            info["available"]=False
            write(report_path,report)

    def list(self):
        with self.lock:
            jobs=[];reports=[]
            # The worker publishes the format-only preview by atomic rename before
            # inference. It is safe to copy that immutable host file during a run.
            if self.active:
                try:
                    folder=self.job(self.active);meta=read(folder/"job.json")
                    if meta["state"]=="running" and (meta.get("retain_source") or meta.get("reuse_source")):
                        self.sources.publish_view(folder,meta)
                except (OSError,ValueError,KeyError,TypeError):
                    pass
            for p in self.jobs.iterdir():
                if ID.fullmatch(p.name) and not p.is_symlink():
                    try:
                        meta=read(p/"job.json")
                        phase=cloud_progress.snapshot(p,meta)
                        if phase is not None: meta["pipeline_progress"]=phase
                        jobs.append(meta)
                    except (OSError,ValueError): pass
            for p in self.reports.glob("*.json"):
                if not ID.fullmatch(p.stem) or p.is_symlink(): continue
                try:
                    r=read(p)
                    summary={k:r.get(k) for k in ("id","study_id","exam_date","started_utc","finished_utc","method","pacni","status","structural_qc")}
                    summary["report_type"]=report_type(r)
                    if "score_protocol" in r: summary["score_protocol"]=r["score_protocol"]
                    for key in ("operation","reconstruction_parent_id","refinement_parent_id"):
                        if key in r:summary[key]=r[key]
                    if r.get("operation")=="flair_refine" and r.get("structural_qc")=="pass" and r.get("flair_refinement",{}).get("status")=="applied":
                        try:
                            followup.verify_stats(self.job(p.stem)/"score-stats",r.get("score_stats"))
                            summary["score_ready"]=True
                        except (OSError,ValueError,TypeError,KeyError):pass
                    source=r.get("source_inventory")
                    series=source.get("series") if isinstance(source,dict) else None
                    if isinstance(series,dict):
                        try:summary["source_series"]={"catalog_id":checked_id(source.get("catalog_id")),"series_id":checked_id(series.get("series_id"))}
                        except ValueError:pass
                    for key in ("batch_id","batch_index","batch_total"):
                        if key in r:summary[key]=r[key]
                    if isinstance(r.get("flair_refinement"),dict):
                        summary["flair_status"]=r["flair_refinement"].get("status")
                        if r["flair_refinement"].get("series_id"):summary["flair_series_id"]=r["flair_refinement"]["series_id"]
                    info=r.get("reconstruction")
                    if isinstance(info,dict) and info.get("available") is True and r.get("method") in RETAINABLE_METHODS and r.get("id")==p.stem and self.active!=p.stem:
                        try:
                            f,descriptor=self.open_reconstruction(p.stem)
                            f.close()
                            summary["reconstruction"]=descriptor
                            summary["reconstruction_geometry"]=r.get("reconstruction_geometry")
                            # Expose only opaque provenance IDs, not DICOM headers or paths.
                            source=r.get("source_inventory")
                            series=source.get("series") if isinstance(source,dict) else None
                            if isinstance(series,dict):
                                try:
                                    summary["source_series"]={"catalog_id":checked_id(source.get("catalog_id")),
                                                              "series_id":checked_id(series.get("series_id"))}
                                except ValueError:
                                    pass
                        except (OSError,ValueError,KeyError,TypeError):
                            pass
                    if r.get("method") in SUPER_RETAIN_METHODS and r.get("id")==p.stem and self.active!=p.stem:
                        extras={}
                        for contrast in EXTRA_CONTRASTS:
                            try:
                                f,descriptor=self.open_reconstruction(p.stem,contrast);f.close();extras[contrast]=descriptor
                            except (OSError,ValueError,KeyError,TypeError):pass
                        if extras:summary["additional_reconstructions"]=extras
                    if "additional_output_status" in r:summary["additional_output_status"]=r["additional_output_status"]
                    reports.append(summary)
                except (OSError,ValueError): pass
            return {"active":self.active,"interrupted":self.interrupted,"legacy_fs82_enabled":self.allow_legacy_fs82,"sources":self.sources.list(),
                    "jobs":sorted(jobs,key=lambda r:r.get("created_utc",""),reverse=True),
                    "reports":sorted(reports,key=lambda r:r.get("finished_utc") or "",reverse=True)}

    def report(self,id):
        from cloud_worker import compare
        with self.lock:
            r=read(self.reports/(checked_id(id)+".json"))
            r["report_type"]=report_type(r)
            # Recompute comparisons on retrieval; no copied reference report is persisted.
            if r["report_type"]=="brain_age" and r.get("method")!="native":
                refs=[]
                for p in self.reports.glob("*.json"):
                    if not ID.fullmatch(p.stem) or p.is_symlink(): continue
                    a=read(p)
                    if report_type(a)=="brain_age" and a.get("method")=="native" and a.get("status")=="complete" and a.get("study_id")==r["study_id"] and a.get("exam_date")==r["exam_date"]:
                        refs.append(a)
                if refs:
                    reference=max(refs,key=lambda a:a["finished_utc"])
                    r["comparison"]=compare(reference,r)
            return r

    def output(self,id):
        path=self.job(id)/"console.log"
        if not path.is_file(): return ""
        try:
            with path.open("rb") as f:
                f.seek(0,os.SEEK_END);f.seek(max(0,f.tell()-65536));return f.read().decode("utf-8","replace")
        except FileNotFoundError: return ""

    def delete(self,id,confirm):
        if confirm!="DELETE": raise ValueError("Explicit DELETE confirmation required")
        with self.lock:
            folder=self.job(id)
            meta=read(folder/"job.json")
            if self.active==id and meta["state"]!="uploading": raise ValueError("Cannot delete active computation")
            if meta["state"]=="interrupted":
                # Never remove scratch under an orphaned Docker container.
                r=subprocess.run(["docker","ps","-q"],capture_output=True,text=True,timeout=25)
                if r.returncode or r.stdout.strip(): raise ValueError("Resolve active containers before deleting interrupted job")
            if meta["state"]=="running": raise ValueError("Cannot delete active computation")
            if any(j.get("batch_id")==id for j in self.queued()):raise ValueError("Delete queued children before deleting their batch parent")
            if (folder/"subjects").exists(): no_active_job_container(id)
            (self.reports/(id+".json")).unlink(missing_ok=True)
            shutil.rmtree(folder)
            if self.active==id: self.active=None
            self.interrupted=any(read(p/"job.json").get("state")=="interrupted" for p in self.jobs.iterdir() if ID.fullmatch(p.name))


def proxy_origin(bind, port, cert, key, origin, peer):
    """Validate a fixed HTTPS origin and one private reverse proxy TCP peer."""
    import ipaddress
    if not origin and not peer:
        return ("https" if cert else "http")+"://"+bind+":"+str(port)
    if not (origin and peer and cert and key):
        raise ValueError("Proxy mode requires origin, peer, and backend TLS")
    peer_ip=ipaddress.ip_address(peer)
    bind_ip=ipaddress.ip_address(bind)
    if (peer_ip.version!=4 or not peer_ip.is_private or peer_ip.is_loopback or
        peer_ip.is_unspecified or peer_ip==bind_ip or bind_ip.is_loopback):
        raise ValueError("Proxy peer must be a distinct private IPv4 address")
    u=urlsplit(origin)
    if (u.scheme!="https" or not u.hostname or u.username or u.password or
        u.path or u.query or u.fragment or u.port is not None or
        not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?",u.netloc) or
        ".." in u.netloc or "." not in u.netloc or origin!="https://"+u.netloc):
        raise ValueError("Proxy origin must be an exact HTTPS hostname without port/path")
    return origin


def handler_factory(store,auth,origin,csrf,proxy_peer=None):
    host=urlsplit(origin).netloc
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def response_headers(self,status,size,content_type,extra=None):
            self.send_response(status);self.send_header("Content-Type",content_type)
            self.send_header("Content-Length",str(size));self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff");self.send_header("X-Frame-Options","DENY")
            self.send_header("Referrer-Policy","no-referrer")
            self.send_header("Content-Security-Policy","default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
            for k,v in (extra or {}).items(): self.send_header(k,v)
            self.end_headers()
        def respond(self,status,payload,content_type="application/json; charset=utf-8",extra=None):
            data=payload if isinstance(payload,bytes) else json.dumps(payload,ensure_ascii=False,allow_nan=False).encode()
            self.response_headers(status,len(data),content_type,extra);self.wfile.write(data)
        def allowed(self,write_request=False):
            # Trust the socket peer, never client-supplied forwarding headers.
            if proxy_peer and self.client_address[0]!=proxy_peer:
                self.respond(403,{"error":"Untrusted proxy peer"});return False
            if self.headers.get("Host")!=host:
                self.respond(403,{"error":"Invalid Host"});return False
            if not authenticated(self.headers.get("Authorization"),auth):
                self.respond(401,{"error":"Authentication required"},extra={"WWW-Authenticate":'Basic realm="DunedinPACNI"'});return False
            if write_request and (self.headers.get("Origin")!=origin or not hmac.compare_digest(self.headers.get("X-CSRF-Token",""),csrf)):
                self.respond(403,{"error":"Invalid request origin/token"});return False
            return True
        def json_body(self,max_size=8192):
            if self.headers.get("Transfer-Encoding") or self.headers.get("Content-Type")!="application/json": raise ValueError("Invalid content type")
            size=int(self.headers.get("Content-Length","0"))
            if not 0<size<=max_size: raise ValueError("Invalid request length")
            return json.loads(self.rfile.read(size))
        def error(self,e):
            self.respond(400,{"error":str(e) if isinstance(e,ValueError) else type(e).__name__})
        def do_GET(self):
            self.connection.settimeout(30)
            if not self.allowed(): return
            path=urlsplit(self.path).path
            try:
                assets={"/":("index.html","text/html"),"/app.js":("app.js","text/javascript"),"/mri_inventory.js":("mri_inventory.js","text/javascript"),"/brain_viewer.js":("brain_viewer.js","text/javascript"),"/style.css":("style.css","text/css")}
                if path in assets:
                    name,mime=assets[path];self.respond(200,(CODE/"web"/name).read_bytes(),mime+"; charset=utf-8")
                elif path=="/api/state": self.respond(200,dict(store.list(),csrf=csrf))
                elif path=="/api/catalogs": self.respond(200,store.list_catalogs())
                elif path.startswith("/api/catalog/"): self.respond(200,store.catalog(path.rsplit("/",1)[1]))
                elif path.startswith("/api/source-view/"):
                    ids=path.split("/")[3:]
                    if len(ids)!=3: raise ValueError("Invalid source identity")
                    f,info=store.open_source_view(*ids)
                    with f:
                        try:
                            self.response_headers(200,info["bytes"],"application/octet-stream",{})
                            shutil.copyfileobj(f,self.wfile,1024**2)
                        except OSError: pass
                elif path.startswith("/api/reconstruction/"):
                    parts=path.split("/")[3:]
                    if len(parts) not in (1,2):raise ValueError("Invalid reconstruction identity")
                    f,info=store.open_reconstruction(*parts)
                    with f:
                        try:
                            self.response_headers(200,info["bytes"],"application/octet-stream",{"Content-Disposition":'attachment; filename="'+info["filename"]+'"'})
                            shutil.copyfileobj(f,self.wfile,1024**2)
                        except OSError: pass  # interrupted client download; retain file
                elif path.startswith("/api/report/"): self.respond(200,store.report(path.rsplit("/",1)[1]))
                elif path.startswith("/api/output/"): self.respond(200,{"output":store.output(path.rsplit("/",1)[1])})
                else: self.respond(404,{"error":"Not found"})
            except (ValueError,OSError,RuntimeError,KeyError,TypeError,subprocess.SubprocessError) as e: self.error(e)
        def do_POST(self):
            self.connection.settimeout(30)
            if not self.allowed(True): return
            try:
                path=urlsplit(self.path).path;body=self.json_body(256*1024 if path=="/api/catalog" else 8192)
                if path=="/api/job": self.respond(201,store.create(body))
                elif path.startswith("/api/refine/"): self.respond(201,store.create_saved_refinement(path.rsplit("/",1)[1],body))
                elif path.startswith("/api/score/"): self.respond(202,store.create_saved_score(path.rsplit("/",1)[1],body.get("confirm") if isinstance(body,dict) else None))
                elif path=="/api/catalog": self.respond(201,store.save_catalog(body))
                elif path.startswith("/api/catalog-delete/"):
                    store.delete_catalog(path.rsplit("/",1)[1],body.get("confirm") if isinstance(body,dict) else None);self.respond(200,{"deleted":True})
                elif path=="/api/model": self.respond(202,store.model(body))
                elif path=="/api/queue-resume": self.respond(202,{"job":store.resume_queue(body.get("confirm") if isinstance(body,dict) else None)})
                elif path.startswith("/api/start/"): self.respond(202,store.start(path.rsplit("/",1)[1]))
                elif path.startswith("/api/source-delete/"):
                    ids=path.split("/")[3:]
                    if len(ids)!=3: raise ValueError("Invalid source identity")
                    store.delete_source(*ids,body.get("confirm") if isinstance(body,dict) else None)
                    self.respond(200,{"deleted":True})
                elif path.startswith("/api/reconstruction-delete/"):
                    parts=path.split("/")[3:]
                    if len(parts) not in (1,2):raise ValueError("Invalid reconstruction identity")
                    store.delete_reconstruction(parts[0],body.get("confirm") if isinstance(body,dict) else None,*(parts[1:]));self.respond(200,{"deleted":True})
                elif path.startswith("/api/delete/"):
                    store.delete(path.rsplit("/",1)[1],body.get("confirm"));self.respond(200,{"deleted":True})
                else: self.respond(404,{"error":"Not found"})
            except (ValueError,OSError,RuntimeError,KeyError,TypeError,subprocess.SubprocessError) as e: self.error(e)
        def do_PUT(self):
            self.connection.settimeout(120)
            if not self.allowed(True): return
            try:
                match=re.fullmatch(r"/api/(upload|upload-flair)/([0-9a-f]{32})/(\d{1,4})",urlsplit(self.path).path)
                if not match or self.headers.get("Transfer-Encoding") or self.headers.get("Content-Type")!="application/octet-stream": raise ValueError("Invalid upload request")
                self.respond(200,store.upload(match[2],int(match[3]),int(self.headers.get("Content-Length","0")),self.rfile,role="flair" if match[1]=="upload-flair" else "primary"))
            except (ValueError,OSError,RuntimeError,KeyError,TypeError,subprocess.SubprocessError) as e: self.error(e)
    return Handler


class CloudHTTPServer(ThreadingHTTPServer):
    """Bound connection workers; TLS negotiation must not block the accept loop."""
    request_queue_size = 64
    max_connections = 32
    handshake_timeout = 5
    header_timeout = 30

    def __init__(self, address, handler, tls_context=None):
        self.tls_context = tls_context
        self.connection_slots = threading.BoundedSemaphore(self.max_connections)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self.connection_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.connection_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        # The listener is a plain socket. Only the worker negotiates TLS.
        try:
            try:
                request.settimeout(self.handshake_timeout)
                if self.tls_context is not None:
                    request = self.tls_context.wrap_socket(
                        request, server_side=True, do_handshake_on_connect=False)
                    request.do_handshake()
                request.settimeout(self.header_timeout)
            except OSError:
                self.shutdown_request(request)
                return
            except Exception:
                try:
                    self.handle_error(request, client_address)
                finally:
                    self.shutdown_request(request)
                return
            super().process_request_thread(request, client_address)
        finally:
            self.connection_slots.release()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data",type=Path);parser.add_argument("--init-password",action="store_true")
    parser.add_argument("--bind",default="127.0.0.1");parser.add_argument("--port",type=int,default=18766)
    parser.add_argument("--cert",type=Path);parser.add_argument("--key",type=Path)
    parser.add_argument("--proxy-origin",help="Exact browser HTTPS origin behind a trusted reverse proxy")
    parser.add_argument("--proxy-peer",help="Only this private IPv4 TCP peer is allowed in proxy mode")
    parser.add_argument("--worker",nargs=2,type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    if os.name!="posix" or os.geteuid()==0: parser.error("Use dedicated non-root Linux user")
    os.umask(0o077)
    if args.worker:
        from cloud_worker import run
        job,shared=args.worker
        write(job/"report.json",run(job,read(job/"job.json"),shared))
        return
    if not args.data: parser.error("--data required")
    root=private_root(args.data)
    if args.init_password: initialize(root);return
    if args.bind!="127.0.0.1" and not(args.cert and args.key): parser.error("Non-loopback requires trusted TLS certificate and key")
    if bool(args.cert)!=bool(args.key) or args.bind in ("0.0.0.0","::") or not 1024<=args.port<=65535:
        parser.error("Use one explicit local/VPN address, valid port and certificate pair")
    import ipaddress
    ip=ipaddress.ip_address(args.bind)
    if ip.version!=4 or not(ip.is_private or ip.is_loopback): parser.error("Private IPv4 address only")
    auth_path=root/"auth.json"
    if auth_path.is_symlink() or not auth_path.is_file() or auth_path.stat().st_mode & 0o077: parser.error("Initialize private auth first")
    from synthsr_runtime import download_lock
    try:
        origin=proxy_origin(args.bind,args.port,args.cert,args.key,args.proxy_origin,args.proxy_peer)
    except ValueError as exc:
        parser.error(str(exc))
    with download_lock(root/".server.lock"):
        store=Store(root,allow_legacy_fs82=os.environ.get("PACNI_ENABLE_FS82_CONTROL")=="1")
        ctx=None
        if args.cert:
            ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ctx.minimum_version=ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(args.cert,args.key)
        server=CloudHTTPServer((args.bind,args.port),handler_factory(store,read(auth_path),origin,secrets.token_hex(32),args.proxy_peer),ctx)
        print("Private console:",origin,flush=True)
        try: server.serve_forever()
        except KeyboardInterrupt: pass
        finally: server.server_close()


if __name__=="__main__": main()
