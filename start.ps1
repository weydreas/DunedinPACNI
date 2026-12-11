$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Backend = Join-Path $Root 'scripts\mri_pipeline.py'
$Mri = Join-Path $Root 'MRI'
if (-not (Test-Path -LiteralPath $Mri)) { New-Item -ItemType Directory -Path $Mri | Out-Null }
$Python = $null
$Prefix = @()
if (Get-Command py -ErrorAction SilentlyContinue) { $Python = 'py'; $Prefix = @('-3') }
elseif (Get-Command python -ErrorAction SilentlyContinue) { $Python = 'python' }
if (-not $Python) { Write-Host 'ERROR: Python 3 is required.' -ForegroundColor Red; exit 1 }

$FreeSurferLicense = Join-Path $Root 'config\license.txt'
$LicenseWizard = Join-Path $Root 'scripts\license_setup.py'

function Invoke-LicenseSetup {
    if (-not (Test-Path -LiteralPath $LicenseWizard)) {
        Write-Host 'ERROR: scripts\license_setup.py is missing; run git pull.' -ForegroundColor Red
        return $false
    }
    $params = @($Prefix) + @($LicenseWizard, 'setup')
    & $Python @params
    if ($LASTEXITCODE -ne 0) {
        Write-Host 'FreeSurfer license setup not completed.' -ForegroundColor Yellow
        return $false
    }
    return $true
}

function Invoke-Pipeline([string]$Action, [string]$Study) {
    if ($Action -in @('preflight', 'recon', 'all', 'all-synthsr', 'supersynth', 'clinical') -and -not (Test-Path -LiteralPath $FreeSurferLicense)) {
        Write-Host 'FreeSurfer license is not installed; starting one-time setup.' -ForegroundColor Yellow
        $licenseReady = Invoke-LicenseSetup
        if (-not $licenseReady) {
            Read-Host 'Press Enter to continue' | Out-Null
            return
        }
    }
    $argsToPass = @($Prefix) + @($Backend, $Action, $Study)
    & $Python @argsToPass
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Step $Action failed (exit $LASTEXITCODE). See error above." -ForegroundColor Red
    } else {
        Write-Host "Step $Action finished." -ForegroundColor Green
    }
    Read-Host 'Press Enter to continue' | Out-Null
}

$PatientBackend = Join-Path $Root 'scripts\patient_cli.py'

function Get-PatientState {
    $argsToPass = @($Prefix) + @($PatientBackend, 'menu')
    $json = (& $Python @argsToPass) -join ''
    if ($LASTEXITCODE -ne 0) { throw 'Patient registry cannot be read' }
    return ConvertFrom-Json -InputObject $json
}

function Get-PatientScans([string]$PatientId) {
    # Never return an unwrapped JSON array: PowerShell can treat a bare array
    # differently for 0, 1 and N records depending on pipeline enumeration.
    # The Python studies-menu contract always returns an object with count.
    $argsToPass = @($Prefix) + @($PatientBackend, 'studies-menu', $PatientId)
    $json = (& $Python @argsToPass) -join ''
    if ($LASTEXITCODE -ne 0) { throw 'Patient MRI list cannot be read' }
    $payload = ConvertFrom-Json -InputObject $json
    if ($null -eq $payload -or $null -eq $payload.count -or
        [string]$payload.patient_id -ne $PatientId) {
        throw 'Patient MRI list has an invalid response'
    }
    $items = @()
    foreach ($scan in $payload.studies) {
        if ($null -eq $scan -or -not $scan.name -or -not $scan.root -or
            [string]$scan.patient_id -ne $PatientId) {
            throw 'Patient MRI list includes a malformed study'
        }
        $items += $scan
    }
    if ($items.Count -ne [int]$payload.count) {
        throw 'Patient MRI list count differs from the registry'
    }
    foreach ($scan in $items) { Write-Output $scan }
}

function Invoke-PatientAction([string]$Action, [string]$First, [string]$Second) {
    $argsToPass = @($Prefix) + @($PatientBackend, $Action)
    if ($First) { $argsToPass += $First }
    if ($Second) { $argsToPass += $Second }
    & $Python @argsToPass
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Operation $Action was rejected; source files were preserved." -ForegroundColor Yellow
    } else {
        Write-Host "Operation $Action finished." -ForegroundColor Green
    }
    Read-Host 'Press Enter to continue' | Out-Null
}

function Show-StudyMenu([object]$SelectedScan) {
    $oldMriRoot = $env:PACNI_MRI_ROOT
    $oldPatientId = $env:PACNI_PATIENT_ID
    $oldVisible = $env:PACNI_VISIBLE_STUDIES
    try {
        $allPatientScans = @(Get-PatientScans ([string]$SelectedScan.patient_id))
        $visibleNames = @()
        foreach ($scan in $allPatientScans) {
            if ([string]$scan.root -eq [string]$SelectedScan.root) {
                $visibleNames += [string]$scan.name
            }
        }
        $env:PACNI_VISIBLE_STUDIES = ConvertTo-Json -InputObject $visibleNames -Compress
        $env:PACNI_MRI_ROOT = [string]$SelectedScan.root
        if ($SelectedScan.storage_patient_id) {
            $env:PACNI_PATIENT_ID = [string]$SelectedScan.storage_patient_id
        } else {
            Remove-Item Env:PACNI_PATIENT_ID -ErrorAction SilentlyContinue
        }
        $Study = [string]$SelectedScan.name
        while ($true) {
            Clear-Host
            Write-Host "MRI pipeline: $Study" -ForegroundColor Cyan
            $statusArgs = @($Prefix) + @($Backend, 'list')
            & $Python @statusArgs
            Write-Host ''
            Write-Host '1. Stage 0: Convert nested DICOM series to 3D T1 NIfTI'
            Write-Host '2. Preflight (T1, Docker, FreeSurfer license)'
            Write-Host '3. Stage 1: FreeSurfer recon-all'
            Write-Host '4. Stage 2: Automatic structural QC'
            Write-Host '5. Stage 3: DunedinPACNI score'
            Write-Host '6. Full pipeline (DICOM -> recon -> QC -> PACNI)'
            Write-Host '7. Show study statuses'
            Write-Host '8. Compare acquisition metadata across years'
            Write-Host '9. Set up/check FreeSurfer license (one time)'
            Write-Host '10. Show study report and DunedinPACNI conclusion'
            Write-Host '11. Upscale your MRI (SynthSR: SYNTHETIC, not diagnostic)'
            Write-Host '12. Process upscaled MRI (research-only PACNI, no GWR)'
            Write-Host '13. Show upscaled MRI report (research-only)'
            Write-Host '14. Calculation history (all saved scores for this MRI)'
            Write-Host '15. Select existing SynthSR variant (no recomputation)'
            Write-Host '16. Score original MRI without GWR (separate experiment)'
            Write-Host '17. Compare regional morphometry and PACNI contributions'
            Write-Host '18. SuperSynth experiment (research-only, no GWR)'
            Write-Host '19. Recon-all-clinical experiment (research-only)'
            Write-Host '0. Back to patient MRI list'
            $action = Read-Host 'Choose action'
            if ($action -eq '0') { break }
            switch ($action) {
                '1' { Invoke-Pipeline 'convert' $Study }
                '2' { Invoke-Pipeline 'preflight' $Study }
                '3' { Invoke-Pipeline 'recon' $Study }
                '4' { Invoke-Pipeline 'qc' $Study }
                '5' { Invoke-Pipeline 'score' $Study }
                '6' { Invoke-Pipeline 'all' $Study }
                '7' { Invoke-Pipeline 'list' $Study }
                '8' { Invoke-PatientAction 'compare' ([string]$SelectedScan.patient_id) '' }
                '9' { $ok = Invoke-LicenseSetup; Read-Host 'Press Enter to continue' | Out-Null }
                '10' { Invoke-Pipeline 'report' $Study }
                '11' { Invoke-Pipeline 'upscale' $Study }
                '12' { Invoke-Pipeline 'all-synthsr' $Study }
                '13' { Invoke-Pipeline 'report-synthsr' $Study }
                '14' { Invoke-Pipeline 'history' $Study }
                '15' { Invoke-Pipeline 'select-synthsr' $Study }
                '16' { Invoke-Pipeline 'score-no-gwr' $Study }
                '17' { Invoke-Pipeline 'compare-morphometry' $Study }
                '18' { Invoke-Pipeline 'supersynth' $Study }
                '19' { Invoke-Pipeline 'clinical' $Study }
            }
        }
    } finally {
        if ($null -eq $oldMriRoot) { Remove-Item Env:PACNI_MRI_ROOT -ErrorAction SilentlyContinue }
        else { $env:PACNI_MRI_ROOT = $oldMriRoot }
        if ($null -eq $oldPatientId) { Remove-Item Env:PACNI_PATIENT_ID -ErrorAction SilentlyContinue }
        else { $env:PACNI_PATIENT_ID = $oldPatientId }
        if ($null -eq $oldVisible) { Remove-Item Env:PACNI_VISIBLE_STUDIES -ErrorAction SilentlyContinue }
        else { $env:PACNI_VISIBLE_STUDIES = $oldVisible }
    }
}

function Show-PatientMenu([object]$SelectedPatient) {
    $PatientId = [string]$SelectedPatient.id
    while ($true) {
        Clear-Host
        Write-Host "Patient: $($SelectedPatient.label)" -ForegroundColor Cyan
        Write-Host 'Level 2 of 3: MRI studies belonging to this patient' -ForegroundColor Cyan
        try {
            $scans = @(Get-PatientScans $PatientId)
        } catch {
            Write-Host "ERROR reading MRI studies: $_" -ForegroundColor Red
            Read-Host 'Press Enter to return to Patients' | Out-Null
            break
        }
        Write-Host ("Attached MRI studies: {0}" -f $scans.Count)
        if ($scans.Count -eq 0) {
            Write-Host 'No MRI studies assigned yet. Attach an existing MRI below.' -ForegroundColor Yellow
        }
        for ($i = 0; $i -lt $scans.Count; $i++) {
            $storage = [string]$scans[$i].storage_patient_id
            $origin = if ($scans[$i].legacy) {
                ' [original MRI root]'
            } elseif ($storage -and $storage -ne $PatientId) {
                ' [merged source ' + $storage.Substring(0, [Math]::Min(10, $storage.Length)) + ']'
            } else {
                ' [patient storage]'
            }
            Write-Host ("{0}. {1}{2}" -f ($i + 1), $scans[$i].name, $origin)
        }
        Write-Host ''
        Write-Host 'Choose an MRI number above to open ALL processing actions (1-16).' -ForegroundColor Green
        Write-Host 'M. Merge with another patient (persistent aliases, no file deletion)'
        $state = Get-PatientState
        $unassigned = @($state.unassigned_legacy_studies)
        if ($unassigned.Count -gt 0) {
            Write-Host 'A. Attach existing unassigned MRI to this patient'
        }
        Write-Host 'C. Import a selected DICOM series from a public cloud link'
        Write-Host '0. Back to Patients'
        $pick = Read-Host 'Choose MRI number or action'
        if ($pick -eq '0') { break }
        if ($pick -eq 'A' -and $unassigned.Count -gt 0) {
            Write-Host 'Unassigned original MRI studies:' -ForegroundColor Cyan
            for ($j = 0; $j -lt $unassigned.Count; $j++) {
                Write-Host ("{0}. {1}" -f ($j + 1), $unassigned[$j])
            }
            $choice = Read-Host 'Choose MRI number to attach (Enter cancels)'
            $index = 0
            if ([int]::TryParse($choice, [ref]$index) -and
                $index -ge 1 -and $index -le $unassigned.Count) {
                $selectedName = [string]$unassigned[$index - 1]
                Write-Host ("Attach original MRI '{0}' to patient '{1}'?" -f $selectedName, $SelectedPatient.label)
                if ((Read-Host 'Type ASSIGN to confirm') -eq 'ASSIGN') {
                    Invoke-PatientAction 'attach-legacy' $PatientId $selectedName
                }
            }
            continue
        }
        if ($pick -eq 'M') {
            $state = Get-PatientState
            $others = @($state.patients | Where-Object { $_.id -ne $PatientId })
            for ($j = 0; $j -lt $others.Count; $j++) {
                Write-Host ("{0}. {1}" -f ($j + 1), $others[$j].label)
            }
            if ($others.Count -eq 0) { Read-Host 'No other patients; Enter' | Out-Null; continue }
            $choice = Read-Host 'Choose source patient number'
            $index = 0
            if (-not [int]::TryParse($choice, [ref]$index) -or $index -lt 1 -or $index -gt $others.Count) { continue }
            $other = $others[$index - 1]
            Write-Host "Merge '$($other.label)' into '$($SelectedPatient.label)'?"
            if ((Read-Host 'Type MERGE to confirm') -eq 'MERGE') {
                Invoke-PatientAction 'merge' $PatientId ([string]$other.id)
            }
            continue
        }
        if ($pick -eq 'C') {
            Write-Host 'Cloud import support is invoked from a separate safely validated backend.'
            $sharedLink = Read-Host 'Public read-only HTTPS link'
            if (-not $sharedLink) { continue }
            $expiry = Read-Host 'Last access date YYYY-MM-DD (link owner must also set expiry)'
            $env:PACNI_CLOUD_LINK = $sharedLink
            try {
                $importArgs = @($Prefix) + @(Join-Path $Root 'scripts\remote_mri.py', 'interactive', $PatientId, $expiry)
                & $Python @importArgs
                if ($LASTEXITCODE -ne 0) { Write-Host 'Cloud import was not completed.' -ForegroundColor Yellow }
            } finally {
                Remove-Item Env:PACNI_CLOUD_LINK -ErrorAction SilentlyContinue
            }
            Read-Host 'Press Enter to continue' | Out-Null
            continue
        }
        $index = 0
        if ([int]::TryParse($pick, [ref]$index) -and $index -gt 0 -and $index -le $scans.Count) {
            # This is the third menu level: the existing full MRI pipeline.
            Show-StudyMenu $scans[$index - 1]
        } elseif ($pick -notin @('0', 'M', 'A', 'C')) {
            Write-Host 'Select an MRI number from the list above.' -ForegroundColor Yellow
            Read-Host 'Press Enter to continue' | Out-Null
        }
    }
}

while ($true) {
    Clear-Host
    Write-Host 'DunedinPACNI - Patients' -ForegroundColor Cyan
    Write-Host "Project: $Root"
    Write-Host ''
    try {
        $readinessArgs = @($Prefix) + @((Join-Path $Root 'scripts\synthsr_runtime.py'), 'status-readonly')
        & $Python @readinessArgs | ForEach-Object { Write-Host $_ }
        if ($LASTEXITCODE -ne 0) { Write-Host 'Environment readiness unavailable.' -ForegroundColor Yellow }
    } catch {
        Write-Host 'Environment readiness unavailable; patient reports remain accessible.' -ForegroundColor Yellow
    }
    Write-Host ''
    try {
        $state = Get-PatientState
    } catch {
        Write-Host "ERROR reading local patient registry: $_" -ForegroundColor Red
        Read-Host 'Press Enter to retry' | Out-Null
        continue
    }
    $persons = @($state.patients)
    for ($i=0; $i -lt $persons.Count; $i++) {
        Write-Host ("{0}. {1} ({2} MRI)" -f ($i+1), $persons[$i].label, $persons[$i].study_count)
    }
    if ($state.detected_local) {
        Write-Host 'Detected in local DICOM (not yet assigned):' -ForegroundColor Yellow
        foreach ($entry in @($state.detected_local)) {
            Write-Host ("  {0}: {1}" -f $entry.study, $entry.name)
        }
        Write-Host 'Choose D to review and explicitly register these identities.'
    }
    Write-Host 'M. Neural model center (check, download, delete local weights)'
    Write-Host 'N. Create patient (letters, numbers and spaces)'
    if ($state.unassigned_legacy_studies.Count -gt 0) {
        Write-Host ("A. Assign {0} existing legacy MRI folders to a patient" -f $state.unassigned_legacy_studies.Count)
    }
    Write-Host 'D. Discover patient names from local DICOM headers (optional pydicom)'
    Write-Host '0. Exit'
    $pick = Read-Host 'Select patient or action'
    if ($pick -eq '0') { break }
    if ($pick -eq 'M') {
        $modelArgs = @($Prefix) + @(Join-Path $Root 'scripts\model_center.py')
        & $Python @modelArgs
        continue
    }
    if ($pick -eq 'N') {
        $label = Read-Host 'Patient surname/initials or anonymous code'
        if ($label) { Invoke-PatientAction 'create' $label '' }
        continue
    }
    if ($pick -eq 'A' -and $state.unassigned_legacy_studies.Count -gt 0) {
        $unassigned = @($state.unassigned_legacy_studies)
        Write-Host 'Unassigned original MRI folders:'
        for ($j=0; $j -lt $unassigned.Count; $j++) {
            Write-Host ("{0}. {1}" -f ($j+1), $unassigned[$j])
        }
        Write-Host '0. All unassigned folders (only if you verified they belong to ONE person)'
        $folderChoice = Read-Host 'Select MRI number to assign (Enter cancels)'
        if (-not $folderChoice) { continue }
        $folderNumber = -1
        if (-not [int]::TryParse($folderChoice, [ref]$folderNumber) -or
            $folderNumber -lt 0 -or $folderNumber -gt $unassigned.Count) { continue }
        for ($i=0; $i -lt $persons.Count; $i++) {
            Write-Host ("{0}. {1}" -f ($i+1), $persons[$i].label)
        }
        if ($persons.Count -eq 0) {
            Write-Host 'Create a patient first.' -ForegroundColor Yellow
            Read-Host 'Press Enter' | Out-Null
            continue
        }
        $choice = Read-Host 'Assign selected MRI to patient number'
        $index = 0
        if ([int]::TryParse($choice, [ref]$index) -and $index -ge 1 -and $index -le $persons.Count) {
            $studyName = if ($folderNumber -eq 0) { '' } else { [string]$unassigned[$folderNumber-1] }
            if ((Read-Host 'Type ASSIGN to confirm correct patient') -eq 'ASSIGN') {
                Invoke-PatientAction 'attach-legacy' ([string]$persons[$index-1].id) $studyName
            }
        }
        continue
    }
    if ($pick -eq 'D') {
        Invoke-PatientAction 'discover' '' ''
        Write-Host 'Patient names are read from local DICOM headers, not inferred from folder names.'
        Write-Host 'Only unambiguous PatientName+PatientID pairs can be registered.'
        if ((Read-Host 'Type REGISTER to create patients and assign discovered studies') -eq 'REGISTER') {
            Invoke-PatientAction 'register-discovered' '' ''
        }
        continue
    }
    $index = 0
    if ([int]::TryParse($pick, [ref]$index) -and $index -ge 1 -and $index -le $persons.Count) {
        Show-PatientMenu $persons[$index - 1]
    }
}
