#define AppName "SC2 Neuro Integration"
#define AppVersion "1.0.0"
#define PythonArchiveUrl "https://www.python.org/ftp/python/3.14.4/python-3.14.4-amd64.zip"

[Setup]
AppId={{6B7F4964-841D-46A8-994A-4FE438D2A6E5}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Arthur Wiese
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
ExtraDiskSpaceRequired=337641472
OutputBaseFilename=SC2 Neuro Integration Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName={#AppName}

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked
Name: "cudatts"; Description: "Install CUDA acceleration for TTS of Neuro's chat messages (requires NVIDIA GPU and driver; adds about 1.8 GB, total install about 2.1 GB)"; GroupDescription: "Optional features:"; Flags: unchecked

[Files]
Source: "Launcher\SC2 Neuro Integration.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "Clean Program\*.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\SC2 Neuro Integration.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\SC2 Neuro Integration.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[UninstallDelete]
Type: filesandordirs; Name: "{app}\Python"

[Code]
const
  InstallPythonScript =
    'param([string]$InstallDir, [string]$ArchivePath, [string]$LogPath, [string]$PidPath, [string]$StatusPath, [string]$EnableCuda)' + #13#10 +
    '$ErrorActionPreference = ''Stop''' + #13#10 +
    '$extractDir = Join-Path $InstallDir ''_runtime-extract''' + #13#10 +
    '$exitCode = 0' + #13#10 +
    'try {' + #13#10 +
    '  Set-Content -LiteralPath $PidPath -Value $PID -Encoding ASCII' + #13#10 +
    '  Start-Transcript -Path $LogPath -Force | Out-Null' + #13#10 +
    '  if (Test-Path $InstallDir) { Remove-Item -LiteralPath $InstallDir -Recurse -Force }' + #13#10 +
    '  New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null' + #13#10 +
    '  $extractDir = Join-Path $InstallDir ''_runtime-extract''' + #13#10 +
    '  Expand-Archive -LiteralPath $ArchivePath -DestinationPath $extractDir -Force' + #13#10 +
    '  if (-not (Test-Path (Join-Path $extractDir ''python.exe''))) { throw "Python was not found in the downloaded Python archive." }' + #13#10 +
    '  if (-not (Test-Path (Join-Path $extractDir ''DLLs\_tkinter.pyd''))) { throw "The downloaded Python runtime does not include tkinter." }' + #13#10 +
    '  Get-ChildItem -LiteralPath $extractDir -Force | Move-Item -Destination $InstallDir -Force' + #13#10 +
    '  Remove-Item -LiteralPath $extractDir -Recurse -Force' + #13#10 +
    '  $python = Join-Path $InstallDir ''python.exe''' + #13#10 +
    '  if (-not (Test-Path $python)) { throw "Python was not found at $python after extracting the downloaded package." }' + #13#10 +
    '  & $python -m pip --version' + #13#10 +
    '  if ($LASTEXITCODE -ne 0) { throw "The bundled pip installation could not be started." }' + #13#10 +
    '  & $python -m pip install --upgrade ''pip==26.3.1''' + #13#10 +
    '  if ($LASTEXITCODE -ne 0) { throw "Installing pinned pip failed with exit code $LASTEXITCODE." }' + #13#10 +
    '  & $python -m pip install ''aiohappyeyeballs==2.7.1'' ''aiohttp==3.14.5'' ''aiosignal==1.4.0'' ''attrs==26.1.0'' ''flatbuffers==26.12.11'' ''frozenlist==1.8.0'' ''idna==3.22'' ''multidict==7.3.0'' ''numpy==2.5.5'' ''onnxruntime==1.32.0'' ''packaging==26.4'' ''pathvalidate==3.3.1'' ''Pillow==13.0.0'' ''piper-tts==1.9.2'' ''propcache==0.5.4'' ''protobuf==7.37.1'' ''psutil==7.2.2'' ''pytesseract==0.3.13'' ''watchdog==6.0.0'' ''websockets==17.4'' ''yarl==1.25.1''' + #13#10 +
    '  if ($LASTEXITCODE -ne 0) { throw "Installing the application modules failed with exit code $LASTEXITCODE." }' + #13#10 +
    '  if ($EnableCuda -eq ''1'') {' + #13#10 +
    '    & $python -m pip uninstall --yes onnxruntime' + #13#10 +
    '    if ($LASTEXITCODE -ne 0) { throw "Removing CPU-only ONNX Runtime failed with exit code $LASTEXITCODE." }' + #13#10 +
    '    & $python -m pip install ''onnxruntime-gpu[cuda,cudnn]==1.32.0'' ''nvidia-cublas==13.11.0.59'' ''nvidia-cuda-nvrtc==13.5.79'' ''nvidia-cuda-runtime==13.5.76'' ''nvidia-cudnn-cu13==9.29.0.40'' ''nvidia-cufft==12.5.0.65'' ''nvidia-curand==10.4.5.76'' ''nvidia-nvjitlink==13.5.79''' + #13#10 +
    '    if ($LASTEXITCODE -ne 0) { throw "Installing CUDA-enabled ONNX Runtime failed with exit code $LASTEXITCODE." }' + #13#10 +
    '  }' + #13#10 +
    '} catch {' + #13#10 +
    '  Write-Error $_ -ErrorAction Continue' + #13#10 +
    '  $exitCode = 1' + #13#10 +
    '} finally {' + #13#10 +
    '  Stop-Transcript -ErrorAction SilentlyContinue | Out-Null' + #13#10 +
    '  Remove-Item -LiteralPath $ArchivePath -Force -ErrorAction SilentlyContinue' + #13#10 +
    '  if (Test-Path $extractDir) { Remove-Item -LiteralPath $extractDir -Recurse -Force -ErrorAction SilentlyContinue }' + #13#10 +
    '  Set-Content -LiteralPath $StatusPath -Value $exitCode -Encoding ASCII' + #13#10 +
    '}' + #13#10 +
    'exit $exitCode';

var
  DownloadPage: TDownloadWizardPage;

function OpenProcess(dwDesiredAccess: Cardinal; bInheritHandle: Boolean; dwProcessId: Integer): THandle;
  external 'OpenProcess@kernel32.dll stdcall';

function WaitForSingleObject(hHandle: THandle; dwMilliseconds: Cardinal): Cardinal;
  external 'WaitForSingleObject@kernel32.dll stdcall';

function CloseHandle(hObject: THandle): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';

procedure Sleep(dwMilliseconds: Cardinal);
  external 'Sleep@kernel32.dll stdcall';

procedure InitializeWizard;
begin
  DownloadPage := CreateDownloadPage(
    'Downloading Python',
    'Setup needs to download the Python 3.14.4 runtime and Tk GUI support before installing the required modules.',
    nil);
  DownloadPage.ShowBaseNameInsteadOfUrl := True;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ScriptPath, PythonPath, ArchivePath, LogPath, PidPath, StatusPath: String;
  PowerShellPath, Parameters, PidValue, StatusValue, CudaArgument, ProgressDescription: String;
  PidText, StatusText: AnsiString;
  ResultCode: Integer;
  Attempt, WaitResult: Cardinal;
  ProcessId: Integer;
  ProcessHandle: THandle;
  ProcessFinished: Boolean;
  ProgressPage: TOutputMarqueeProgressWizardPage;
begin
  Result := '';
  ScriptPath := ExpandConstant('{tmp}\InstallSC2Python.ps1');
  PythonPath := ExpandConstant('{app}\Python');
  ArchivePath := ExpandConstant('{tmp}\python-3.14.4.zip');
  LogPath := ExpandConstant('{app}\PythonInstall.log');
  PidPath := ExpandConstant('{tmp}\SC2PythonInstall.pid');
  StatusPath := ExpandConstant('{tmp}\SC2PythonInstall.status');
  PowerShellPath := ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe');
  ProcessHandle := 0;
  ProcessFinished := False;

  if not ForceDirectories(PythonPath) then
  begin
    Result := 'Could not create the private Python installation folder: ' + PythonPath;
    Exit;
  end;
  DownloadPage.Clear;
  DownloadPage.Add('{#PythonArchiveUrl}', 'python-3.14.4.zip', '');
  DownloadPage.Show;
  try
    try
      DownloadPage.Download;
    except
      Result := 'Could not download the Python 3.14.4 runtime: ' + GetExceptionMessage;
      Exit;
    end;
  finally
    DownloadPage.Hide;
  end;

  if not SaveStringToFile(ScriptPath, InstallPythonScript, False) then
  begin
    Result := 'Could not prepare the Python installation script.';
    Exit;
  end;

  WizardForm.StatusLabel.Caption :=
    'Extracting Python and installing required modules. This may take a few minutes.';
  WizardForm.Update;

  CudaArgument := '0';
  ProgressDescription :=
    'Setup is starting the Python installer, extracting the runtime, and installing required modules. This may take a few minutes.';
  if WizardIsTaskSelected('cudatts') then
  begin
    CudaArgument := '1';
    ProgressDescription :=
      'Setup is starting the Python installer and installing Python, required modules, and CUDA/cuDNN support. This may take a few minutes.';
    WizardForm.StatusLabel.Caption :=
      'Installing Python modules and optional CUDA/cuDNN support. This may take several minutes.';
    WizardForm.Update;
  end;

  DeleteFile(PidPath);
  DeleteFile(StatusPath);
  Parameters := '-NoProfile -ExecutionPolicy Bypass -File "' + ScriptPath + '" "' +
    PythonPath + '" "' + ArchivePath + '" "' + LogPath + '" "' + PidPath + '" "' + StatusPath +
    '" "' + CudaArgument + '"';

  ProgressPage := CreateOutputMarqueeProgressPage(
    'Installing Python and modules',
    ProgressDescription);
  ProgressPage.Show;
  try
    if not Exec(PowerShellPath, Parameters, '', SW_HIDE, ewNoWait, ResultCode) then
    begin
      Result := 'Could not start the Python setup process: ' + SysErrorMessage(ResultCode);
      Exit;
    end;

    Attempt := 0;
    while (not FileExists(PidPath)) and (not FileExists(StatusPath)) and (Attempt < 3000) do
    begin
      ProgressPage.Animate;
      Sleep(100);
      Attempt := Attempt + 1;
    end;
    if not LoadStringFromFile(PidPath, PidText) then
    begin
      if FileExists(StatusPath) then
        Result := 'The Python setup process stopped before it could be monitored. Check the log at ' + LogPath + '.'
      else
        Result := 'The Python setup process did not start within 5 minutes. Check the log at ' + LogPath +
          ' and try again.';
      Exit;
    end;

    PidValue := PidText;
    ProcessId := StrToIntDef(Trim(PidValue), 0);
    if ProcessId = 0 then
    begin
      Result := 'The Python setup process returned an invalid process ID. Check the log at ' + LogPath + '.';
      Exit;
    end;

    if not FileExists(StatusPath) then
      ProcessHandle := OpenProcess($00100000, False, ProcessId);
    if (ProcessHandle = 0) and (not FileExists(StatusPath)) then
    begin
      Result := 'Could not monitor the Python setup process. Check the log at ' + LogPath + '.';
      Exit;
    end;

    while ProcessHandle <> 0 do
    begin
      WaitResult := WaitForSingleObject(ProcessHandle, 100);
      ProgressPage.Animate;
      if WaitResult = 0 then
      begin
        ProcessFinished := True;
        Break;
      end;
      if WaitResult <> 258 then
      begin
        Result := 'Could not monitor the Python setup process. Check the log at ' + LogPath + '.';
        Exit;
      end;
    end;

    if not LoadStringFromFile(StatusPath, StatusText) then
      Result := 'The Python setup process ended without reporting success. Check the log at ' + LogPath + '.'
    else
    begin
      StatusValue := StatusText;
      if StrToIntDef(Trim(StatusValue), 1) <> 0 then
        Result := 'Python or its modules could not be installed. Check the log at ' + LogPath +
          ' for details, then try again.';
    end;
  finally
    if ProcessHandle <> 0 then
      CloseHandle(ProcessHandle);
    ProgressPage.Hide;
    DeleteFile(ScriptPath);
    if ProcessFinished or FileExists(StatusPath) then
    begin
      DeleteFile(PidPath);
      DeleteFile(StatusPath);
    end;
  end;
end;
