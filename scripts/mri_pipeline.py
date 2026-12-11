"""Windows-first local MRI -> FreeSurfer -> DunedinPACNI pipeline.

All images and reconstructed outputs stay on local disk. Docker Desktop
(Linux containers), Python 3.9+, and a private FreeSurfer license are required.
"""
import argparse
import csv
import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from contextlib import nullcontext

ROOT = Path(__file__).resolve().parents[1]
MRI = Path(os.environ.get("PACNI_MRI_ROOT", str(ROOT / "MRI"))).resolve()
SUBJECTS = ROOT / "work" / "freesurfer"
PROVENANCE = ROOT / "work" / "provenance"
RESULTS = ROOT / "results"
LICENSE = ROOT / "config" / "license.txt"
FS_IMAGE = os.environ.get("PACNI_FS_IMAGE", "freesurfer/freesurfer:7.4.1")
R_IMAGE = os.environ.get("PACNI_R_IMAGE", "dunedinpacni-r:local")
STATS = ("aseg.stats", "lh.aparc.stats", "rh.aparc.stats")


def upscaler():
    """Load optional SynthSR module without changing existing CLI imports."""
    path = ROOT / "scripts" / "synthsr_upscale.py"
    spec = importlib.util.spec_from_file_location("synthsr_upscale", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def recon_resumer():
    """Import cross-platform FreeSurfer lock handling independently of data ROOT."""
    path = Path(__file__).resolve().with_name("freesurfer_resume.py")
    spec = importlib.util.spec_from_file_location("freesurfer_resume", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def reconstruction_progress(folder):
    """Optional observer: never block processing if monitor cannot be imported."""
    try:
        path = Path(__file__).resolve().with_name("freesurfer_progress.py")
        spec = importlib.util.spec_from_file_location("freesurfer_progress", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.track(folder, SUBJECTS)
    except Exception as error:
        print("Progress monitor unavailable (" + type(error).__name__ + "); processing continues.")
        return nullcontext()


def synth_index(study):
    return upscaler().read_index(study)


def active_input(study, variant="original"):
    if variant == "original":
        return select_input(study)
    if variant != "synthsr":
        raise PipelineError("Unknown source variant: " + variant)
    item = synth_index(study)
    if not item:
        raise PipelineError("No verified SynthSR derivative. Run Upscale your MRI first.")
    return item["output_path"]



class PipelineError(Exception):
    pass


def studies():
    if not MRI.exists():
        return []
    visible = os.environ.get("PACNI_VISIBLE_STUDIES")
    if visible is not None:
        try:
            names = json.loads(visible)
            if not isinstance(names, list) or any(not isinstance(n, str) for n in names):
                raise ValueError("Malformed patient study allowlist")
            allowed = set(names)
        except (ValueError, TypeError):
            raise PipelineError("Malformed PACNI_VISIBLE_STUDIES; refusing to expose MRI directory")
    else:
        allowed = None
    return sorted((p for p in MRI.iterdir() if p.is_dir() and not p.is_symlink()
                   and (allowed is None or p.name in allowed)),
                  key=lambda p: p.name.casefold())


def get_study(name):
    for p in studies():
        if p.name == name:
            return p
    raise PipelineError("Study not found under MRI/: " + name)


def subject_id(study, variant="original"):
    if variant == "synthsr":
        item = synth_index(study)
        if not item:
            raise PipelineError("SynthSR derivative missing or stale; rerun upscaling")
        return subject_id(study) + "_synthsr_" + item["source_sha256"][:8]
    if variant != "original":
        raise PipelineError("Unknown input variant")
    slug = re.sub(r"[^A-Za-z0-9_]", "_", study.name)[:30] or "scan"
    namespace = os.environ.get("PACNI_PATIENT_ID", "")
    if namespace and not re.fullmatch(r"p_[0-9a-f]{32}", namespace):
        raise PipelineError("Invalid PACNI_PATIENT_ID namespace")
    identity = (namespace + ":" if namespace else "") + study.name
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:10]
    return "pacni_" + slug + "_" + digest


def select_input(study):
    """Explicit T1 names, one unambiguous NIfTI, or T1/ DICOM-only series."""
    images = sorted((p for p in study.iterdir()
                     if p.is_file() and not p.is_symlink()
                     and p.name.lower().endswith((".nii", ".nii.gz", ".mgz"))),
                    key=lambda p: p.name.lower())
    explicit = [p for p in images if p.name.lower() in
                ("t1.nii.gz", "t1.nii", "t1.mgz")]
    if len(explicit) > 1:
        raise PipelineError("Multiple T1 volumes found; keep exactly one")
    if len(explicit) == 1:
        return explicit[0]
    if len(images) == 1:
        return images[0]
    if len(images) > 1:
        raise PipelineError("Ambiguous MRI volumes; name selected 3D T1 T1.nii.gz")
    d = study / "T1"
    if not d.is_dir() or d.is_symlink():
        raise PipelineError("No 3D T1: add T1.nii.gz or a dedicated T1/ DICOM series")
    dicoms = sorted(p for p in d.iterdir() if p.is_file() and not p.is_symlink()
                    and (p.suffix.lower() in (".dcm", ".ima", "") or
                         p.name.upper().startswith("IM")))
    if not dicoms:
        raise PipelineError("No DICOM files in T1/")
    # Caller guarantees T1/ contains only one SeriesInstanceUID.
    return dicoms[0]


def signature(study, image):
    if image.parent == study / "T1":
        paths = sorted(p for p in image.parent.iterdir()
                       if p.is_file() and not p.is_symlink())
    else:
        paths = [image]
    entries = []
    for p in paths:
        if study.resolve() not in p.resolve().parents:
            raise PipelineError("MRI input path escapes selected study")
        stat = p.stat()
        entries.append((p.relative_to(study).as_posix(), stat.st_size,
                        stat.st_mtime_ns))
    return hashlib.sha256(json.dumps(entries).encode("utf-8")).hexdigest()


def console_output():
    path = Path(__file__).resolve().with_name("console_output.py")
    spec = importlib.util.spec_from_file_location("console_output", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sh(args):
    console = console_output()
    label = ("FreeSurfer" if "recon-all" in args else
             "DunedinPACNI" if "Rscript" in args else
             "Docker-build")
    try:
        console.run_logged(args, SUBJECTS.parent / "command-logs", label)
    except console.LoggedCommandError as error:
        raise PipelineError(str(error)) from error


def check_docker():
    """Check that a usable Linux engine is running, not just docker.exe.

    Shared by native FreeSurfer, synthetic FreeSurfer and R processing.
    Never mutate Docker contexts, start services or touch patient images.
    """
    if not shutil.which("docker"):
        raise PipelineError(
            "Docker CLI was not found. Install/start Docker Desktop and "
            "ensure docker.exe is available in PATH."
        )
    command = ["docker", "info", "--format", "{{.OSType}}|{{.ServerVersion}}"]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, errors="replace",
            check=False, timeout=25,
        )
    except subprocess.TimeoutExpired:
        raise PipelineError(
            "Docker Engine did not respond within 25 seconds. Check that "
            "Docker Desktop has finished starting; then retry 'docker info'."
        ) from None
    except OSError:
        raise PipelineError(
            "Unable to run docker.exe. Check the Docker Desktop installation."
        ) from None
    if result.returncode != 0:
        raise PipelineError(
            "Docker CLI is installed, but Docker Engine is unreachable. "
            "On Windows, open Docker Desktop and wait until it reports "
            "Engine running. Select Linux containers (WSL 2 or Hyper-V). "
            "Then check: docker info --format '{{.OSType}}|{{.ServerVersion}}'. "
            "If still failing, inspect 'docker context ls' and 'wsl -l -v'. "
            "Original MRI and SynthSR outputs have NOT been modified."
        )
    lines = result.stdout.strip().splitlines()
    info = lines[-1].split("|", 1) if lines else []
    if len(info) != 2 or not all(info):
        raise PipelineError(
            "Docker Engine responded without a valid OS/version. "
            "Check 'docker info' and Docker Desktop."
        )
    os_type, version = (x.strip().lower() for x in info)
    if os_type != "linux":
        raise PipelineError(
            "Docker Engine is running Windows containers, but this pipeline "
            "requires Linux containers. In Docker Desktop choose "
            "'Switch to Linux containers', then retry."
        )
    print("Docker Linux Engine ready:", version)


def check_license():
    if not LICENSE.is_file() or not LICENSE.stat().st_size:
        raise PipelineError("FreeSurfer license missing: config/license.txt")


def subject_dir(study, variant="original"):
    return SUBJECTS / subject_id(study, variant)


def provenance_path(study, variant="original"):
    """Store pipeline input provenance OUTSIDE FreeSurfer-managed subject dirs."""
    return PROVENANCE / (subject_id(study, variant) + ".json")


def provenance(study, image, variant="original"):
    folder = subject_dir(study, variant)
    if folder.is_symlink():
        raise PipelineError("Refusing to reuse a symlinked FreeSurfer subject directory")
    if variant == "synthsr":
        index = synth_index(study)
        if not index or image.resolve() != index["output_path"].resolve():
            raise PipelineError("SynthSR output or source link changed")
        digest = hashlib.sha256(json.dumps({
            "source_sha256": index["source_sha256"],
            "output_sha256": index["output_sha256"],
            "model_ref": index["model_ref"],
        }, sort_keys=True).encode("utf-8")).hexdigest()
    else:
        digest = signature(study, image)
    wanted = {"signature": digest, "fs_image": FS_IMAGE, "variant": variant}
    # Old launcher wrote provenance inside the subject before calling -i,
    # which made FreeSurfer reject every initial import. Still read legacy
    # records to allow safe and backwards-compatible recovery.
    external = provenance_path(study, variant)
    legacy = folder / "pacni-input.json"
    found_any = False
    for record in (external, legacy):
        if record.is_symlink():
            raise PipelineError("Refusing to use symlinked provenance file")
        if record.exists():
            found_any = True
            found = json.loads(record.read_text(encoding="utf-8"))
            if "variant" not in found and variant == "original":
                # Old provenance records predate source variants.
                found["variant"] = "original"
            if any(found.get(k) != v for k, v in wanted.items()):
                raise PipelineError(
                    "MRI input or FreeSurfer version changed: use a fresh scan folder")
    if folder.exists() and not found_any:
        raise PipelineError(
            "FreeSurfer subject exists without input provenance; "
            "inspect before reusing or resetting it")
    return wanted


def record_provenance(study, image, wanted, variant="original"):
    """Persist provenance before processing, without creating subject dir."""
    path = provenance_path(study, variant)
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    relative = (image.relative_to(study) if variant == "original"
                else image.resolve().relative_to(ROOT.resolve()))
    payload = dict(wanted, study=study.name, source=relative.as_posix())
    # Atomic replace prevents a partial JSON record after interruption.
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def recover_launcher_stub(study, variant="original"):
    """Clean ONLY the exact one-file stub created by the old broken launcher.

    Do not delete any actual FreeSurfer output, including partial processing,
    and never delete an entire uninspected subject directory.
    """
    folder = subject_dir(study, variant)
    if not folder.exists():
        return
    if folder.is_symlink() or not folder.is_dir():
        raise PipelineError("Unexpected FreeSurfer subject path; refusing cleanup")
    contents = list(folder.iterdir())
    if len(contents) == 1 and contents[0].name == "pacni-input.json" \
            and contents[0].is_file() and not contents[0].is_symlink():
        # By this point provenance() has validated the legacy record and
        # record_provenance() has copied it to a safe external location.
        contents[0].unlink()
        folder.rmdir()
        print("Recovered the metadata-only stub from the prior launcher.")
        return
    if not contents:
        # An empty directory has no reconstruction; FreeSurfer needs to own
        # the directory creation during the initial -i import.
        folder.rmdir()
        print("Removed empty FreeSurfer subject directory before initial import.")


def completed(study, variant="original"):
    return (subject_dir(study, variant) / "scripts" / "recon-all.done").is_file()


def reconstruct(study, variant="original"):
    image = active_input(study, variant)
    check_license()
    check_docker()
    subject = subject_id(study, variant)
    resume = recon_resumer()
    SUBJECTS.mkdir(parents=True, exist_ok=True)
    try:
        # An OS-managed lock is released even if the PowerShell window closes
        # or Python crashes. FreeSurfer's own stale marker is treated separately.
        with resume.subject_launch_guard(SUBJECTS, subject):
            meta = provenance(study, image, variant)
            if completed(study, variant):
                print("FreeSurfer already completed; reusing verified output.")
                return

            # -i is valid ONLY for the initial import. Existing mri/orig/001.mgz
            # and provenance allow us to reuse the incomplete reconstruction.
            record_provenance(study, image, meta, variant)
            recover_launcher_stub(study, variant)
            folder = subject_dir(study, variant)
            if folder.exists() and folder.is_symlink():
                raise PipelineError("Refusing symlinked FreeSurfer subject directory")
            already_imported = (folder / "mri" / "orig" / "001.mgz").is_file()
            if folder.exists() and not already_imported:
                raise PipelineError(
                    "FreeSurfer subject exists but mri/orig/001.mgz is absent. "
                    "Inspect recon-all.log before resetting it. Nothing was deleted."
                )
            if already_imported:
                # The crashed Docker container may have left IsRunning.lh+rh.
                # Only a verified, older marker with no other active FreeSurfer
                # container can be cleared; all recon intermediates are kept.
                resume.clear_stale_isrunning(folder, subject, SUBJECTS)
                print("Resuming existing FreeSurfer subject using -all (FreeSurfer 7.4.1).")
            input_folder = study if variant == "original" else image.parent
            args = [
                "docker", "run", "--rm",
                "--mount", "type=bind,source=" + str(input_folder.resolve()) +
                           ",target=/input,readonly",
                "--mount", "type=bind,source=" + str(SUBJECTS.resolve()) +
                           ",target=/subjects",
                "--mount", "type=bind,source=" + str(LICENSE.resolve()) +
                           ",target=/opt/pacni-license.txt,readonly",
                "-e", "SUBJECTS_DIR=/subjects", "-e", "FS_LICENSE=/opt/pacni-license.txt",
                FS_IMAGE, "recon-all", "-sd", "/subjects", "-s", subject,
            ]
            if already_imported:
                # FreeSurfer 7.4.1 explicitly rejects "-make" as unsupported.
                # "-all" with no "-i" reuses the existing subject/import and
                # runs the required reconstruction stages without reimporting.
                # Keep serial one-thread recovery below after the topology crash.
                args.append("-all")
            else:
                args.extend(["-i", "/input/" + image.relative_to(input_folder).as_posix(),
                             "-all"])
            if already_imported:
                # Recovery runs one hemisphere at a time with one CPU thread.
                # Parallel topology correction failed with SIGSEGV for a
                # previously interrupted SynthSR subject. Conservative
                # scheduling reduces resource pressure, not the anatomical
                # uncertainty of synthetic MRI or all algorithm crash causes.
                args.extend(["-openmp", "1"])
                print("Recovery mode: serial FreeSurfer, one OpenMP thread.")
            else:
                args.extend(["-parallel", "-openmp", str(min(os.cpu_count() or 2, 8))])
            with reconstruction_progress(folder):
                sh(args)
            if not completed(study, variant):
                raise PipelineError("FreeSurfer did not create recon-all.done; inspect recon-all.log")
    except resume.ResumeError as error:
        raise PipelineError(str(error)) from None

def inspect(study, variant="original"):
    folder = subject_dir(study, variant)
    result = {"study": study.name, "subject_id": subject_id(study, variant),
              "source_variant": variant,
              "recon_complete": completed(study, variant),
              "structural_qc": "fail", "visual_qc": "not_performed",
              "stats": {}, "gwr_available": False}
    if not result["recon_complete"]:
        return result
    for name in STATS:
        path = folder / "stats" / name
        if not path.is_file():
            result["stats"][name] = "missing"
            return result
        lines = path.read_text(errors="replace").splitlines()
        n = sum(bool(x.strip()) and not x.lstrip().startswith("#") for x in lines)
        result["stats"][name] = n
        minimum = 30 if "aparc" in name else 35
        if n < minimum or not any("# ColHeaders" in x for x in lines):
            return result
    gwrs = [folder / "stats" / (h + ".w-g.pct.stats") for h in ("lh", "rh")]
    result["gwr_available"] = all(p.is_file() and p.stat().st_size > 100
                                   for p in gwrs)
    result["structural_qc"] = "pass"
    return result


def quality_gate(study, variant="original"):
    report = inspect(study, variant)
    out = RESULTS / subject_id(study, variant)
    out.mkdir(parents=True, exist_ok=True)
    (out / "qc.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    if console_output().verbose() or report["structural_qc"] != "pass":
        print(json.dumps(report, indent=2))
    else:
        print("Structural QC: PASS. Full details:", out / "qc.json", flush=True)
    if report["structural_qc"] != "pass":
        raise PipelineError("Incomplete or invalid FreeSurfer stats; scoring blocked")
    return report


def build_study_report(study, variant="original"):
    """Build an evidence-based research summary without starting Docker or altering MRI."""
    out = RESULTS / subject_id(study, variant)
    folder = subject_dir(study, variant)
    lines = [
        "DunedinPACNI — отчет по исследованию",
        "Исследование: " + study.name,
        "ID реконструкции: " + subject_id(study, variant),
        "Тип входа: " + ("СИНТЕТИЧЕСКИЙ SynthSR (НЕ оригинальная МРТ)"
                          if variant == "synthsr" else "оригинальная анатомическая МРТ"),
        "",
    ]

    image = None
    provenance_ok = False
    try:
        image = active_input(study, variant)
        display = (image.relative_to(study) if variant == "original"
                   else image.resolve().relative_to(ROOT.resolve()))
        lines.append("T1: " + str(display))
        try:
            provenance(study, image, variant)
            provenance_ok = True
        except (PipelineError, OSError, ValueError) as error:
            lines.append("Целостность входных данных: НЕ ПОДТВЕРЖДЕНА (" +
                         str(error) + ")")
    except (PipelineError, OSError) as error:
        lines.append("T1: не найден или не выбран (" + str(error) + ")")

    finished = completed(study, variant)
    if finished:
        lines.append("FreeSurfer recon-all: завершен (recon-all.done)")
    elif folder.is_dir():
        lines.append("FreeSurfer recon-all: не завершен; обнаружен рабочий каталог")
    else:
        lines.append("FreeSurfer recon-all: не запускался / нет результатов")
    structurally_valid = False
    try:
        evidence = inspect(study, variant)
        structurally_valid = evidence["structural_qc"] == "pass"
    except (OSError, ValueError) as error:
        lines.append("Автоматический структурный QC: ошибка чтения (" + str(error) + ")")
    if structurally_valid:
        lines.append("Автоматический структурный QC: пройден (проверены файлы статистики)")
    elif finished:
        lines.append("Автоматический структурный QC: не пройден; требуется пункт 4")
    else:
        lines.append("Автоматический структурный QC: пока недоступен")
    lines.append("Визуальная оценка сегментации: не выполнялась автоматически")

    metadata_path = study / "scan.json"
    if metadata_path.is_file():
        try:
            acquisition = json.loads(metadata_path.read_text(encoding="utf-8"))
            if isinstance(acquisition, dict):
                seq = acquisition.get("sequence")
                field = acquisition.get("field_strength_t")
                if seq:
                    lines.append("Протокол: " + str(seq))
                if field:
                    lines.append("Поле сканера: " + str(field) + " Тл")
        except (OSError, ValueError):
            lines.append("Метаданные сканирования: повреждены или не читаются")

    lines.extend(["", "РЕЗУЛЬТАТ / ЗАКЛЮЧЕНИЕ"])
    result_path = out / "pacni.csv"
    run_path = out / "run.json"
    if not finished or not structurally_valid or not provenance_ok:
        lines.append("Численный результат DunedinPACNI недоступен для подтвержденной интерпретации.")
        if not finished:
            lines.append("Что делать: запустить/завершить пункт 3 (FreeSurfer recon-all).")
        elif not structurally_valid:
            lines.append("Что делать: проверить/выполнить пункт 4 (структурный QC).")
        else:
            lines.append("Что делать: проверить выбранный T1 и согласованность метаданных.")
    elif not result_path.is_file() or not run_path.is_file():
        lines.append("DunedinPACNI еще не рассчитан; данных FreeSurfer недостаточно для числа.")
        lines.append("Что делать: выполнить пункт 5 (DunedinPACNI score).")
    else:
        try:
            run = json.loads(run_path.read_text(encoding="utf-8"))
            if not isinstance(run, dict) or run.get("study") != study.name:
                raise ValueError("run.json does not match the selected study")
            if run.get("result") != "pacni.csv":
                raise ValueError("run.json does not reference pacni.csv")
            if run.get("source_variant", "original") != variant:
                raise ValueError("Run input variant mismatch")
            if run.get("freesurfer_image") != FS_IMAGE:
                raise ValueError("FreeSurfer version differs from current configuration")
            with result_path.open("r", encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                if not reader.fieldnames or not {"ID", "pacni"}.issubset(reader.fieldnames):
                    raise ValueError("CSV must include ID and pacni columns")
                records = list(reader)
            if len(records) != 1 or records[0]["ID"] != subject_id(study, variant):
                raise ValueError("CSV participant ID or row count mismatch")
            value = float(records[0]["pacni"])
            if not math.isfinite(value):
                raise ValueError("Invalid non-finite pacni value")
            lines.append("DunedinPACNI: " + format(value, ".5f"))
            lines.append("Модель: " + (
                "без показателей GWR" if not run.get("gwr_available", False)
                else "с показателями GWR"
            ))
            lines.append(
                "Интерпретация: исследовательская оценка темпа биологического старения "
                "по структурной МРТ, а не «возраст мозга» в годах."
            )
            lines.append(
                "Более высокое значение соответствует более быстрому темпу "
                "по шкале модели; для индивидуального диагноза и оценки "
                "изменения во времени одной точки недостаточно."
            )
        except (OSError, ValueError, KeyError, TypeError, UnicodeError) as error:
            lines.append("Численный результат найден, но не прошел проверку: " +
                         str(error))
            lines.append("Результат нельзя интерпретировать; проверь пункт 5 и файлы расчета.")

    if variant == "synthsr":
        lines.extend([
            "",
            "ВНИМАНИЕ: СИНТЕТИЧЕСКИЙ РЕЗУЛЬТАТ",
            "SynthSR предсказывает промежуточную анатомию по обученной модели.",
            "Синтетические срезы не являются измерением и не годятся для "
            "радиологического заключения или исключения патологий.",
            "SynthSR может замещать патологические изменения нормальной тканью.",
            "Синтетический сигнал GWR исключен из модели PACNI.",
            "Результат не сопоставим напрямую с PACNI по оригинальной 3D T1.",
        ])
    lines.extend([
        "",
        "ОГРАНИЧЕНИЯ",
        "Автоматический QC проверяет наличие и структуру файлов, но не качество "
        "границ мозга, поверхностей и анатомической сегментации.",
        "Перед выводами требуется визуальная проверка FreeSurfer.",
        "DunedinPACNI не является радиологическим заключением или диагнозом.",
        "Модель разработана с FreeSurfer 6.0; текущая конфигурация использует "
        + FS_IMAGE + ".",
        "Сравнение разных лет требует сопоставимых сканеров/протоколов "
        "и одинаковой методики обработки.",
    ])
    return "\n".join(lines) + "\n"


def report_study(study, variant="original"):
    """Show the complete local report and keep a UTF-8 copy for later inspection."""
    summary = build_study_report(study, variant)
    output = RESULTS / subject_id(study, variant) / "report.txt"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(summary, encoding="utf-8")
    print(summary)
    print("Отчет сохранен:", output)
    return output


def atomic_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".result-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def write_json(path, value):
    atomic_bytes(path, json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"))


def read_score(path, expected_id):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Missing or symlinked score")
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"ID", "pacni"}.issubset(reader.fieldnames or []):
            raise ValueError("Missing score columns")
        rows = list(reader)
    if len(rows) != 1 or rows[0]["ID"] != expected_id:
        raise ValueError("Score belongs to another reconstruction")
    value = float(rows[0]["pacni"])
    if not math.isfinite(value):
        raise ValueError("Non-finite score")
    return value


def score(study, variant="original", force_no_gwr=False):
    image = active_input(study, variant)
    evidence = provenance(study, image, variant)
    print("Structural QC: running", flush=True)
    report = quality_gate(study, variant)
    print("Structural QC: passed (visual QC separate). DunedinPACNI: running", flush=True)
    check_docker()
    sid = subject_id(study, variant)
    out = RESULTS / sid
    use_gwr = not (force_no_gwr or variant == "synthsr") and report["gwr_available"]
    # Every scoring attempt has a fresh directory. Never select a CSV from
    # an earlier failed run and never replace the previous run's files.
    runs = out / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="run-", dir=runs))
    index = synth_index(study) if variant == "synthsr" else None
    record = {
        "schema_version": 2, "study": study.name, "subject_id": sid,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "freesurfer_image": FS_IMAGE, "r_image": R_IMAGE,
        "source_variant": variant, "synthetic": variant == "synthsr",
        "source_description": index.get("source_description") if index else "Original T1",
        "source_geometry": index.get("source_geometry") if index else None,
        "source_sha256": index.get("source_sha256") if index else None,
        "input_provenance": evidence,
        "gwr_available": use_gwr,  # legacy report compatibility
        "gwr_used": use_gwr, "gwr_measurable": bool(report["gwr_available"]) and variant == "original",
        "result": "pacni.csv", "qc": "automatic checks only; visual inspection pending",
        "status": "started",
    }
    write_json(run_dir / "run.json", record)
    write_json(run_dir / "qc.json", report)
    (run_dir / "sublist.csv").write_text("ID\n" + sid + "\n", encoding="utf-8")
    try:
        sh(["docker", "build", "-f", str(ROOT / "docker" / "Dockerfile.pacni"),
            "-t", R_IMAGE, str(ROOT)])
        sh(["docker", "run", "--rm",
            "--mount", "type=bind,source=" + str(SUBJECTS.resolve()) +
            ",target=/subjects,readonly",
            "--mount", "type=bind,source=" + str(run_dir.resolve()) + ",target=/results",
            R_IMAGE, "Rscript", "/opt/pacni/run_pacni.R", "/subjects", "/results",
            "FALSE" if use_gwr else "TRUE"])
        files = list(run_dir.glob("*_df_pacni.csv"))
        if len(files) != 1:
            raise PipelineError("Expected exactly one new PACNI CSV")
        record["pacni"] = read_score(files[0], sid)
        atomic_bytes(run_dir / "pacni.csv", files[0].read_bytes())
        record["status"] = "complete"
    except Exception:
        record["status"] = "failed"
        raise
    finally:
        record["finished_utc"] = datetime.now(timezone.utc).isoformat()
        write_json(run_dir / "run.json", record)
    # Backwards-compatible latest default report, not the source of history.
    # An explicit no-GWR native experiment must never replace that report.
    if not force_no_gwr:
        # Archive the pre-upgrade canonical result before replacing it.
        old = out / "pacni.csv"
        old_meta = out / "run.json"
        if old.is_file() and old_meta.is_file():
            try:
                previous = json.loads(old_meta.read_text(encoding="utf-8"))
                pointer = previous.get("history_run", "")
                linked = (isinstance(pointer, str) and
                          re.fullmatch(r"run-[A-Za-z0-9_-]+", pointer) and
                          (runs / pointer / "pacni.csv").is_file() and
                          (runs / pointer / "pacni.csv").read_bytes() == old.read_bytes())
            except (OSError, ValueError, AttributeError, TypeError):
                linked = False
            if not linked:
                legacy = runs / ("legacy-" + hashlib.sha256(
                    old.read_bytes() + b"\0" + old_meta.read_bytes()).hexdigest())
                if not legacy.exists():
                    legacy.mkdir()
                    atomic_bytes(legacy / "pacni.csv", old.read_bytes())
                    atomic_bytes(legacy / "run.json", old_meta.read_bytes())
        atomic_bytes(out / "pacni.csv", (run_dir / "pacni.csv").read_bytes())
        write_json(out / "run.json", dict(record, history_run=run_dir.name))
    print("DunedinPACNI:", format(record["pacni"], ".7f"), flush=True)
    print("PACNI result:", run_dir / "pacni.csv")
    if variant == "synthsr":
        print("SYNTHETIC RESEARCH OUTPUT — anatomy and contrast are AI-generated; no GWR used.")
    print("PROVISIONAL: visual segmentation QC has not been performed.")
    return run_dir


def experiment_history(study):
    """Inventory saved runs without running Docker or changing past results."""
    native = subject_id(study)
    pattern = re.compile(re.escape(native) + r"(?:_synthsr_[0-9a-f]{8})?$")
    sr = upscaler()
    variants = {native + "_synthsr_" + v["source_sha256"][:8]: v
                for v in sr.verified_variants(study)}
    rows = []
    def add(folder, sid, kind, meta=None, csv_path=None):
        meta = meta or {}
        if meta.get("study", study.name) != study.name or meta.get("subject_id", sid) != sid:
            return
        if meta.get("source_variant", kind) != kind:
            return
        file = csv_path or folder / "pacni.csv"
        status = meta.get("status", "saved")
        try:
            value = read_score(file, sid)
        except (OSError, ValueError, TypeError):
            value = None
            if status not in ("started", "failed"):
                status = "missing/invalid"
        # Failed/incomplete records never present an apparent successful score.
        if status in ("started", "failed"):
            value = None
        mode = meta.get("gwr_used", meta.get("gwr_available"))
        label = meta.get("source_description") or (
            "Original T1" if kind == "original" else
            variants.get(sid, {}).get("source_description", "Historical SynthSR (source metadata unavailable)"))
        rows.append({"subject_id": sid, "variant": kind, "source": label,
                     "model": "with GWR" if mode is True else "no GWR" if mode is False else "unknown",
                     "pacni": value, "status": status, "path": str(file),
                     "started_utc": meta.get("started_utc"),
                     "selectable": kind == "original" or sid in variants})
    def metadata(path):
        try:
            if path.is_symlink():
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None
    if RESULTS.is_dir():
        for folder in sorted(RESULTS.iterdir()):
            sid = folder.name
            if not pattern.fullmatch(sid) or not folder.is_dir() or folder.is_symlink():
                continue
            kind = "original" if sid == native else "synthsr"
            archived_names = set()
            legacy_aliases = []
            run_root = folder / "runs"
            if run_root.is_dir() and not run_root.is_symlink():
                for run in sorted(run_root.iterdir()):
                    if not run.is_dir() or run.is_symlink() or not run.name.startswith(("run-", "legacy-")):
                        continue
                    meta = metadata(run / "run.json")
                    if meta is None:
                        continue
                    add(run, sid, kind, meta)
                    if (run / "pacni.csv").is_file():
                        archived_names.add(run.name)
                        if run.name.startswith("legacy-"):
                            legacy_aliases.append((run / "pacni.csv").read_bytes())
            current = metadata(folder / "run.json")
            canonical = folder / "pacni.csv"
            current_bytes = canonical.read_bytes() if canonical.is_file() and not canonical.is_symlink() else None
            pointer = (current or {}).get("history_run")
            linked = isinstance(pointer, str) and pointer in archived_names
            if current_bytes is not None and not linked:
                add(folder, sid, kind, current)
                legacy_aliases.append(current_bytes)
            # Each old timestamped CSV is a separate historical run, even
            # when two scores happen to be equal. Consume at most one alias
            # per canonical/archived legacy copy, newest match first.
            for file in reversed(sorted(folder.glob("*_df_pacni.csv"))):
                if file.is_symlink() or not file.is_file():
                    continue
                data = file.read_bytes()
                if data in legacy_aliases:
                    legacy_aliases.remove(data)
                else:
                    add(folder, sid, kind, {}, file)
    # Recover the manually generated native/no-GWR experiment from the
    # documented local command. Match exact CSV ID; folder naming is only
    # a hint, not proof of model configuration.
    legacy = RESULTS / "experiments"
    if legacy.is_dir() and not legacy.is_symlink():
        for folder in sorted(legacy.glob("*_native_no_gwr_*")):
            if not folder.is_dir() or folder.is_symlink():
                continue
            for file in sorted(folder.glob("*_df_pacni.csv")):
                try:
                    read_score(file, native)
                except (OSError, ValueError, TypeError):
                    continue
                add(folder, native, "original", {"status": "legacy manual; no-GWR label unverified"}, file)
    # Alternative reconstructions have their own isolated experiment directories.
    alt = RESULTS / native / "alternatives"
    for method in ("supersynth", "clinical"):
        for run in sorted((alt / method).glob("run-*")):
            meta = metadata(run / "run.json")
            if not meta or meta.get("native_id") != native or meta.get("method") != method:
                continue
            value = None
            if meta.get("status") == "complete":
                try:
                    value = read_score(run / "pacni.csv", meta["subject_id"])
                except (OSError, ValueError, TypeError, KeyError):
                    pass
            rows.append({"subject_id": meta.get("subject_id", ""), "variant": method,
                         "source": method + ": " + str(meta.get("source_description", "")),
                         "model": "no GWR", "pacni": value,
                         "status": meta.get("status", "unknown"), "path": str(run / "run.json"),
                         "started_utc": meta.get("started_utc"), "selectable": False})
    # Also show generated variants that have not yet been scored.
    represented = {row["subject_id"] for row in rows}
    for sid, item in variants.items():
        if sid not in represented:
            rows.append({"subject_id": sid, "variant": "synthsr",
                         "source": item.get("source_description", "SynthSR"),
                         "model": "no GWR (planned)", "pacni": None,
                         "status": "generated; no saved score",
                         "path": str(item["output_path"]), "started_utc": None,
                         "selectable": True})
    return rows


def show_experiment_history(study):
    rows = experiment_history(study)
    print("Saved calculation history —", study.name)
    if not rows:
        print("No saved scores found.")
    for i, row in enumerate(rows, 1):
        value = row["pacni"]
        print(f'{i}. {row["source"]} | {row["model"]} | '
              + (f'{value:.7f}' if value is not None else "--")
              + f' | {row["status"]}')
        print("   ", row["subject_id"], "|", row["started_utc"] or "legacy time not recorded")
        print("   ", row["path"])
        if not row["selectable"]:
            print("    Historical/isolated experiment; view only.")
    print("Research only. Visual segmentation QC has not been performed automatically.")
    print("Different GWR modes and synthetic inputs are not interchangeable.")


def compare_morphometry(study):
    """Compare completed same-study reconstructions without touching inputs."""
    native = subject_id(study)
    # The reference must have verified native provenance.
    provenance(study, active_input(study))
    if inspect(study)["structural_qc"] != "pass":
        raise PipelineError("Native reference has incomplete or invalid stats")
    markers = ("IsRunning.lh", "IsRunning.rh", "IsRunning.lh+rh")
    if any((SUBJECTS / native / "scripts" / marker).is_file() for marker in markers):
        raise PipelineError("Native reference has an active or stale FreeSurfer lock")
    pattern = re.compile(re.escape(native) + r"_synthsr_[0-9a-f]{8}$")
    selected = [native]
    notes = []
    verified = {native + "_synthsr_" + v["source_sha256"][:8]: v
                for v in upscaler().verified_variants(study)}
    for folder in sorted(SUBJECTS.iterdir()):
        if not pattern.fullmatch(folder.name):
            continue
        if folder.is_symlink() or not folder.is_dir():
            continue
        if not (folder / "scripts" / "recon-all.done").is_file():
            continue
        if any((folder / "scripts" / marker).is_file()
               for marker in ("IsRunning.lh", "IsRunning.rh", "IsRunning.lh+rh")):
            print("Skipping active or stale-locked reconstruction:", folder.name)
            continue
        if not all((folder / "stats" / name).is_file() for name in STATS):
            print("Skipping incomplete stats:", folder.name)
            continue
        item = verified.get(folder.name)
        # Match the saved reconstruction input signature when the full
        # derivative manifest still exists. Do not select/switch the variant.
        provenance_verified = False
        if item:
            digest = hashlib.sha256(json.dumps({
                "source_sha256": item["source_sha256"],
                "output_sha256": item["output_sha256"],
                "model_ref": item["model_ref"],
            }, sort_keys=True).encode("utf-8")).hexdigest()
            records = [PROVENANCE / (folder.name + ".json"), folder / "pacni-input.json"]
            found = []
            for record in records:
                if record.is_symlink():
                    raise PipelineError("Symlinked historical provenance")
                if record.is_file():
                    found.append(json.loads(record.read_text(encoding="utf-8")))
            if found:
                if any(r.get("signature") != digest or r.get("fs_image") != FS_IMAGE or
                       r.get("variant") != "synthsr" for r in found):
                    print("Skipping mismatched derivative/reconstruction provenance:", folder.name)
                    continue
                provenance_verified = True
        selected.append(folder.name)
        notes.append({"subject_id": folder.name,
                      "source": item.get("source_description") if item else None,
                      "derivative_manifest_verified": bool(item),
                      "reconstruction_provenance_verified": provenance_verified,
                      "note": "Historical stats only; full provenance unavailable" if not provenance_verified else
                              "Derivative and reconstruction provenance verified; visual QC not performed"})
    if len(selected) < 2:
        raise PipelineError("No completed synthetic variants for this study")
    check_docker()
    root = RESULTS / native / "comparisons"
    root.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="morphometry-", dir=root))
    (out / "sublist.csv").write_text("ID\n" + "\n".join(selected) + "\n", encoding="ascii")
    meta = {"study": study.name, "native": native, "variants": notes,
            "missing_gwr": True, "created_utc": datetime.now(timezone.utc).isoformat(),
            "status": "started"}
    write_json(out / "comparison.json", meta)
    script = Path(__file__).resolve().with_name("compare_morphometry.R")
    try:
        sh(["docker", "run", "--rm", "--pull", "never", "--network", "none",
            "--mount", "type=bind,source=" + str(SUBJECTS.resolve()) + ",target=/subjects,readonly",
            "--mount", "type=bind,source=" + str(out.resolve()) + ",target=/results",
            "--mount", "type=bind,source=" + str(script) + ",target=/audit.R,readonly",
            R_IMAGE, "Rscript", "/audit.R", "/subjects", "/results"])
        report = (out / "report.txt").read_text(encoding="utf-8")
        labels = "\nInput provenance:\n" + "\n".join(
            note["subject_id"] + " | " + (note["source"] or "Unknown source") + " | " + note["note"]
            for note in notes) + "\n"
        atomic_bytes(out / "report.txt", (report + labels).encode("utf-8"))
        meta["status"] = "complete"
    except Exception:
        meta["status"] = "failed"
        raise
    finally:
        meta["finished_utc"] = datetime.now(timezone.utc).isoformat()
        write_json(out / "comparison.json", meta)
    print(report + labels, flush=True)
    print("Comparison saved:", out)
    return out


def compare_study_metadata():
    """Conservative cross-study consistency check; never claim validation
    when scanner/protocol metadata are absent. Optional per-study scan.json
    records declared acquisition metadata, not verified DICOM headers.
    """
    keys = ("scanner_model", "field_strength_t", "sequence", "voxel_size_mm")
    known = {}
    incomplete = []
    for study in studies():
        path = study / "scan.json"
        if not path.is_file():
            incomplete.append(study.name)
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or any(k not in data or data[k] in ("", None)
                                              for k in keys):
            incomplete.append(study.name)
            continue
        known[study.name] = {k: data[k] for k in keys}
    differences = []
    items = sorted(known.items())
    if len(items) >= 2:
        first_name, first_values = items[0]
        for name, values in items[1:]:
            for key in keys:
                if values[key] != first_values[key]:
                    differences.append({"first": first_name, "second": name,
                                        "field": key, "first_value": first_values[key],
                                        "second_value": values[key]})
    # FreeSurfer image mismatch is also a comparability warning, even when
    # scanner metadata are unavailable.
    recon_versions = {}
    for study in studies():
        source = provenance_path(study)
        if not source.is_file():
            source = subject_dir(study) / "pacni-input.json"
        if source.is_file():
            value = json.loads(source.read_text(encoding="utf-8")).get("fs_image")
            if value:
                recon_versions[study.name] = value
    if len(set(recon_versions.values())) > 1:
        differences.append({"field": "freesurfer_image", "values": recon_versions})
    status = ("review_required" if differences else
              "metadata_consistent_not_validated" if
              len(items) >= 2 and not incomplete else "insufficient_metadata")
    result = {
        "status": status, "studies": [p.name for p in studies()],
        "declared_metadata": known, "missing_metadata": incomplete,
        "freesurfer_images": recon_versions, "differences": differences,
        "note": "This is a declared-metadata check, not a visual QC or scanner harmonization."
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "comparability.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["list", "convert", "preflight", "recon", "qc", "score", "all", "compare", "report", "upscale", "all-synthsr", "report-synthsr", "upscale-status", "history", "select-synthsr", "score-no-gwr", "compare-morphometry", "supersynth", "clinical"])
    parser.add_argument("study", nargs="?")
    args = parser.parse_args()
    if args.command == "compare":
        compare_study_metadata()
        return
    if args.command == "upscale-status":
        print(json.dumps({study.name: bool(synth_index(study)) for study in studies()},
                         ensure_ascii=True))
        return
    if args.command == "list":
        if not studies():
            print("Place scans under MRI/<study>/")
        for study in studies():
            mark = " [UPSCALED via SynthSR]" if synth_index(study) else ""
            try:
                image = select_input(study)
                status = "[complete]" if completed(study) else "[not processed]"
                print(study.name, "->", image.relative_to(study), status + mark)
            except PipelineError as error:
                print(study.name, "[native T1 not available]", error, mark)
        return
    if args.study is None:
        parser.error("A study name is required")
    study = get_study(args.study)
    if args.command == "upscale":
        try:
            upscaler().upscale(study)
        except Exception as error:
            raise PipelineError(str(error)) from error
        return
    if args.command == "history":
        show_experiment_history(study)
        return
    if args.command == "select-synthsr":
        try:
            upscaler().choose_variant(study)
        except Exception as error:
            raise PipelineError(str(error)) from error
        return
    if args.command in ("supersynth", "clinical"):
        path = Path(__file__).resolve().with_name("alternative_reconstruction.py")
        spec = importlib.util.spec_from_file_location("alternative_reconstruction", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        try:
            mod.run(study, args.command, sys.modules[__name__])
        except Exception as error:
            raise PipelineError(str(error)) from error
        return
    if args.command == "compare-morphometry":
        compare_morphometry(study)
        return
    if args.command == "score-no-gwr":
        score(study, force_no_gwr=True)
        return
    if args.command == "all-synthsr":
        reconstruct(study, "synthsr")
        score(study, "synthsr")
        return
    if args.command == "report-synthsr":
        report_study(study, "synthsr")
        return
    if args.command == "convert":
        subprocess.run([sys.executable, str(ROOT / "scripts" / "dicom_import.py"),
                        study.name], check=True)
        return
    if args.command == "report":
        report_study(study)
        return
    if args.command == "preflight":
        print("T1:", select_input(study))
        check_license()
        check_docker()
        print("Preflight OK")
    elif args.command == "recon":
        reconstruct(study)
    elif args.command == "qc":
        quality_gate(study)
    elif args.command == "score":
        score(study)
    elif args.command == "all":
        try:
            select_input(study)
        except PipelineError:
            # A normal DICOM export has nested numbered sequence directories.
            # The operator must choose and explicitly confirm a 3D T1 series.
            subprocess.run([sys.executable,
                            str(ROOT / "scripts" / "dicom_import.py"),
                            study.name], check=True)
        reconstruct(study)
        score(study)


if __name__ == "__main__":
    try:
        main()
    except (PipelineError, subprocess.CalledProcessError, OSError, ValueError) as error:
        print("ERROR:", error, file=sys.stderr)
        sys.exit(1)
