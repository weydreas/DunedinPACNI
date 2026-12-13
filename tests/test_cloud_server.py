import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import cloud_server as server
import cloud_worker as worker


class CloudTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.store=server.Store(self.root)
        self.request={"study_id":"a"*32,"exam_date":"2020-01-01","method":"native","contrast":"T1",
                      "format":"nifti","extension":".nii.gz","count":1,"bytes":4,"confirm":True}

    def create(self):
        with mock.patch.object(server.shutil,"disk_usage",return_value=mock.Mock(free=100*1024**3)):
            return self.store.create(self.request)

    def test_decommissioned_cloud_blocks_old_controls_not_reports(self):
        store=server.Store(self.root,allow_legacy_fs82=False)
        for method in ("clinical","supersynth"):
            with self.assertRaisesRegex(ValueError,"retired"):
                store.create(dict(self.request,method=method))
        with self.assertRaisesRegex(ValueError,"disabled"):
            store.model({"action":"install-runtime","confirm":True})
        with self.assertRaisesRegex(ValueError,"Disable legacy"):
            self.store.model({"action":"delete-fs82-image","confirm":"DELETE FS82"})
        legacy={"id":"b"*32,"method":"clinical","status":"complete"}
        server.write(store.reports/(legacy["id"]+".json"),legacy)
        self.assertFalse(store.list()["legacy_fs82_enabled"])
        self.assertEqual(store.report(legacy["id"])["method"],"clinical")
        with self.assertRaisesRegex(ValueError,"unconfirmed"):
            store.model({"action":"delete-fs82-image","confirm":True})
        with mock.patch.object(store,"launch"):
            job=store.model({"action":"delete-fs82-image","confirm":"DELETE FS82"})
        self.assertEqual(job["action"],"delete-fs82-image")

    def test_split_model_actions_and_explicit_restore(self):
        store=server.Store(self.root,allow_legacy_fs82=False)
        with self.assertRaisesRegex(ValueError,"unconfirmed"):
            store.model({"action":"restore-fs82-image","confirm":True})
        for action,confirm in (("install-synthsr-image",True),("download-synthsr-weights",True),("restore-fs82-image","RESTORE FS82")):
            with mock.patch.object(store,"launch"):
                job=store.model({"action":action,"confirm":confirm})
            self.assertEqual(job["action"],action)
            store.active=None
        self.assertFalse(store.allow_legacy_fs82)
        self.assertEqual(server.MODEL_ACTIONS["install-synthsr-image"][0],"sr.prepare_image()")
        self.assertEqual(server.MODEL_ACTIONS["download-synthsr-weights"][0],"sr.download_model()")

    def test_isolated_super_dispatch_never_uses_fs82(self):
        image=worker.models.ISOLATED_SUPER_ID
        with mock.patch.object(worker.models.sr,"local_image",return_value=image), \
             mock.patch.object(worker.models,"runtime_id",side_effect=AssertionError("FS82 forbidden")), \
             mock.patch.object(worker.models,"probe_runtime",side_effect=AssertionError("FS82 forbidden")):
            selected,args,entry=worker.super_invocation("supersynth_isolated","/source.nii.gz","8")
            self.assertEqual(selected,image)
            self.assertIsNone(entry)
            self.assertEqual(args,["--i","/source.nii.gz","--o","/output","--mode","invivo","--threads","8","--device","cpu","--model_file","/pacni-model.pth","--test_time_flipping"])
        for bad in (None,"sha256:"+"a"*64):
            with mock.patch.object(worker.models.sr,"local_image",return_value=bad), \
                 mock.patch.object(worker.models,"runtime_id",side_effect=AssertionError("fallback forbidden")):
                with self.assertRaises(RuntimeError):
                    worker.super_invocation("supersynth_isolated","/source.nii.gz","8")
        with mock.patch.object(worker.models,"runtime_id",return_value="control"), \
             mock.patch.object(worker.models,"probe_runtime",return_value=(True,True)):
            selected,args,entry=worker.super_invocation("supersynth","/source.nii.gz","8")
            self.assertEqual((selected,entry),("control","bash"))
            self.assertIn("--test_time_flipping",args[1])

    def test_isolated_synthetic_retention_and_progress(self):
        import gzip
        import cloud_progress
        self.request.update(method="supersynth_isolated",retain_reconstruction=True)
        j=self.create();id=j["id"];folder=self.store.job(id)
        self.store.upload(id,1,4,io.BytesIO(b"data"))
        with mock.patch.object(self.store,"launch"): meta=self.store.start(id)
        cloud_progress.mark(folder,j["method"],"synthesis")
        self.assertEqual(cloud_progress.snapshot(folder,meta)["stage"],"synthesis")
        data=gzip.compress(b"synthetic fixture")
        def complete(*args,**kwargs):
            (folder/"generated").mkdir()
            (folder/"generated"/"T1.nii.gz").write_bytes(data)
            server.write(folder/"report.json",{"id":id,"status":"complete","method":j["method"],
                "study_id":j["study_id"],"exam_date":j["exam_date"],"finished_utc":server.now()})
            return mock.Mock(returncode=0)
        with mock.patch.object(server.subprocess,"run",side_effect=complete),mock.patch.object(server,"no_active_job_container"):
            self.store.worker(folder,meta)
        summary=next(r for r in self.store.list()["reports"] if r["id"]==id)
        self.assertEqual(summary["reconstruction"]["filename"],"supersynth_isolated-"+id+".nii.gz")
        f,descriptor=self.store.open_reconstruction(id)
        with f:self.assertEqual(f.read(),data)
        self.assertEqual(descriptor,summary["reconstruction"])

    def test_typed_report_summary_and_legacy_read_without_rewrite(self):
        legacy={"id":"b"*32,"method":"supersynth","status":"complete"}
        new=dict(legacy,id="c"*32,method="supersynth_isolated",report_type="brain_age")
        other={"id":"d"*32,"report_type":"eeg","status":"complete"}
        unknown={"id":"e"*32,"method":"future","status":"complete"}
        for r in (legacy,new,other,unknown):
            server.write(self.store.reports/(r["id"]+".json"),r)
        original=(self.store.reports/(legacy["id"]+".json")).read_bytes()
        summaries={r["id"]:r["report_type"] for r in self.store.list()["reports"]}
        self.assertEqual(summaries,{legacy["id"]:"brain_age",new["id"]:"brain_age",other["id"]:"eeg",unknown["id"]:"unknown"})
        for id,kind in summaries.items():
            self.assertEqual(self.store.report(id)["report_type"],kind)
        self.assertEqual((self.store.reports/(legacy["id"]+".json")).read_bytes(),original)

    def test_validate_reject_path_and_oversize(self):
        for changes in ({"study_id":"../"},{"method":"shell"},{"bytes":server.MAX_UPLOAD+1},
                        {"confirm":False},{"exam_date":"2020-02-31"},{"contrast":"T2"}):
            with self.assertRaises(ValueError):server.clean_request(dict(self.request,**changes))

    def test_upload_and_single_job(self):
        j=self.create();id=j["id"]
        with self.assertRaises(ValueError):self.create()
        with self.assertRaises(ValueError):self.store.start(id)
        with self.assertRaises(ValueError):self.store.upload(id,2,4,io.BytesIO(b"data"))
        with self.assertRaises(ValueError):self.store.upload(id,1,4,io.BytesIO(b"da"))
        self.store.upload(id,1,4,io.BytesIO(b"data"))
        self.assertEqual((self.store.job(id)/"input"/"000001.nii.gz").read_bytes(),b"data")
        with mock.patch.object(self.store,"launch") as launch:
            self.store.start(id);launch.assert_called_once()
        with self.assertRaises(ValueError):self.store.delete(id,"DELETE")


    def test_original_retention_reuse_and_independent_deletion(self):
        study="a"*32;catalog="b"*32;series="c"*32
        row={"series_id":series,"format":"nifti","count":1,"exam_date":"2020-01-01",
             "contrast":"T1","agent":"unknown","acquisition":"3D","shape":[160,160,160],
             "voxel_mm":[1,1,1],"thickness_mm":1,"quality":"native_candidate",
             "recommendation":"native","reason":"high_resolution","selectable":True,"size_bytes":4}
        self.store.save_catalog({"schema":1,"study_id":study,"catalog_id":catalog,
            "homogeneity":"single_study","series":[row],"confirm":True})
        req=dict(self.request,catalog_id=catalog,series_id=series,retain_source=True)
        with mock.patch.object(server.shutil,"disk_usage",return_value=mock.Mock(free=100*1024**3)):
            j=self.store.create(req)
            with self.assertRaises(ValueError):self.store.delete_catalog(study,"DELETE")
            self.store.upload(j["id"],1,4,io.BytesIO(b"data"))
            with mock.patch.object(self.store,"launch"):
                self.store.start(j["id"])
            p=self.store.job(j["id"])
            (p/"source-view.nii.gz").write_bytes(b"test preview")
            source=self.store.list()["sources"][0]
            self.assertEqual(source["bytes"],4)
            self.assertEqual(source["view"]["bytes"],12)
            handle,info=self.store.open_source_view(study,catalog,series)
            with handle:self.assertEqual(handle.read(),b"test preview")
            with self.assertRaises(ValueError):self.store.delete_source(study,catalog,series,"DELETE")
            self.store.active=None
            with self.assertRaises(ValueError):self.store.delete_catalog(study,"DELETE")
            # Model jobs receive independent scratch copies, not aliases.
            reuse=dict(self.request,catalog_id=catalog,series_id=series,reuse_source=True,method="supersynth")
            j2=self.store.create(reuse)
            p2=self.store.job(j2["id"])
            self.assertEqual(j2["received"],4)
            self.assertEqual(j2["files"],1)
            self.assertEqual((p2/"input"/"000001.nii.gz").read_bytes(),b"data")
            (p2/"input"/"000001.nii.gz").write_bytes(b"edit")
            source_path=self.store.sources.path(study,catalog,series)
            self.assertEqual((source_path/"000001.nii.gz").read_bytes(),b"data")
            self.store.delete(j2["id"],"DELETE")
            (source_path/"000001.nii.gz").write_bytes(b"bad!")
            with self.assertRaises(ValueError):self.store.create(reuse)
            (source_path/"000001.nii.gz").write_bytes(b"data")
            self.assertIsNone(self.store.active)
            j3=self.store.create(req)
            self.store.upload(j3["id"],1,4,io.BytesIO(b"diff"))
            with self.assertRaises(ValueError):self.store.start(j3["id"])
            self.store.delete(j3["id"],"DELETE")
            report=self.store.reports/("d"*32+".json");report.write_bytes(b"keep report")
            derivative=p/"reconstruction.nii.gz";derivative.write_bytes(b"keep derived")
            with self.assertRaises(ValueError):self.store.delete_source(study,catalog,series,"no")
            self.store.delete_source(study,catalog,series,"DELETE")
            self.assertEqual(self.store.sources.list(),[])
            self.assertEqual(report.read_bytes(),b"keep report")
            self.assertEqual(derivative.read_bytes(),b"keep derived")
            with self.assertRaises(ValueError):self.store.create(reuse)

    def test_original_retention_requires_registered_identity_and_explicit_flags(self):
        for changes in ({"retain_source":True},{"reuse_source":True},{"retain_source":"yes"},
                        {"catalog_id":"b"*32,"series_id":"c"*32,"retain_source":True,"reuse_source":True}):
            with self.assertRaises(ValueError):server.clean_request(dict(self.request,**changes))

    def test_processing_stage_is_independent_of_console_and_terminal_state(self):
        import cloud_progress
        self.request.update(method="supersynth")
        job=self.create();id=job["id"];folder=self.store.job(id)
        phase=lambda: next(j for j in self.store.list()["jobs"] if j["id"]==id)["pipeline_progress"]
        self.assertIsNone(phase()["stage"])
        self.assertEqual(len(phase()["stages"]),7)
        cloud_progress.mark(folder,"supersynth","synthesis")
        self.assertEqual(phase()["stage"],"synthesis")
        (folder/"console.log").write_text("x"*70000)
        self.assertEqual(phase()["stage"],"synthesis")
        cloud_progress.mark(folder,"supersynth","invalid")
        self.assertEqual(phase()["stage"],"synthesis")
        (folder/"pipeline-progress.json").write_text("broken")
        self.assertIsNone(phase()["stage"])
        with mock.patch.object(cloud_progress.os,"replace",side_effect=OSError("test")):
            cloud_progress.mark(folder,"supersynth","qc")
        self.assertIsNone(phase()["stage"])
        self.assertNotIn("synthesis",cloud_progress.stages("native"))

    def test_delete_is_scoped_and_explicit(self):
        j=self.create();id=j["id"];keep=self.root/"keep";keep.write_text("unchanged")
        with self.assertRaises(ValueError):self.store.delete(id,"no")
        with self.assertRaises(ValueError):self.store.delete("../","DELETE")
        self.store.delete(id,"DELETE")
        self.assertFalse((self.store.jobs/id).exists());self.assertEqual(keep.read_text(),"unchanged")

    def test_restart_blocks_orphaned_job(self):
        j=self.create();id=j["id"];self.store.upload(id,1,4,io.BytesIO(b"data"))
        with mock.patch.object(self.store,"launch"):self.store.start(id)
        other=server.Store(self.root)
        self.assertTrue(other.interrupted)
        with self.assertRaises(ValueError):other.create(self.request)

    def test_morphometry_and_weighted_delta(self):
        stats=self.root/"stats";stats.mkdir()
        (stats/"aseg.stats").write_text("# Measure Cortex, CortexVol, Cortical gray, 500000, mm^3\n# Measure EstimatedTotalIntraCranialVol, eTIV, ICV, 1500000, mm^3\n# ColHeaders Index SegId NVoxels Volume_mm3 StructName\n1 17 20 4000 Left-Hippocampus\n2 53 20 4500 Right-Hippocampus\n")
        for hemi,t in (("lh",2.5),("rh",2.7)):
            (stats/(hemi+".aparc.stats")).write_text("# Measure Cortex, MeanThickness, Mean thickness, "+str(t)+", mm\n# Measure Cortex, WhiteSurfArea, Area, 1000, mm^2\n# ColHeaders StructName NumVert SurfArea GrayVol ThickAvg\ninsula 100 200 500 2.5\n")
        m=worker.metrics(stats)
        self.assertAlmostEqual(m["global"]["mean_cortical_thickness_mm"],2.6)
        self.assertEqual(m["global"]["hippocampi_mm3"],8500)
        self.assertEqual(m["global"]["cortical_area_mm2"],2000)
        self.assertEqual(len(m["cortex"]),2)
        ref={"id":"b"*32,"method":"native","study_id":"a"*32,"exam_date":"2020-01-01",
             "r_image_id":"same","pacni":.5,"morphometry":m,
             "features":[{"feature":"CT_insula_left","group":"CT","unit":"mm","value":2.5,"weight":.2}]}
        var=dict(ref,id="c"*32,method="supersynth",pacni=.4,
                 features=[dict(ref["features"][0],value=2)])
        cmp=worker.compare(ref,var)
        self.assertAlmostEqual(cmp["delta_pacni"],-.1)
        self.assertAlmostEqual(cmp["contributions"][0]["pacni_delta"],-.1)
        self.assertIsNone(worker.compare(ref,dict(var,pacni=.1))["contributions"])
        with self.assertRaises(ValueError):worker.compare(ref,dict(var,study_id="d"*32))

    def test_tls_stalled_handshake_does_not_block_https(self):
        import socket
        import ssl
        import shutil
        import subprocess
        import threading
        import time
        from http.client import HTTPSConnection
        openssl=shutil.which("openssl")
        if not openssl and sys.platform=="win32":
            candidate=Path("C:/Program Files/Git/usr/bin/openssl.exe")
            if candidate.is_file(): openssl=str(candidate)
        self.assertIsNotNone(openssl,"OpenSSL required for generated TLS regression certificate")
        cert,key,config=(self.root/name for name in ("test-cert.pem","test-key.pem","openssl.cnf"))
        config.write_text("[req]\n distinguished_name = dn\n [dn]\n CN = localhost\n",encoding="ascii")
        subprocess.run([openssl,"req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                        "-subj","/CN=localhost","-config",str(config),"-keyout",str(key),"-out",str(cert)],
                       check=True,capture_output=True,timeout=30)
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert,key)
        auth={"salt":"ab"*32,"hash":server.password_hash("good",bytes.fromhex("ab"*32))}
        entered=threading.Event()
        class TestServer(server.CloudHTTPServer):
            handshake_timeout=4
            max_connections=2
            def process_request_thread(self,request,address):
                entered.set()
                super().process_request_thread(request,address)
        http=TestServer(("127.0.0.1",0),server.BaseHTTPRequestHandler,ctx)
        http.RequestHandlerClass=server.handler_factory(self.store,auth,"https://127.0.0.1:"+str(http.server_port),"token")
        thread=threading.Thread(target=http.serve_forever,daemon=True);thread.start()
        raw=socket.create_connection(http.server_address,timeout=5)
        try:
            self.assertTrue(entered.wait(2))
            # The first client sends no TLS bytes. A second must still receive HTTP.
            conn=HTTPSConnection("127.0.0.1",http.server_port,context=ssl._create_unverified_context(),timeout=2)
            try:
                conn.request("GET","/api/state")
                response=conn.getresponse();self.assertEqual(response.status,401);response.read()
            finally:conn.close()
            # The stalled socket is actively closed after the bounded handshake.
            self.assertEqual(raw.recv(1),b"")
            deadline=time.monotonic()+3
            while time.monotonic()<deadline:
                if http.connection_slots.acquire(blocking=False):
                    if http.connection_slots.acquire(blocking=False):
                        http.connection_slots.release();http.connection_slots.release();break
                    http.connection_slots.release()
                time.sleep(.02)
            else:self.fail("Connection slots were not returned")
        finally:
            raw.close();http.shutdown();http.server_close();thread.join(timeout=3)

    def test_http_auth_csrf_and_upload(self):
        import base64
        import threading
        from http.client import HTTPConnection
        from http.server import ThreadingHTTPServer
        with mock.patch.object(server,"ITERATIONS",1), \
             mock.patch.object(server.shutil,"disk_usage",return_value=mock.Mock(free=100*1024**3)):
            auth={"salt":"ab"*32,"hash":server.password_hash("good",bytes.fromhex("ab"*32))}
            http=ThreadingHTTPServer(("127.0.0.1",0),server.BaseHTTPRequestHandler)
            port=http.server_port;origin="http://127.0.0.1:"+str(port)
            http.RequestHandlerClass=server.handler_factory(self.store,auth,origin,"token")
            thread=threading.Thread(target=http.serve_forever,daemon=True);thread.start()
            def request(method,path,body=None,headers=None):
                connection=HTTPConnection("127.0.0.1",port,timeout=10)
                try:
                    connection.request(method,path,body=body,headers=headers or {})
                    response=connection.getresponse()
                    return response.status,json.loads(response.read())
                finally:connection.close()
            try:
                self.assertEqual(request("GET","/api/state")[0],401)
                header={"Authorization":"Basic "+base64.b64encode(b"pacni:good").decode()}
                self.assertEqual(request("GET","/api/state",headers=header)[0],200)
                hdr=dict(header,**{"Content-Type":"application/json"})
                self.assertEqual(request("POST","/api/job",json.dumps(self.request),hdr)[0],403)
                hdr.update({"Origin":origin,"X-CSRF-Token":"token"})
                status,job=request("POST","/api/job",json.dumps(self.request),hdr)
                self.assertEqual(status,201)
                hdr["Content-Type"]="application/octet-stream"
                status,_=request("PUT","/api/upload/"+job["id"]+"/1",b"data",hdr)
                self.assertEqual(status,200)
                self.assertEqual(request("GET","/api/report/../../auth.json",headers=header)[0],400)
            finally:
                http.shutdown();http.server_close();thread.join(timeout=3)

    def test_initialize_twelve_character_password(self):
        import base64
        password = "DemoOnly123!"
        self.assertEqual(len(password), 12)
        with mock.patch.object(server.getpass, "getpass", side_effect=[password, password]), \
             mock.patch.object(server, "ITERATIONS", 1):
            server.initialize(self.root)
            auth = server.read(self.root / "auth.json")
            header = "Basic " + base64.b64encode(("pacni:" + password).encode()).decode()
            self.assertTrue(server.authenticated(header, auth))
            self.assertEqual(set(auth), {"salt", "hash"})
            self.assertNotIn(password, (self.root / "auth.json").read_text())
            with self.assertRaises(ValueError):
                server.initialize(self.root)

    def test_initialize_rejects_short_or_mismatched_password(self):
        for inputs in (["x" * 11], ["x" * 12, "y" * 12]):
            with mock.patch.object(server.getpass, "getpass", side_effect=inputs):
                with self.assertRaises(ValueError):
                    server.initialize(self.root)
            self.assertFalse((self.root / "auth.json").exists())

    def test_proxy_origin(self):
        origin="https://pacni.example.test"
        self.assertEqual(server.proxy_origin("192.168.10.20",18766,Path("cert"),Path("key"),origin,"192.168.10.11"),origin)
        self.assertEqual(server.proxy_origin("127.0.0.1",18766,None,None,None,None),"http://127.0.0.1:18766")
        for bad in ("http://pacni.example.test","https://pacni.example.test/","https://pacni.example.test:8443","https://a@pacni.example.test","https://pacni.example.test?x=1"):
            with self.assertRaises(ValueError):
                server.proxy_origin("192.168.10.20",18766,Path("cert"),Path("key"),bad,"192.168.10.11")
        for peer in ("127.0.0.1","0.0.0.0","8.8.8.8","192.168.10.20"):
            with self.assertRaises(ValueError):
                server.proxy_origin("192.168.10.20",18766,Path("cert"),Path("key"),origin,peer)
        with self.assertRaises(ValueError):
            server.proxy_origin("192.168.10.20",18766,None,None,origin,"192.168.10.11")

    def test_proxy_http_peer_and_origin(self):
        import base64
        import threading
        from http.client import HTTPConnection
        from http.server import ThreadingHTTPServer
        with mock.patch.object(server,"ITERATIONS",1), \
             mock.patch.object(server.shutil,"disk_usage",return_value=mock.Mock(free=100*1024**3)):
            auth={"salt":"ab"*32,"hash":server.password_hash("good",bytes.fromhex("ab"*32))}
            origin="https://pacni.example.test"
            http=ThreadingHTTPServer(("127.0.0.1",0),server.BaseHTTPRequestHandler)
            port=http.server_port
            http.RequestHandlerClass=server.handler_factory(self.store,auth,origin,"token","127.0.0.1")
            thread=threading.Thread(target=http.serve_forever,daemon=True);thread.start()
            header={"Host":"pacni.example.test","Authorization":"Basic "+base64.b64encode(b"pacni:good").decode(),
                    "Content-Type":"application/json","X-CSRF-Token":"token"}
            def request(method,path,headers,body=None):
                connection=HTTPConnection("127.0.0.1",port,timeout=10)
                try:
                    connection.request(method,path,body=body,headers=headers)
                    response=connection.getresponse()
                    return response.status,json.loads(response.read())
                finally:connection.close()
            try:
                self.assertEqual(request("GET","/api/state",header)[0],200)
                self.assertEqual(request("GET","/api/state",dict(header,Host="wrong.example.test"))[0],403)
                self.assertEqual(request("POST","/api/job",dict(header,Origin="https://wrong.example.test"),json.dumps(self.request))[0],403)
                status,job=request("POST","/api/job",dict(header,Origin=origin),json.dumps(self.request))
                self.assertEqual(status,201)
                http.RequestHandlerClass=server.handler_factory(self.store,auth,origin,"token","192.168.10.11")
                self.assertEqual(request("GET","/api/state",dict(header,**{"X-Forwarded-For":"192.168.10.11","X-Real-IP":"192.168.10.11"}))[0],403)
            finally:
                http.shutdown();http.server_close();thread.join(timeout=3)


    def test_synthetic_retention_and_independent_delete(self):
        import gzip
        import hashlib
        data=gzip.compress(b"synthetic test fixture")
        for retain in (False,True):
            self.request.update(method="supersynth",retain_reconstruction=retain)
            j=self.create();id=j["id"];folder=self.store.job(id)
            self.store.upload(id,1,4,io.BytesIO(b"data"))
            with mock.patch.object(self.store,"launch"): meta=self.store.start(id)
            def complete(*args,**kwargs):
                (folder/"generated").mkdir()
                (folder/"generated"/"T1.nii.gz").write_bytes(data)
                server.write(folder/"report.json",{"id":id,"status":"complete","method":"supersynth",
                    "study_id":j["study_id"],"exam_date":j["exam_date"],"finished_utc":server.now()})
                return mock.Mock(returncode=0)
            with mock.patch.object(server.subprocess,"run",side_effect=complete),mock.patch.object(server,"no_active_job_container"):
                self.store.worker(folder,meta)
            report=server.read(self.store.reports/(id+".json"))
            self.assertEqual(self.store.list()["active"],None)
            self.assertTrue(server.read(folder/"job.json")["scratch_removed"])
            self.assertFalse((folder/"generated").exists())
            self.assertFalse((folder/"input").exists())
            if not retain:
                self.assertNotIn("reconstruction",report)
                with self.assertRaises(ValueError):self.store.open_reconstruction(id)
                continue
            info=report["reconstruction"]
            summary=next(r for r in self.store.list()["reports"] if r["id"]==id)
            self.assertEqual(summary["reconstruction"],info)
            self.assertNotIn("source_series",summary)
            report["source_inventory"]={"catalog_id":"1"*32,"series":{"series_id":"2"*32,"private":"not a summary field"}}
            server.write(self.store.reports/(id+".json"),report)
            summary=next(r for r in self.store.list()["reports"] if r["id"]==id)
            self.assertEqual(summary["source_series"],{"catalog_id":"1"*32,"series_id":"2"*32})
            report["source_inventory"]["series"]["series_id"]="invalid"
            server.write(self.store.reports/(id+".json"),report)
            summary=next(r for r in self.store.list()["reports"] if r["id"]==id)
            self.assertNotIn("source_series",summary)
            self.assertEqual(info["sha256"],hashlib.sha256(data).hexdigest())
            self.assertEqual(info["filename"],"supersynth-"+id+".nii.gz")
            f,descriptor=self.store.open_reconstruction(id)
            with f:self.assertEqual(f.read(),data)
            self.assertEqual(descriptor,info)
            with self.assertRaises(ValueError):self.store.delete_reconstruction(id,"no")
            self.store.delete_reconstruction(id,"DELETE")
            self.assertFalse((folder/"reconstruction.nii.gz").exists())
            self.assertFalse(server.read(self.store.reports/(id+".json"))["reconstruction"]["available"])
            self.assertNotIn("reconstruction",next(r for r in self.store.list()["reports"] if r["id"]==id))
            self.assertEqual(server.read(self.store.reports/(id+".json"))["reconstruction"]["sha256"],info["sha256"])
            with self.assertRaises(ValueError):self.store.open_reconstruction(id)

    def test_clinical_blocked_retains_derivative_and_optional_workspace(self):
        import gzip
        data=gzip.compress(b"synthetic clinical fixture")
        for method in ("clinical","clinical_fs74"):
            for keep in (False,True):
                self.request.update(method=method,retain_reconstruction=True,retain_clinical_work=keep)
                j=self.create();id=j["id"];folder=self.store.job(id)
                self.store.upload(id,1,4,io.BytesIO(b"data"))
                with mock.patch.object(self.store,"launch"): meta=self.store.start(id)
                def complete(*args,**kwargs):
                    for name in ("generated","subjects","scoring","logs","converted"):
                        (folder/name).mkdir()
                    (folder/"generated"/"T1.nii.gz").write_bytes(data)
                    (folder/"subjects"/"reconstruction.fixture").write_bytes(b"working data")
                    server.write(folder/"report.json",{"id":id,"status":"pacni_blocked","method":method,
                        "study_id":j["study_id"],"exam_date":j["exam_date"],"finished_utc":server.now(),
                        "reconstruction_geometry":{"shape":[16,16,16],"voxel_mm":[1,1,1]}})
                    return mock.Mock(returncode=0)
                with mock.patch.object(server.subprocess,"run",side_effect=complete),mock.patch.object(server,"no_active_job_container"):
                    self.store.worker(folder,meta)
                report=server.read(self.store.reports/(id+".json"))
                self.assertEqual(report["status"],"pacni_blocked")
                self.assertEqual(report.get("clinical_work_retained",False),keep)
                self.assertEqual(server.read(folder/"job.json")["scratch_removed"],not keep)
                self.assertEqual((folder/"subjects").exists(),keep)
                self.assertFalse((folder/"input").exists());self.assertFalse((folder/"converted").exists())
                summary=next(r for r in self.store.list()["reports"] if r["id"]==id)
                self.assertEqual(summary["reconstruction"]["filename"],method+"-"+id+".nii.gz")
                f,info=self.store.open_reconstruction(id)
                with f:self.assertEqual(f.read(),data)
                self.store.delete_reconstruction(id,"DELETE")
                self.assertEqual((folder/"subjects").exists(),keep)
                self.assertFalse((folder/"reconstruction.nii.gz").exists())

    def test_retention_failure_preserves_scratch(self):
        self.request.update(method="supersynth",retain_reconstruction=True)
        j=self.create();id=j["id"];folder=self.store.job(id)
        self.store.upload(id,1,4,io.BytesIO(b"data"))
        with mock.patch.object(self.store,"launch"):meta=self.store.start(id)
        def complete(*args,**kwargs):
            (folder/"generated").mkdir()
            (folder/"generated"/"T1.nii.gz").write_bytes(b"not gzip")
            server.write(folder/"report.json",{"id":id,"status":"pacni_blocked"})
            return mock.Mock(returncode=0)
        with mock.patch.object(server.subprocess,"run",side_effect=complete),mock.patch.object(server,"no_active_job_container"):
            self.store.worker(folder,meta)
        report=server.read(self.store.reports/(id+".json"))
        self.assertIn("reconstruction_error",report)
        self.assertFalse(server.read(folder/"job.json")["scratch_removed"])
        self.assertTrue((folder/"generated"/"T1.nii.gz").exists())

    def test_reconstruction_request_validation(self):
        for req in (dict(self.request,retain_reconstruction=True),
                    dict(self.request,method="supersynth",retain_reconstruction="true")):
            with self.assertRaises(ValueError):server.clean_request(req)
        self.assertTrue(server.clean_request(dict(self.request,method="supersynth",retain_reconstruction=True))["retain_reconstruction"])
        self.assertFalse(server.clean_request(self.request)["retain_reconstruction"])

    def test_reconstruction_http_is_private_and_scoped(self):
        import base64
        import gzip
        import hashlib
        import threading
        from http.client import HTTPConnection
        from http.server import ThreadingHTTPServer
        self.request.update(method="supersynth",retain_reconstruction=True)
        j=self.create();id=j["id"];folder=self.store.job(id)
        data=gzip.compress(b"synthetic")
        (folder/"reconstruction.nii.gz").write_bytes(data)
        server.write(folder/"job.json",dict(j,state="complete"))
        self.store.active=None
        server.write(self.store.reports/(id+".json"),{"id":id,"reconstruction":{
            "synthetic":True,"bytes":len(data),"sha256":hashlib.sha256(data).hexdigest(),
            "filename":"supersynth-"+id+".nii.gz","available":True}})
        with mock.patch.object(server,"ITERATIONS",1):
            auth={"salt":"ab"*32,"hash":server.password_hash("good",bytes.fromhex("ab"*32))}
            http=ThreadingHTTPServer(("127.0.0.1",0),server.BaseHTTPRequestHandler)
            port=http.server_port;origin="http://127.0.0.1:"+str(port)
            http.RequestHandlerClass=server.handler_factory(self.store,auth,origin,"token")
            thread=threading.Thread(target=http.serve_forever,daemon=True);thread.start()
            def request(method,path,headers=None,body=None):
                connection=HTTPConnection("127.0.0.1",port,timeout=10)
                try:
                    connection.request(method,path,body=body,headers=headers or {})
                    r=connection.getresponse();return r.status,r.read(),r.getheader("Cache-Control")
                finally:connection.close()
            try:
                path="/api/reconstruction/"+id
                hdr={"Authorization":"Basic "+base64.b64encode(b"pacni:good").decode()}
                self.assertEqual(request("GET",path)[0],401)
                self.assertEqual(request("GET","/brain_viewer.js")[0],401)
                self.assertEqual(request("GET","/brain_viewer.js",hdr)[0],200)
                self.assertEqual(request("GET",path,hdr),(200,data,"no-store"))
                self.assertEqual(request("GET","/api/reconstruction/../auth.json",hdr)[0],400)
                delete="/api/reconstruction-delete/"+id
                payload=json.dumps({"confirm":"DELETE"})
                hdr["Content-Type"]="application/json"
                self.assertEqual(request("POST",delete,hdr,payload)[0],403)
                hdr.update({"Origin":origin,"X-CSRF-Token":"token"})
                self.assertEqual(request("POST",delete,hdr,payload)[0],200)
                self.assertEqual(request("GET",path,hdr)[0],400)
            finally:
                http.shutdown();http.server_close();thread.join(timeout=3)

    def test_auth(self):
        import base64
        with mock.patch.object(server,"ITERATIONS",1):
            auth={"salt":"ab"*32,"hash":server.password_hash("good",bytes.fromhex("ab"*32))}
            def header(s):return "Basic "+base64.b64encode(s.encode()).decode()
            self.assertTrue(server.authenticated(header("pacni:good"),auth))
            self.assertFalse(server.authenticated(header("pacni:bad"),auth))
            self.assertFalse(server.authenticated(header("other:good"),auth))


if __name__=="__main__":unittest.main()
