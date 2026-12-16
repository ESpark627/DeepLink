; DeepLink深度连接 一键安装脚本 (Inno Setup 6)
; 编译: ISCC.exe installer\deeplink-setup.iss
#define MyAppName "DeepLink深度连接"
#define MyAppVersion "1.37"
#define MyAppPublisher "DeepLink"
#define MyAppExeName "DeepLink.exe"

[Setup]
AppId={{A5C7A1E0-9B3F-4C2D-8E11-2F7B6D9A4C0E}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\DeepLink
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=commandline dialog
OutputDir=..
OutputBaseFilename=DeepLink-Setup-1.37
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\assets\deeplink.ico
UninstallDisplayIcon={app}\DeepLink.exe
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
VersionInfoVersion=1.37.0
VersionInfoDescription=DeepLink深度连接 安装程序
VersionInfoProductName={#MyAppName}
CloseApplications=yes
RestartApplications=no
ShowLanguageDialog=yes
LanguageDetectionMethod=uilanguage
UsePreviousLanguage=no
UsePreviousAppDir=no
UsePreviousGroup=no

[Languages]
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"
Name: "chinesetraditional"; MessagesFile: "ChineseTraditional.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"
Name: "french"; MessagesFile: "compiler:Languages\French.isl"
Name: "german"; MessagesFile: "compiler:Languages\German.isl"
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[CustomMessages]
; User-visible installer text. Keep the keyboard and product names fixed so
; shortcuts, the firewall rule, and uninstall entries remain compatible.
chinesesimplified.TaskGroup=附加任务:
chinesesimplified.TaskDesktop=创建桌面快捷方式
chinesesimplified.TaskVBCable=同时安装 VB-CABLE 虚拟声卡(手机麦克风/混音功能必需，安装后需重启电脑生效)
chinesesimplified.TaskSensorHelper=安装可选的提权传感器助手（读取 CPU/主板风扇；登录时以管理员权限运行，只读取温度/风扇数据）
chinesesimplified.StatusDotNet=正在安装 .NET 8 桌面运行时...
chinesesimplified.StatusWebView2=正在安装 WebView2 运行时...
chinesesimplified.StatusVBCable=正在安装 VB-CABLE 虚拟声卡...
chinesesimplified.StatusFirewall=正在添加 Windows 防火墙规则...
chinesesimplified.RunApp=立即启动 DeepLink深度连接
chinesesimplified.MsgSensorHelperFailed=无法注册可选的传感器助手计划任务，错误码：
chinesesimplified.MsgLegacyCleanupFailed=无法清理旧版本，请先手动卸载旧版本后再安装。
chinesesimplified.MsgLegacyMigrateFailed=旧版本设置迁移失败，请检查 LocalAppData 下的旧数据目录，或手动将 config.json 复制到新数据目录。

chinesetraditional.TaskGroup=其他工作:
chinesetraditional.TaskDesktop=建立桌面捷徑
chinesetraditional.TaskVBCable=同時安裝 VB-CABLE 虛擬音效卡(手機麥克風/混音功能必需，安裝後需重新啟動電腦才能生效)
chinesetraditional.TaskSensorHelper=安裝可選的提權感測器助手（讀取 CPU/主機板風扇；登入時以系統管理員權限執行，僅讀取溫度/風扇資料）
chinesetraditional.StatusDotNet=正在安裝 .NET 8 桌面執行階段...
chinesetraditional.StatusWebView2=正在安裝 WebView2 執行階段...
chinesetraditional.StatusVBCable=正在安裝 VB-CABLE 虛擬音效卡...
chinesetraditional.StatusFirewall=正在新增 Windows 防火牆規則...
chinesetraditional.RunApp=立即啟動 DeepLink深度連接
chinesetraditional.MsgSensorHelperFailed=無法註冊可選的感測器助手排程工作，錯誤碼：
chinesetraditional.MsgLegacyCleanupFailed=無法清理舊版本，請先手動解除安裝舊版本後再安裝。
chinesetraditional.MsgLegacyMigrateFailed=舊版本設定遷移失敗，請檢查 LocalAppData 下的舊資料目錄，或手動將 config.json 複製到新資料目錄。

english.TaskGroup=Additional tasks:
english.TaskDesktop=Create a desktop shortcut
english.TaskVBCable=Also install the VB-CABLE virtual audio cable (required for phone microphone and mixing, restart Windows after installation)
english.TaskSensorHelper=Install the optional elevated sensor helper (reads CPU/motherboard fan speeds; runs at logon with administrator rights and only reads temperature/fan data)
english.StatusDotNet=Installing .NET 8 Desktop Runtime...
english.StatusWebView2=Installing WebView2 Runtime...
english.StatusVBCable=Installing the VB-CABLE virtual audio cable...
english.StatusFirewall=Adding Windows Firewall rule...
english.RunApp=Launch DeepLink now
english.MsgSensorHelperFailed=Could not register the optional sensor helper scheduled task. Error code:
english.MsgLegacyCleanupFailed=Could not remove the previous version. Please uninstall it manually before installing.
english.MsgLegacyMigrateFailed=Could not migrate the previous settings. Please check the old data directory under LocalAppData, or manually copy config.json to the new data directory.

japanese.TaskGroup=追加タスク:
japanese.TaskDesktop=デスクトップにショートカットを作成
japanese.TaskVBCable=VB-CABLE 仮想オーディオ ケーブルもインストール(スマートフォンのマイクとミックス機能に必要、インストール後に Windows を再起動してください)
japanese.TaskSensorHelper=オプションの管理者権限センサー ヘルパーをインストール (CPU/マザーボードのファン速度を読み取る。ログオン時に管理者権限で実行され、温度/ファン データのみを読み取る)
japanese.StatusDotNet=.NET 8 デスクトップ ランタイムをインストールしています...
japanese.StatusWebView2=WebView2 ランタイムをインストールしています...
japanese.StatusVBCable=VB-CABLE 仮想オーディオ ケーブルをインストールしています...
japanese.StatusFirewall=Windows ファイアウォールの規則を追加しています...
japanese.RunApp=DeepLink を今すぐ起動
japanese.MsgSensorHelperFailed=オプションのセンサー ヘルパーのスケジュール タスクを登録できませんでした。エラー コード:
japanese.MsgLegacyCleanupFailed=以前のバージョンを削除できませんでした。インストールする前に手動でアンインストールしてください。
japanese.MsgLegacyMigrateFailed=以前の設定を移行できませんでした。LocalAppData の旧データ フォルダーを確認するか、config.json を新しいデータ フォルダーへ手動でコピーしてください。

korean.TaskGroup=추가 작업:
korean.TaskDesktop=바탕 화면에 바로 가기 만들기
korean.TaskVBCable=VB-CABLE 가상 오디오 케이블도 설치(휴대폰 마이크 및 믹싱 기능에 필요, 설치 후 Windows를 다시 시작해야 함)
korean.TaskSensorHelper=선택적 관리자 권한 센서 도우미 설치 (CPU/마더보드 팬 속도를 읽고, 로그온 시 관리자 권한으로 실행되며 온도/팬 데이터만 읽음)
korean.StatusDotNet=.NET 8 데스크톱 런타임 설치 중...
korean.StatusWebView2=WebView2 런타임 설치 중...
korean.StatusVBCable=VB-CABLE 가상 오디오 케이블 설치 중...
korean.StatusFirewall=Windows 방화벽 규칙 추가 중...
korean.RunApp=지금 DeepLink 시작
korean.MsgSensorHelperFailed=선택적 센서 도우미 예약 작업을 등록하지 못했습니다. 오류 코드:
korean.MsgLegacyCleanupFailed=이전 버전을 제거하지 못했습니다. 설치하기 전에 수동으로 제거해 주세요.
korean.MsgLegacyMigrateFailed=이전 설정을 이전하지 못했습니다. LocalAppData의 이전 데이터 폴더를 확인하거나 config.json을 새 데이터 폴더로 수동 복사하세요.

spanish.TaskGroup=Tareas adicionales:
spanish.TaskDesktop=Crear un acceso directo en el escritorio
spanish.TaskVBCable=Instalar también el cable de audio virtual VB-CABLE (necesario para el micrófono del teléfono y la mezcla, reinicie Windows después de la instalación)
spanish.TaskSensorHelper=Instalar el asistente de sensores opcional con privilegios elevados (lee las velocidades de los ventiladores de CPU/placa base; se ejecuta al iniciar sesión con permisos de administrador y solo lee datos de temperatura/ventilador)
spanish.StatusDotNet=Instalando .NET 8 Desktop Runtime...
spanish.StatusWebView2=Instalando WebView2 Runtime...
spanish.StatusVBCable=Instalando el cable de audio virtual VB-CABLE...
spanish.StatusFirewall=Agregando regla de Windows Firewall...
spanish.RunApp=Iniciar DeepLink ahora
spanish.MsgSensorHelperFailed=No se pudo registrar la tarea programada del asistente de sensores opcional. Código de error:
spanish.MsgLegacyCleanupFailed=No se pudo eliminar la versión anterior. Desinstálela manualmente antes de instalar.
spanish.MsgLegacyMigrateFailed=No se pudo migrar la configuración anterior. Revise la carpeta de datos antigua en LocalAppData o copie manualmente config.json en la nueva carpeta de datos.

french.TaskGroup=Tâches supplémentaires :
french.TaskDesktop=Créer un raccourci sur le Bureau
french.TaskVBCable=Installer également le câble audio virtuel VB-CABLE (requis pour le microphone du téléphone et le mixage, redémarrez Windows après l'installation)
french.TaskSensorHelper=Installer l'assistant de capteurs facultatif avec élévation de privilèges (lit la vitesse des ventilateurs du processeur/de la carte mère ; s'exécute à l'ouverture de session avec des droits administrateur et ne lit que les données de température/ventilateur)
french.StatusDotNet=Installation de .NET 8 Desktop Runtime...
french.StatusWebView2=Installation de WebView2 Runtime...
french.StatusVBCable=Installation du câble audio virtuel VB-CABLE...
french.StatusFirewall=Ajout de la règle Windows Firewall...
french.RunApp=Lancer DeepLink maintenant
french.MsgSensorHelperFailed=Impossible d'enregistrer la tâche planifiée de l'assistant de capteurs facultatif. Code d'erreur :
french.MsgLegacyCleanupFailed=Impossible de supprimer la version précédente. Désinstallez-la manuellement avant l'installation.
french.MsgLegacyMigrateFailed=Impossible de migrer les paramètres précédents. Vérifiez l'ancien dossier de données sous LocalAppData ou copiez manuellement config.json dans le nouveau dossier de données.

german.TaskGroup=Zusätzliche Aufgaben:
german.TaskDesktop=Desktop-Verknüpfung erstellen
german.TaskVBCable=Auch das virtuelle Audiokabel VB-CABLE installieren (erforderlich für Handy-Mikrofon und Mischfunktion, Windows nach der Installation neu starten)
german.TaskSensorHelper=Optionalen Sensorhelfer mit erhöhten Rechten installieren (liest CPU-/Mainboard-Lüfterdrehzahlen; wird bei der Anmeldung mit Administratorrechten ausgeführt und liest nur Temperatur-/Lüfterdaten)
german.StatusDotNet=.NET 8 Desktop Runtime wird installiert...
german.StatusWebView2=WebView2 Runtime wird installiert...
german.StatusVBCable=Virtuelles Audiokabel VB-CABLE wird installiert...
german.StatusFirewall=Windows-Firewall-Regel wird hinzugefügt...
german.RunApp=DeepLink jetzt starten
german.MsgSensorHelperFailed=Die geplante Aufgabe für den optionalen Sensorhelfer konnte nicht registriert werden. Fehlercode:
german.MsgLegacyCleanupFailed=Die vorherige Version konnte nicht entfernt werden. Bitte deinstallieren Sie sie vor der Installation manuell.
german.MsgLegacyMigrateFailed=Die Einstellungen der vorherigen Version konnten nicht migriert werden. Prüfen Sie den alten Datenordner unter LocalAppData oder kopieren Sie config.json manuell in den neuen Datenordner.

russian.TaskGroup=Дополнительные задачи:
russian.TaskDesktop=Создать ярлык на рабочем столе
russian.TaskVBCable=Также установить виртуальный аудиокабель VB-CABLE (нужен для микрофона телефона и микширования, после установки перезагрузите Windows)
russian.TaskSensorHelper=Установить дополнительный помощник датчиков с повышенными правами (считывает скорость вентиляторов ЦП/материнской платы; запускается при входе с правами администратора и читает только данные температуры/вентиляторов)
russian.StatusDotNet=Установка .NET 8 Desktop Runtime...
russian.StatusWebView2=Установка WebView2 Runtime...
russian.StatusVBCable=Установка виртуального аудиокабеля VB-CABLE...
russian.StatusFirewall=Добавление правила брандмауэра Windows...
russian.RunApp=Запустить DeepLink сейчас
russian.MsgSensorHelperFailed=Не удалось зарегистрировать запланированную задачу дополнительного помощника датчиков. Код ошибки:
russian.MsgLegacyCleanupFailed=Не удалось удалить предыдущую версию. Удалите её вручную перед установкой.
russian.MsgLegacyMigrateFailed=Не удалось перенести предыдущие параметры. Проверьте старую папку данных в LocalAppData или вручную скопируйте config.json в новую папку данных.

[Tasks]
Name: "desktopicon"; Description: "{cm:TaskDesktop}"; GroupDescription: "{cm:TaskGroup}"; Flags: checkedonce
Name: "vbcable"; Description: "{cm:TaskVBCable}"; GroupDescription: "{cm:TaskGroup}"; Flags: unchecked
Name: "sensorhelper"; Description: "{cm:TaskSensorHelper}"; GroupDescription: "{cm:TaskGroup}"; Flags: checkedonce; Check: IsSensorHelperAllowed

[Files]
Source: "..\dist\DeepLink\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion createallsubdirs
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README-新手指南.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSING.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\scripts\vendor\vb-cable\*"; DestDir: "{app}\vendor\vb-cable"; Flags: recursesubdirs
Source: "prereq\windowsdesktop-runtime-8.0.19-win-x64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall; Check: not IsDotNet8Desktop
Source: "prereq\MicrosoftEdgeWebview2Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall; Check: not IsWebView2

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{tmp}\windowsdesktop-runtime-8.0.19-win-x64.exe"; Parameters: "/install /quiet /norestart"; StatusMsg: "{cm:StatusDotNet}"; Check: not IsDotNet8Desktop
Filename: "{tmp}\MicrosoftEdgeWebview2Setup.exe"; Parameters: "/install /silent"; StatusMsg: "{cm:StatusWebView2}"; Check: not IsWebView2
Filename: "netsh.exe"; Parameters: "advfirewall firewall add rule name=""DeepLink深度连接"" dir=in action=allow program=""{app}\DeepLink.exe"" enable=yes profile=any"; Flags: runhidden; StatusMsg: "{cm:StatusFirewall}"
Filename: "{app}\vendor\vb-cable\VBCABLE_Setup_x64.exe"; Parameters: "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART"; StatusMsg: "{cm:StatusVBCable}"; Tasks: vbcable
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:RunApp}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "taskkill.exe"; Parameters: "/IM DeepLink.exe /F"; Flags: runhidden; RunOnceId: "KillApp"
Filename: "netsh.exe"; Parameters: "advfirewall firewall delete rule name=""DeepLink深度连接"""; Flags: runhidden; RunOnceId: "DelFirewall"
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""DeepLink Sensor Helper"" /F"; Flags: runhidden; RunOnceId: "DelSensorHelper"

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
const
  MaxInstances = 16;

var
  LegacyBase: String;
  LegacyUninstaller: String;
  LegacyDetected: Boolean;

function CommandPath(const S: String): String;
var
  T: String;
  P: Integer;
begin
  T := Trim(S);
  if (Length(T) > 0) and (T[1] = '"') then
  begin
    P := Pos('"', Copy(T, 2, Length(T)));
    if P > 0 then
      Result := Copy(T, 2, P - 1)
    else
      Result := Copy(T, 2, Length(T));
  end
  else
    Result := T;
end;

function IconBaseName(const S: String): String;
var
  T: String;
  P: Integer;
begin
  T := Trim(S);
  if (Length(T) > 0) and (T[1] = '"') then
  begin
    P := Pos('"', Copy(T, 2, Length(T)));
    if P > 0 then
      T := Copy(T, 2, P - 1)
    else
      T := Copy(T, 2, Length(T));
  end
  else
  begin
    P := Pos(',', T);
    if P > 0 then
      T := Copy(T, 1, P - 1);
  end;
  Result := ChangeFileExt(ExtractFileName(T), '');
end;

procedure QueryLegacyAt(RootKey: Integer);
var
  Uninstaller, DisplayIcon: String;
begin
  if LegacyBase <> '' then
    Exit;
  if not RegQueryStringValue(RootKey,
    'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{A5C7A1E0-9B3F-4C2D-8E11-2F7B6D9A4C0E}_is1',
    'UninstallString', Uninstaller) then
    Exit;
  LegacyDetected := True;
  LegacyUninstaller := CommandPath(Uninstaller);
  DisplayIcon := '';
  RegQueryStringValue(RootKey,
    'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{A5C7A1E0-9B3F-4C2D-8E11-2F7B6D9A4C0E}_is1',
    'DisplayIcon', DisplayIcon);
  LegacyBase := IconBaseName(DisplayIcon);
  if (LegacyBase = '') or not FileExists(LegacyUninstaller) then
  begin
    LegacyBase := '';
    LegacyUninstaller := '';
  end;
end;

procedure DetectLegacyInstall();
begin
  LegacyBase := '';
  LegacyUninstaller := '';
  LegacyDetected := False;
  if IsWin64 then
    QueryLegacyAt(HKLM64)
  else
    QueryLegacyAt(HKLM);
  if LegacyBase = '' then
    QueryLegacyAt(HKCU);
end;

function MigrateLegacyData(): Boolean;
var
  I: Integer;
  OldDir, NewDir, OldCfg, NewCfg, Marker: String;
  OldCert, NewCert, OldKey, NewKey, OldMeta, NewMeta: String;
begin
  Result := True;
  if (LegacyBase = '') or SameText(LegacyBase, 'DeepLink') then
    Exit;
  for I := 1 to MaxInstances do
  begin
    OldDir := ExpandConstant('{localappdata}') + '\' + LegacyBase;
    NewDir := ExpandConstant('{localappdata}') + '\DeepLink';
    if I > 1 then
    begin
      OldDir := OldDir + '-' + IntToStr(I);
      NewDir := NewDir + '-' + IntToStr(I);
    end;
    if not DirExists(OldDir) then
      Continue;
    OldCfg := OldDir + '\config.json';
    NewCfg := NewDir + '\config.json';
    if FileExists(OldCfg) and not FileExists(NewCfg) then
    begin
      if not ForceDirectories(NewDir) then
      begin
        Result := False;
        Continue;
      end;
      if not FileCopy(OldCfg, NewCfg, False) then
      begin
        Result := False;
        Continue;
      end;
      Marker := NewDir + '\legacy-import.txt';
      if not SaveStringToFile(Marker, LegacyBase, False) then
      begin
        DeleteFile(NewCfg);
        Result := False;
        Continue;
      end;
    end;
    { 自签证书也一起迁移，避免手机升级后需要重新接受一张新证书。 }
    OldCert := OldDir + '\cert\' + LegacyBase + '.crt';
    NewCert := NewDir + '\cert\deeplink.crt';
    OldKey := OldDir + '\cert\' + LegacyBase + '.key';
    NewKey := NewDir + '\cert\deeplink.key';
    if FileExists(OldCert) and FileExists(OldKey) then
    begin
      if ForceDirectories(NewDir + '\cert') then
      begin
        if not FileExists(NewCert) then
          FileCopy(OldCert, NewCert, False);
        if not FileExists(NewKey) then
          FileCopy(OldKey, NewKey, False);
        OldMeta := OldDir + '\cert\san.json';
        NewMeta := NewDir + '\cert\san.json';
        if FileExists(OldMeta) and not FileExists(NewMeta) then
          FileCopy(OldMeta, NewMeta, False);
      end;
    end;
    DelTree(OldDir, True, True, True);
  end;
end;

procedure MigrateLegacyRunEntries();
var
  I: Integer;
  OldName, NewName, OldValue, NewValue: String;
begin
  if (LegacyBase = '') or SameText(LegacyBase, 'DeepLink') then
    Exit;
  for I := 1 to MaxInstances do
  begin
    OldName := LegacyBase;
    if I > 1 then
      OldName := LegacyBase + '-' + IntToStr(I);
    if not RegQueryStringValue(HKCU,
      'Software\Microsoft\Windows\CurrentVersion\Run', OldName, OldValue) then
      Continue;
    NewName := 'DeepLink';
    if I > 1 then
      NewName := 'DeepLink-' + IntToStr(I);
    NewValue := '"' + ExpandConstant('{app}\DeepLink.exe') + '"';
    if I > 1 then
      NewValue := NewValue + ' --instance ' + IntToStr(I);
    RegWriteStringValue(HKCU,
      'Software\Microsoft\Windows\CurrentVersion\Run', NewName, NewValue);
    if not SameText(OldName, NewName) then
      RegDeleteValue(HKCU,
        'Software\Microsoft\Windows\CurrentVersion\Run', OldName);
  end;
end;

procedure RemoveLegacySensorTask();
var
  Code: Integer;
begin
  if (LegacyBase = '') or SameText(LegacyBase, 'DeepLink') then
    Exit;
  Exec(ExpandConstant('{sys}\schtasks.exe'),
    '/Delete /TN "' + LegacyBase + ' Sensor Helper" /F', '', SW_HIDE,
    ewWaitUntilTerminated, Code);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Result := '';
  DetectLegacyInstall();
  if LegacyDetected and (LegacyBase = '') then
  begin
    Result := CustomMessage('MsgLegacyCleanupFailed');
    Exit;
  end;
  { 覆盖安装前先关掉正在运行的新旧 DeepLink 实例，避免文件被占用 }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/IM DeepLink.exe /F', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  if (LegacyBase <> '') and not SameText(LegacyBase, 'DeepLink') then
  begin
    Exec(ExpandConstant('{sys}\taskkill.exe'),
      '/IM ' + LegacyBase + '.exe /F', '', SW_HIDE,
      ewWaitUntilTerminated, ResultCode);
    if not FileExists(LegacyUninstaller) then
    begin
      Result := CustomMessage('MsgLegacyCleanupFailed');
      Exit;
    end;
    if not Exec(LegacyUninstaller,
      '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '', SW_HIDE,
      ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then
    begin
      Result := CustomMessage('MsgLegacyCleanupFailed');
      Exit;
    end;
  end;
end;

function IsDotNet8Desktop(): Boolean;
begin
  Result := RegKeyExists(HKLM, 'SOFTWARE\dotnet\Setup\InstalledVersions\x64\sharedfx\Microsoft.WindowsDesktop.App\8.0.0') or
            FileExists(ExpandConstant('{pf}') + '\dotnet\shared\Microsoft.WindowsDesktop.App\8.0.0\WindowsDesktop.dll') or
            FileExists(ExpandConstant('{pf}') + '\dotnet\shared\Microsoft.WindowsDesktop.App\8.0.19\WindowsDesktop.dll');
end;

function IsWebView2(): Boolean;
begin
  Result := RegKeyExists(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}') or
            RegKeyExists(HKCU, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}');
end;

function SensorHelperTaskName(): String;
begin
  Result := 'DeepLink Sensor Helper';
end;

function IsSensorHelperAllowed(): Boolean;
var
  AppDir, PfDir: String;
begin
  { 助手会以最高权限登录启动，必须使用管理员安装模式且可执行文件
    位于 Program Files，避免从普通用户可写的目录启动提权任务。 }
  Result := False;
  if not IsAdminInstallMode() then
    Exit;
  AppDir := Lowercase(ExpandConstant('{app}'));
  PfDir := Lowercase(ExpandConstant('{commonpf}'));
  if Copy(AppDir, Length(AppDir), 1) <> '\' then
    AppDir := AppDir + '\';
  if Copy(PfDir, Length(PfDir), 1) <> '\' then
    PfDir := PfDir + '\';
  Result := Copy(AppDir, 1, Length(PfDir)) = PfDir;
end;

function CreateSensorHelperTask(var ErrorCode: Integer): Boolean;
var
  Params: String;
  Code: Integer;
begin
  Params := '/Create /TN "' + SensorHelperTaskName + '" /TR "\"' +
    ExpandConstant('{app}\DeepLink.exe') + '\" --sensor-helper" ' +
    '/SC ONLOGON /RL HIGHEST /F';
  Result := Exec(ExpandConstant('{sys}\schtasks.exe'), Params, '', SW_HIDE,
    ewWaitUntilTerminated, Code) and (Code = 0);
  ErrorCode := Code;
  if Result then
    Exec(ExpandConstant('{sys}\schtasks.exe'),
      '/Run /TN "' + SensorHelperTaskName + '"', '', SW_HIDE,
      ewWaitUntilTerminated, Code);
end;

procedure DeleteSensorHelperTask();
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\schtasks.exe'),
    '/Delete /TN "' + SensorHelperTaskName + '" /F', '', SW_HIDE,
    ewWaitUntilTerminated, Code);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
  Migrated: Boolean;
begin
  if CurStep = ssPostInstall then
  begin
    Migrated := MigrateLegacyData();
    MigrateLegacyRunEntries();
    RemoveLegacySensorTask();
    if not Migrated then
      MsgBox(CustomMessage('MsgLegacyMigrateFailed'), mbError, MB_OK);
    if WizardIsTaskSelected('sensorhelper') and IsSensorHelperAllowed() then
    begin
      if not CreateSensorHelperTask(Code) then
        MsgBox(CustomMessage('MsgSensorHelperFailed') + ' ' + IntToStr(Code),
          mbError, MB_OK);
    end
    else
      DeleteSensorHelperTask();
  end;
end;
