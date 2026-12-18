# DeepLink深度连接 · 更新日志

> 版本规则：每个迭代版本号 +0.01，从 1.03 起顺位。
> 本文件只随项目/源码更新，不打进安装包。

## 1.44

- **旧浏览器页监控全屏。** `web/legacy.html`/`legacy.css`/`legacy.js` 增加监控卡片「全屏」按钮：整屏覆盖监控（`#mon-card.full` 固定定位铺满视口，`.card` 的外边距在 full 状态清除），按钮文案在多语言下切换为「退出全屏」；按 Esc 或再次点按钮退出；进入全黑模式时先退出全屏。支持退出后恢复卡片/滚动状态与旋屏 resize。
- **旧页连接回退 HTTPS 轮询。** 旧页在 `WebSocket` 构造抛错/不可用，或 WebSocket 9 秒内未收到 welcome 时，自动切到纯 HTTPS 轮询（`/api/device/register`、`/api/device/poll`、`/api/device/leave`），保留配对码/会话与监控/FPS，避免自签证书下旧 Safari 的 WSS 直接停在“无法连接”。轮询模式下同样可开启外放。`onKicked`/会话失效/手动重连/关闭均在退出轮询前发送 leave（页面卸载用同步 XHR）。
- **4s/旧 iOS 外放改用 `<audio>` MP3 实时流。** 不再使用旧 iOS 6 不支持/不稳定的 Web Audio AudioContext、ScriptProcessor/`createJavaScriptNode`；旧页外放播放 `/api/audio/stream` 的 MP3 实时流（服务端 LAME 编码，20ms 帧节奏，无采集时补静音保持播放）；HTTPS 页面自动改用 HTTP 端口并使用每设备临时 `audioToken`（旧 iOS CoreMedia 不信任自签证书临时例外），轮询/WS 模式都可用。`/api/audio/stream` 对 token 鉴权，仍受主服务配对门禁保护。
- **电脑端监控设置跟随控制对象。** `POST /api/settings` 在写入全局监控默认值的同时，只把本次请求实际改动的监控/FPS 字段写入当前主控设备的方案（无方案时创建，最多 5 台），并把该对象的方案实时下发给设备；切换控制对象后后续改动跟随新对象。手机端/旧页保存方案时同时刷新电脑端“已记忆设备”列表。`device_profile_version` 仍只迁移一次监控字段。
- **旧页方案与设置。** 旧页保存的监控方案同样通过 `/api/device-profile` 持久化，电脑端修改后旧页会收到 `settings`/`cfg` 更新；旧页 `state` 包括 `transport`、`polling`、`monitor.full` 等调试信息。
- **测试/验证：** `tests/web_143_test.py` **96 PASS / 0 FAIL**（含每设备方案、PC 监控设置写入当前控制对象并跟随、方案上限/删除/归属限制）；`tests/legacy_page_test.py` **125 PASS / 0 FAIL**；`tests/legacy_oldios_test.py` **12 PASS / 0 FAIL**（WS 构造失败回退轮询、welcome 9 秒超时回退、轮询/WS `<audio>` MP3 实时流、监控全屏/Esc/黑屏优先级、HTTPS 页音频 URL 走 HTTP 端口并携带 token、PC 设置写入主控方案且只改本次字段）；`tests/server_143_test.py` PASS 11/0、`tests/device_profiles_test.py` 49 项 OK、`tests/server_140_test.py` PASS 43/0；`tests/js_check.py`（app.js/legacy.js/gate.js）OK、`tests/legacy_i18n_check.py` i18n errors 0 / ES5 errors 0 / used keys 141、`compileall` 通过。真实 4s/5c 真机仍未逐项实测，均以 Edge 模拟旧浏览器验证（现代 Edge 对 HTTPS 页内 HTTP 音频按混合内容拦截，属测试环境限制；目标旧 iOS 允许被动混合内容，仍需真机确认）。
- **1.44 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 9,686,678 字节，2026-12-18 17:11:24，SHA256 `ADEE262A57BD5DD052389256CFC6934875D1B1CD59F690442897D8742A3BFD6D`；`dist\DeepLink\DeepLink.sys` 不存在）。冻结烟测（隔离数据目录 `.test-frozen-144`，`--no-window --multi --port 8897`）：`/api/state?light=1` 返回 `server.version=1.44`、`port=8897`、`pairing=True`、`status=None`；`/legacy.html` 17,339B、`/legacy.js` 104,279B、`/legacy.css` 22,640B、`/legacy-i18n.js` 59,353B、`/gate.js` 1,510B、`/i18n-data.js` 236,170B 均 200；测试进程已终止、隔离目录已删除。ISCC 编译 `DeepLink-Setup-1.44.exe` 成功（112,135,631 字节，2026-12-18 17:13:00，ProductVersion 1.44、FileVersion 1.44.0，SHA256 `E2C685AFC9C3BD3523C7A91A77FC01A4D4B17CEE10E220F18A04246E463DEF11`；读取 9 种语言、打包两份 README、legacy 页面与 PresentMon，无 `DeepLink.sys`）。源码包 `DeepLink-1.44-source.zip` 含新增 `tests/legacy_oldios_test.py` 与 `tests/monitor_target_test.py`（不含预编译第三方库与 VB-CABLE 驱动）。
- **版本号 1.44。**

## 1.47（本次）

- **修复 1659 等轮询旧页外放延迟过大（几秒才出声 / 调 80ms 仍像 500ms）。** 服务端 `/api/audio/pcm` 不再为每次请求等 0.48 秒凑帧，也不再用 0.8 秒首次预缓冲：首次只等 80ms（4 帧）就返回最新帧，之后有 1 帧就立即返回（最多 8 帧）；网络卡顿积压超过 6 帧时直接丢弃旧帧，只发最新 3 帧，避免延迟越滚越大。旧页 ScriptProcessor 优先用 1024（约 23ms），成功拉流后立即发下一次请求（失败才等 100ms），并按设置 `speakerLatencyMs` 限制本地排队（默认 80ms + 2 帧余量，最大 20 帧），积压时丢弃最旧块。1.47 安装包已重新构建；1.46 的监控轮询循环修复和 PCM 连续性修复保留。
- **验证：** `tests/js_check.py web/legacy.js`、`python -m compileall -q server` 通过；按用户要求不再跑虚拟浏览器模拟，直接真机验证。生产构建成功：`dist\DeepLink\DeepLink.exe` 9,689,842 字节，SHA256 `8A8DCE50028A9A138B6E14DE736A78ECEED6DBA126AAA87830816DD9BF876ABF`；`DeepLink-Setup-1.47.exe` 112,147,047 字节，2026-12-18 18:44:40，ProductVersion 1.47、FileVersion 1.47.0，SHA256 `6DF4EA181AFE4A27889916D59C70D32349BD35B52BDE697CD1490318C1FD5882`；冻结包 `legacy.js` 版本 1.47，`DeepLink.sys` 不存在。
- **版本号 1.47。**

## 1.46（上一版）

- **修复 5c 等轮询旧页“永远等待电脑数据”、电脑改字号无效。** 根因是旧页注册/配对成功后 `welcome` 已将 `welcomed` 置真，原 `startPolling()` 只在 `!welcomed` 时才调用一次 `pollTick()`，导致轮询循环从未启动：设备随后约 20 秒轮询超时，收不到电脑状态和设置。现无论 welcome 是否已处理都会启动 `pollTimer` 轮询循环；轮询拿到服务端合并后的有效设置后清除旧页方案快照，避免本机旧方案覆盖电脑端刚改的字号/颜色；轮询末尾保证继续调度下一次轮询。
- **修复 1659 等轮询旧页外放严重卡顿。** 服务端 `/api/audio/pcm` 改为基于 `FrameBroadcaster` 的 300 帧历史缓冲：首次请求预缓冲 40 帧（0.8 秒），后续按 `after` 帧序号每次取 24 帧（0.48 秒）并返回 `X-Audio-Seq`，不再因每次请求间隙丢帧；旧页记录序号、连续补发 PCM，解决持续欠载断续。
- **验证：** `tests/js_check.py web/legacy.js`、`python -m compileall -q server` 通过；按用户要求不再跑虚拟浏览器模拟，直接真机验证。生产构建：PyInstaller 成功（`dist\DeepLink\DeepLink.exe` 9,689,851 字节，SHA256 `8ACD7C285D6EE4F589DEFBCD41DA4874CF92396BEDE3C239F1DDBA61EB528397`；`DeepLink.sys` 不存在），ISCC 成功（`DeepLink-Setup-1.46.exe` 112,149,890 字节，2026-12-18 18:32:37，ProductVersion 1.46、FileVersion 1.46.0，SHA256 `0BB671081A6A9B40E4D9ECBB03F884D9799F10C1AE84FBE01BA4FD83C87D21C1`）；冻结包 `legacy.js` 111,813 字节、版本 1.46。
- **版本号 1.46。**

## 1.45（上一版）

- **旧页外放改用 Web Audio PCM。** `web/legacy.js` 不再依赖 `<audio>` 和 HTTP MP3 混合内容：正常 WebSocket 页面通过 WS 接收服务端 binary PCM，轮询页面通过同源 `/api/audio/pcm?token=` 拉取 PCM；在用户点击/触摸手势内用 1-sample BufferSource 解锁 iOS 6 Web Audio，再创建 ScriptProcessor（兼容 `createJavaScriptNode`）并重采样到设备采样率，支持音量调节、队列上限、欠载统计。修复 4s（6C67）开外放没声音、5c（1659）无法外放的问题。
- **5c 轮询模式与电脑端控制修复。** `/api/device/toggle` 允许 legacy 设备切换外放（仅拒绝麦克风/摄像头）；legacy 注册后立即准备状态快照，轮询时按需刷新并下发 status，5c 监控不再长期停在“等待电脑数据”。HC 页面外放 Pcm 仍使用每设备临时 token（`/api/audio/pcm` 免 cookie 校验），连接断开后自动释放音频采集客户端计数。
- **手机麦克风自动避开 Steam Streaming Microphone。** 服务端 `_init_mic_target()` 检测到旧配置的 `mic_target` 指向 Steam Streaming Microphone/非 VB-CABLE 输出、而系统存在 CABLE Input (VB-Audio Virtual Cable) 时，会自动切换到 CABLE Input 并写回配置并在日志告警。聊天/会议软件仍应选择 `CABLE Output (VB-Audio Virtual Cable)` 作为输入设备。
- **验证：** `tests/legacy_page_test.py` **124 PASS / 0 FAIL**、`tests/legacy_oldios_test.py` **12 PASS / 0 FAIL**（WS/poll 模式 Web Audio PCM、`/api/audio/pcm` token、全屏/Esc/黑屏优先级、PC 设置写入主控设备方案且保留其它自定义字段、PC 监测方案列表刷新）。真实 4s/5c 真机声音与连接待现场安装后确认；真实 21A1 麦克风已在运行中的 1.44 上通过 `/api/audio/select` 切到 `out-24`（CABLE Input），电平从 0.009 升至 0.094，待 Windows 侧录音验证。
- **1.45 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 9,689,156 字节，SHA256 `0D1BD80AF723C9C228EC1D04E8E6CDBC93DA061021A43F1264B9F45293726CAD`；`dist\DeepLink\DeepLink.sys` 不存在；`_internal\web\legacy.js` 110,638 字节，版本 1.45）。ISCC 编译 `DeepLink-Setup-1.45.exe` 成功（112,143,340 字节，2026-12-18 18:13:46，SHA256 `19C810DAE998672C1F0E7D387C4C7B6261EEDC31FCF3516D30CE86B3E0FB26EE`）。
- **版本号 1.45。**

## 1.43（上一版）

- **游戏 FPS 监控（PresentMon）。** 新增 `server/fps_collector.py`，随包内置 Intel PresentMon 2.6.1 控制台版（ETW 只读呈现事件，不注入/不 Hook 游戏、不装驱动、不常驻新服务）；只对前台全屏/无边框全屏或面积接近铺满的游戏窗口（以及 `DEEPLINK_FPS_GAME_PROCESSES` 白名单中的窗口化游戏）临时启动，普通最大化窗口不会触发；游戏切走约 10 秒或退出后停止并清理 `DeepLinkFPS` 会话，跨进程互斥避免助手与状态子进程同时采集。状态 schema 增加 `fps: {state, fps, game, source, detail}`，支持 `no_game / probing / running / blocked / error`，状态采集失败不影响其他指标。内置 PresentMon 2.6.1 x64 位于 `vendor/presentmon/`，随 PyInstaller 打进 `_internal/vendor/presentmon`；`DEEPLINK_FPS_DISABLE`、`DEEPLINK_PRESENTMON_PATH`、`DEEPLINK_FPS_HOLD_SECONDS`、`DEEPLINK_FPS_GAME_PROCESSES` 可覆盖行为。
- **监控面板可显示游戏帧率与“酷词”。** 监控字段新增 `fps`（默认勾选；旧配置加载时也会补上）；`fps_style` 支持 `auto / cruise / space / short / standby / custom`。有帧率时显示 `xx.x FPS`；没有游戏、探测中、被权限/反作弊拦截、组件缺失时分别显示对应酷词，**不显示 `--`**。`auto`/`standby` 固定使用英文 `STANDBY / PROBING / SHIELDED`（中文系统也不翻译，满足“中文系统也显示 standby”），`cruise`（巡航）、`space`（深空）、`short`（极简）的待机/探测/拦截文案按 9 种界面语言本地化；`custom` 的自定义词原样保存不翻译，可分别开启“无游戏/探测中/被拦截/有游戏暂无读数”四类自定义词。FPS 字段同时出现在 PC 状态卡、手机/平板监控面板、息屏显示和设备个性化方案中。
- **浏览器能力门禁 + 独立纯 ES5 旧浏览器页。** 新增 `web/gate.js`（ES5）在页面加载时检测 JS/CSS 能力与 `RTCPeerConnection`：不满足的浏览器（如老 iPhone Safari）自动跳到新的 `web/legacy.html` + `legacy.js` + `legacy.css`，`?legacy=0` 可跳过门禁、`?legacy=1` 可强制进入旧页。旧页不使用现代语法，支持配对、设备列表、状态/监控（含 FPS 与酷词）、手机当电脑音箱（通过同源 `/ws` 的 PCM 外放）、全黑模式、静音循环视频防睡眠兜底、9 种语言和本机监控方案；麦克风/摄像头强制关闭。现代页在旧浏览器上不再执行 WebRTC/现代模块。
- **每台设备的监控方案记忆（最多 5 台）。** 新增 `server/device_profiles.py` 与 `/api/device-profile` GET/POST、`/api/device-profiles` GET、`/api/device-profiles/delete` POST：每个 `clientId` 保存一份 16 项监控/FPS 设置的个性化方案，单独存入配置的 `device_profiles`（不进入全局 `as_dict()`、不广播给其他设备），电脑/手机都可查看数量、删除自己的方案，满 5 台后拒绝第 6 台新建并返回明确提示，仍可正常连接使用全局默认；电脑端「界面与监控」显示已记录 N/5 台并可查看/删除，手机/平板端修改监控设置会保存到本机方案并在重连时自动恢复。含归属校验（loopback/配对会话绑定 `clientId`）和旧配置迁移。
- **低内存与低安装改动。** FPS 采集复用现有提权传感器助手或状态采集子进程，不额外常驻服务；旧浏览器页不加载现代 `i18n.js`/媒体模块，`legacy.js` 仅 100KB 级纯 ES5；PresentMon 仅约 1MB，随现有安装包分发，不增加安装步骤。状态子进程/助手在无游戏时不运行 PresentMon。
- **文档。** README、新手指南补充 FPS 用途/权限/环境变量/酷词行为、旧页能力与限制、每设备 5 台方案、中文系统下 STANDBY 等说明；新增 `vendor/presentmon/README-Deeplink.md`。
- **验证：** 单元/服务端测试全部通过：`device_profiles_test.py` 49、`fps_collector_test.py` 87、`server_143_test.py` PASS 11/0、`status_worker_test.py` PASS 21/0、`sensor_helper_full_test.py` PASS 25/0、`audio_hotplug_test.py` 20、`server_140_test.py` PASS 43/0、`pcm_audio_test.py` PASS 26/0；`tests/js_check.py web/app.js`、`web/legacy.js`、`web/gate.js` 通过；`legacy_i18n_check.py` 通过（9 种语言 × 全量文案无缺失）、`compileall` 通过。浏览器回归：`web_143_test.py` **96 PASS / 0 FAIL**（FPS 状态/酷词、中文系统 STANDBY、门禁跳转、旧页能力、设备方案独立持久/满 5 拒 6/删除、LAN 归属 403、手机端方案状态与满员提示、保存并发不覆盖）、`legacy_page_test.py` **120 PASS / 0 FAIL**（纯 ES5 旧页配对/监控/外放/全黑/防睡眠/9 语言模拟旧浏览器）；`web_battery_test.py` 13/0、`web_audio_test.py` 29/0 等 1.42/1.41 回归保持通过。冻结包隔离烟测：`DeepLink.exe` 9,682,701 字节，`--no-window --multi --port 8911` 的 `/api/state?light=1` 返回 `server.version=1.43`、`port=8911`、`monitorFields=...fps`、`fpsStyle=auto`；`/i18n-data.js` 235,204 字节，`/legacy.html`、`/legacy.js`、`/legacy.css`、`/legacy-i18n.js`、`/gate.js` 均 200，`/api/device-profile?clientId=smoke-143` 返回 `count=0,max=5`；隔离测试已退出。真实 iPhone 4s/5c（iOS 6.1/10.3）和真实游戏 PresentMon/ETW 采集未逐项实测，旧页以 Edge 模拟旧能力验证。
- **1.43 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 9,682,701 字节，2026-12-18 15:38:16，SHA256 `AD0090534D5926A66530BABF67DB07CD330C886E34505D1CFB32875EAD527AB7`；`dist\DeepLink\DeepLink.sys` 不存在；`_internal\web` 含 `legacy.html/js/css/legacy-i18n.js/gate.js`，`_internal\vendor\presentmon` 含 PresentMon 2.6.1 x64 原文件）；ISCC 编译 `DeepLink-Setup-1.43.exe` 成功（112,133,415 字节，2026-12-18 15:43:44，ProductVersion 1.43、FileVersion 1.43.0，SHA256 `81A56CB3ED718AC63D0F65BF5D0A88C634C51EB06EB11CF001438BBF82BCC1B7`；打包 9 种语言、两份 README、PresentMon、legacy 页面与 media，无 `DeepLink.sys`）。源码包 `DeepLink-1.43-source.zip` 含新测试、legacy 文件与 PresentMon（不含预编译第三方库；最终大小与校验值见交付信息）。
- **版本号 1.43。**

## 1.42（上一版）

- **手机电量显示与来源可选。** 高级设置/监控自定义新增「监控面板电量来源」：`手机`（默认）显示手机/平板上报的电池百分比与充电状态，`电脑` 显示 Windows 主机电量（台式机或无电池设备显示“未检测到电池”/「—」），并同步影响手机监控面板与电脑状态卡的顶部电量条。手机电量变化时服务端会广播设备更新，电脑状态卡无需刷新即可实时刷新；旧浏览器 legacy 概览仍能显示手机电量。新增 `monitor_battery_source`（phone/pc）设置、`monitorBatterySource` 广播与 9 种语言文案。
- **修复本机试听无声/误判显示器音频。** 只有 `HDMI`、`Display Audio` 以及 AMD/NVIDIA/ATI 的 `High Definition Audio` 端点会被视为显示器音频；`High Definition Audio` 不再一概归为显示器，避免 Realtek 等主板声卡被误判。试听只选中显示器音频或虚拟声卡且无可用监听输出时，`/api/audio` 返回明确的 `monitorWarning` 并在试听卡提示更换输出设备。
- **修复本机试听反复欠载。** PCM 主链路的欠载重预缓冲不再用于本机试听播放器（`AudioPlayer(..., reprime_on_underrun=False)`），避免 Wi-Fi/调度抖动触发重新预缓冲造成试听断续；主播放链路的重预缓冲修复保留。
- **验证：** 单元测试 `tests\server_140_test.py` PASS 43/0（含电量来源默认/校验/广播、显示器音频判定）、`tests\audio_hotplug_test.py` 20/0（含试听欠载与主链路重预缓冲）；浏览器回归 `web_battery_test.py` 13/0（手机电量显示、来源切换手机/电脑、电脑无电池提示、实时刷新）、`web_audio_test.py` 29/0（PCM 双向、电平、设置同步、无 RTC）；`tests/js_check.py web/app.js`、i18n 405 条 × 9 种语言检查、`compileall` 通过；`web_mobile_status_test.py`、`web_pc_status_test.py` 等 1.41 回归用例保持通过。
- **1.42 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 9,621,452 字节，2026-12-18 09:54:21，SHA256 `7FEF8DFFE6AFBE5AB1313E520EFEC1F6A9DFB63B922214E8326A56DE071D9DE8`；`dist\DeepLink\DeepLink.sys` 不存在）。冻结烟测：隔离数据目录 `.test-frozen`、`--no-window --multi --port 8897`，`/api/state?light=1` 返回 `server.version=1.42`、`port=8897`、`pairing=False`、`settings.monitorBatterySource=phone`；`/i18n-data.js` 返回 219,973 字节且含“电量来源/电量不可读”等新文案，冻结包 `web\app.js` 含 `monitorConfigFrom().batterySource`、`index.html` 含 `mon-batt-source` 下拉；隔离实例已退出，无残留进程。ISCC 编译 `DeepLink-Setup-1.42.exe` 成功（111,718,305 字节，2026-12-18 09:55:40，ProductVersion 1.42，FileVersion 1.42.0，SHA256 `ACE9FDBD93B5BD61F141EDC6C37050FD8B3A9C6407D0619CB4422C8D48BB175B`；打包 9 种语言与两份 README，无 `DeepLink.sys`）。源码包 `DeepLink-1.42-source.zip` 含新增 `tests\web_battery_test.py`（115 个文件，不含预编译第三方库；最终大小与校验值见交付信息）。
- **版本号 1.42。**

## 1.41（上一版）

- **提权传感器助手接管完整状态采集，消除重复的状态进程。** `sensor_helper.py` 的 `HELPER_INTERVAL` 为 1.0 秒，助手改用 `StatusCollector` 采集 CPU/GPU/内存/网络/风扇/频率/电量等完整状态，原子写入 `sensor-helper.json`（保留旧 `temps`/`fans` 字段兼容旧主程序，新增 `status`/`sensors`）；`status_client.py` 检测到 15 秒内有效的完整助手文件时直接读取并应用主进程温度源/风扇源选择，不再启动 `--status-worker`，并会在后台结束已经启动的旧 worker；没有助手、旧版助手或文件过期时照旧回退 `--status-worker`。通常只剩主进程+提权助手两个进程。
- **本机试听热插拔/设备列表过期修复。** `audio_devices.list_outputs()/list_inputs()` 现在只保留 Windows Core Audio 当前启用的音频端点，连接设备时不再列出已拔出的 HDMI/虚拟端点；`monitor_output_id()` 默认试听输出优先真实扬声器/耳机，避开虚拟声卡、CABLE 与 HDMI 显示器音频；新增 `audio_endpoint` 变化后台监听（`Server._audio_loop`、`_check_audio_devices_once`）与 `request_audio_refresh()`：设备插拔时停止并释放旧的 AudioPlayer/MonitorPlayer/采集组件，关闭并重建 PortAudio 设备缓存，再按当前开关恢复试听/媒体链路，避免 PortAudio 枚举缓存导致打开已消失端点报 `[Errno -9992] Insufficient memory` 或一直停在旧设备。`MonitorPlayer` 打开失败时记录明确 `monitorError`、自动重试/回退，界面在试听卡显示失败原因；`AudioPlayer` 在打开失败/停止时唤醒并安全释放。
- **验证：** 单元测试 `audio_hotplug_test.py` 18 项 PASS（设备过滤/默认输出/变化检测/试听回退/刷新调度）、`server_140_test.py` 通过、`status_worker_test.py`/`sensor_helper_test.py` 等通过；浏览器回归 10 个用例全部 PASS（`web_pair`、`web_remote_pair`、`web_audio` 29、`web_mobile_status` 26、`web_pc_status` 16、`web_small_screen` 30、`web_blackout` 40、`web_ipad`、`web_sensor_hint` 7、`web_pcm` 8，`web_pcm_test` 需在关闭配对的服务上运行）；`tests/js_check.py web/app.js`、`compileall` 通过。已用实测音频流确认本机试听输出到 CABLE Input 且电平正常、设备热切换后 API `audio` 与 UI 恢复。
- **实测（1.41 冻结包，隔离实例，Windows 11，2026-12-18）：** 单台手机麦克风+扬声器后台（无观察者、无状态轮询，PCM）**53.6 / 37.7 MB**（15 线程，启动 0.667s）；电脑控制台空载（light 轮询 + `/api/status?live=1`，禁用 LHM 时临时状态子进程）**87.5 / 62.2 MB**（20 线程）；与 1.40 同口径（53.6/37.8、86.8/62.2）基本一致，说明合并进程/试听修复未引入内存回归。
- **1.41 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 9,620,172 字节，2026-12-18 01:13:42，SHA256 `7D3BF5F6D73508A1F6DE7F2129B2EFE8342E524824257389B1406AB253045DB4`；`dist\DeepLink\DeepLink.sys` 不存在）。冻结烟测：隔离数据目录、`--no-window --multi --port 8896`，`/api/state?light=1` 返回 `server.version=1.41`、`status=null`、`audio=null`；写入完整助手文件后 `/api/status?live=1` 返回完整 `status`/`sensors`，进程列表中只有主进程，没有 `--status-worker`，退出后无残留进程。ISCC 编译 `DeepLink-Setup-1.41.exe` 成功（111,720,377 字节，2026-12-18 01:17:26，ProductVersion 1.41，FileVersion 1.41.0，SHA256 `2C4FB850AA9AE7CC021095403A276DF046B1748E60E7122305CA01F82EDE56F5`；读取 9 种语言，打包两份 README，无 `DeepLink.sys`）。源码包 `DeepLink-1.41-source.zip`（114 个文件，不含预编译第三方库，最终大小与校验值见交付信息）。
- **版本号 1.41。**

## 1.40（上一版）

- **状态采集移入独立子进程，主进程不再加载硬件监控/传感器库。** 新增 `--status-worker`（`server/status_worker.py`）与主进程客户端 `server/status_client.py`：CPU/GPU/内存/网络/风扇/频率/电量等状态由 worker 按需采集并输出快照，主进程只接收缓存；`/api/state?light=1` 只返回设备/功能/设置等轻信息，`/api/status?live=1`、`/api/sensors?live=1`、`/api/state?full=1` 才按需唤醒/续租 worker；页面全部离开约 8 秒后释放租约，worker 退出。主进程不再常驻 LibreHardwareMonitor/CLR，`server.start_threads()` 不再启动状态线程。`/api/audio` 增加 2 秒设备枚举缓存（`?fresh=1` 强制刷新），旧浏览器轮询与监控面板仍兼容。
- **现代界面重做。** 高级设置拆成「常用 / 音频 / 画面 / 连接与安全 / 界面与监控 / 系统与启动」六个标签（支持 ←/→/Home/End、roving tabindex），每个标签只显示相关设置；功能卡整卡可点、开关不双触发；弹窗补 `role=dialog`、焦点进入/循环与 Esc 关闭；toast 补 `role=status`；触控目标 ≥44px、对比度 ≥4.5:1、320px 不溢出；保留旧 Safari 语法兼容。i18n 源文案扩充到 400 条 × 9 种语言（新增标签、监控自定义、提示与状态文案）。`web/app.js`、`web/index.html`、`web/style.css` 大幅重构，`web/i18n.js` 不再持有 DOM 节点（WeakMap），跳过实时时钟等 `data-no-i18n` 节点。
- **监控面板与 PC 状态卡可自定义。** 新设置 `monitor_font_size`（12–96）、`monitor_fields`（cpu/gpu/ram/net/fans/clocks/battery/uptime，可勾选与上下排序）、`monitor_layout`（grid/list）、`monitor_position`（top/center/bottom）、`monitor_align`（left/center/right）；修改立即 POST 并同步到电脑状态卡、手机/平板监控面板与息屏 OLED 显示，手机 390px 下自动缩放（48→35px）。监控层增加硬件传感器不可用提示并同步中英文；`status_interval` 范围扩到 1–60 秒（默认 1 秒）。
- **前后端轮询与性能重构。** 前端移除周期性 `?full=1`：常规用 `?light=1` 轮询，状态用 `/api/status?live=1`（`state.statusInFlight` 防重入、页面隐藏即暂停、切回恢复并补一轮）；full 只在首屏/重连与高级设置（距上次 >30 秒）触发；传感器仅在高级设置展开且可见时每 5 秒拉一次；设备列表按签名与字段级更新；相机预览指数退避 1.2→2.4→4.8→9.6→10 秒并随关闭/隐藏停止；`visibilitychange` 统一暂停/恢复轮询、遥测、传感器轮询与相机预览；防睡眠唤醒锁切回前台重申请。服务端加 Origin/CSRF 校验（跨站 POST 403）、随机端口/设置切换后延迟约 1.5 秒自动关闭旧监听，`stop_status_async()` 避免停止子进程阻塞事件循环；音频状态只在有观察者时按功能启动。
- **纯音频改为 WebSocket PCM（不再为麦克风/扬声器加载 WebRTC 媒体栈）。** 摄像头关闭时，麦克风/扬声器音频经 WebSocket 以 48kHz 16-bit PCM 传输（`audio-mode: pcm`），设备页与主控页用 WebAudio 环形调度播放同一 PCM 流；主进程不加载 aiortc/av/numpy。打开摄像头时仍走 WebRTC 同步音视频，重协商/切换时自动在 PCM 与 WebRTC 间切换；关闭功能、断开设备或关闭页面会停止对应 PCM 音频并释放采集设备。`tests/web_audio_test.py` 29 项验证 PCM 双向、设备/主控页电平、码率/缓冲设置同步，设备页 `RTCPeerConnection` 计数为 0。
- **自签证书签发移入短命子进程（`--cert-worker`）。** 首次缺证书或 IP 变化时由子进程生成/续签后退出，避免主进程常驻加载 cryptography 扩展（约 15MB；`ssl` 的 libcrypto 仍会加载）；子进程失败时回退进程内签发。
- **修复主控页电平条不刷新。** 轻量轮询后主控页不再周期拉取全量状态，导致「手机麦克风电平 / 电脑声音采集电平」冻结在首屏值。现在 PC 端额外用 `/api/audio` 独立刷新电平与音频设备列表（2 秒枚举缓存），页面隐藏时随轮询暂停；已在 PCM 回归中验证电平条实时刷新。
- **本机试听稳定性修复。** `AudioPlayer` 增加预填充与欠载重缓冲（试听缓冲目标 140–300 ms，随「手机麦克风缓冲」自动增大），避免 Wi-Fi/调度抖动导致反复欠载、断续或爆音；停止试听改为非阻塞关闭并唤醒播放线程，关闭时不再卡住请求。修复空闲回收把仍在线的控制台观察者或设备误判为空闲，导致服务进程约每 20 秒重启一次、界面与试听反复中断的问题：`_idle_reclaim_allowed()` 现在在存在观察者或设备时返回 false，只在页面离开且无设备时回收。同步更新「手机麦克风缓冲」提示的 9 种语言文案。
- **审计与精简。** 新增后端/前端/QA 审计报告（`.audit/` 未进安装包，报告保留在工作区），删除 `_legacy_full_hold`、`ensure_runtime`、`_make_status` 等已无用的旧迁移保活代码；保留旧浏览器（5c/4s）轮询与旧数据迁移路径。修复测试隔离（`tests/status_reading_test.py` 使用临时 `DEEPLINK_SENSOR_HELPER_FILE`）；新增 `tests/server_140_test.py` 与 CPU/媒体场景的 perf 探针场景。
- **实测（1.40 冻结包，隔离实例，Windows 11，2026-12-18，最终版）：** 空载 **45.1 / 32.4 MB**（9 线程，启动 0.6s）；单台手机麦克风+扬声器后台（无观察者、无传感器/LHM、无状态轮询，PCM 音频）：**53.6 / 37.8 MB**（14 线程；旧版 WebRTC 同口径 87.2 / 82.8，旧前端 130.7 / 115.2；导入分项基线约：base 14.4、+numpy 25.1、+av 36.0、+aiortc 56.8 MB 私有/工作集口径以探针为准）；电脑控制台空载（light 轮询 + `/api/status?live=1`，含状态子进程）：合计 86.8 / 62.2 MB；手机媒体 + 电脑控制台：95.9 / 68.8 MB（最大 96.8/69.8）。**说明：** 25 MB 目标无法达到——Python+PyInstaller 常驻基线约 32 MB 私有；空闲工作集 45.1 MB 已低于 50 MB。纯音频不再加载 Aiortc/av/numpy，打开摄像头时仍加载 WebRTC 媒体栈。API 延迟：light 中位 0.31ms、full 约 0.7ms 级别（详见 `.audit/results`）；性能场景用 `DEEPLINK_DISABLE_LHM=1` 隔离本机硬件传感器影响。
- **验证：** 浏览器回归 12 个用例全部 PASS（`web_pc_status` 16、`web_mobile_status` 26、`web_blackout` 40、`web_small_screen` 30、`web_sensor_hint` 7、`web_audio` 29、`web_pcm` 8/0、`ws_sync` 39/0、`audio_settings` 41/0，另 `web_pair`、`web_ipad`、`web_remote_pair`、`camera_switch` PASS）；专项自测 `probe_ui.py` PASS 29/29（role dialog/焦点/ESC/方向键/触控/对比度/toast/无 JS 异常）、`probe_monitor_hint.py` PASS 9/9（监控层提示中英文）；单元测试 `server_140_test.py` PASS 38/0（含空闲回收保护）、`status_worker_test.py` 21/0、`status_reading_test.py` 22/0、`sensor_helper_test.py` 19/0、`lan_ip_test.py` 13/0、`disconnect_alert_test.py` 44/0、`obs_retry_test.py` 16/0、`pcm_audio_test.py` 26/0；`python -m compileall -q server tests main.py gui`、`tests/js_check.py web/app.js`、Node `--check`（app/i18n/i18n-data/float）通过。
- **1.40 发布验证（含试听/空闲回收修复，最终版）：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 9,607,766 字节，2026-12-18 00:16:27，SHA256 `57EFECBC93D959BD7B55C256DA3FFBB18E392CBD0625EA8DC649E0967873AB4B`；`dist\DeepLink\DeepLink.sys` 不存在）。冻结烟测：`--no-window --multi --port 8895`，`/api/state?light=1` 返回 `server.version=1.40`、`status=null`、`audio=null`；full state 音频 21 键；`/api/status?live=1` 返回设备状态（隔离环境 `hardwareSensors=false`）；隔离实例进程已结束。ISCC 编译 `DeepLink-Setup-1.40.exe` 成功（111,705,150 字节，2026-12-18 00:20:00，ProductVersion 1.40，FileVersion 1.40.0，SHA256 `EBBA5CA165411DF22ED7F81E9AF889EE2787835898E21CED1FD67607185E27B6`；读取简体/繁体+English/Japanese/Korean/Spanish/French/German/Russian 9 种语言，打包两份 README，无 `DeepLink.sys`）。源码包 `DeepLink-1.40-source.zip` 含新增 `pcm_audio_test.py`/`pcm_ws_test.py`/`web_pcm_test.py`（111 个文件，不含预编译第三方库；最终大小与校验值见交付信息）。
- **版本号 1.40。**

## 1.39（上一版）

- **对外访问地址只使用默认路由网卡。** `lan_ips()` 现在优先且只返回系统默认路由对应的 IPv4 地址，避免把 VMware/Hyper-V/VPN 等没有默认路由的虚拟网卡列入“对外显示 IP 地址”和随机化候选；只有系统暂时拿不到默认路由时才回退到主机名解析出的非回环 IPv4。普通电脑只有一个可用地址时，随机 IP 可能保持不变，只会更换端口和配对码。
- **界面与多语言。** 高级设置“对外显示 IP 地址”的自动选项/提示同步改为“仅默认路由地址”，9 种语言（`source` 和 8 个目标数组索引 100/148/270）均已更新；旧配置中已不存在的 IP 会在界面回退到“自动”，README、新手指南同步说明。
- **验证：** `tests/lan_ip_test.py` PASS 13/0（默认路由地址读取、失败回退、回环排除、虚拟网卡不进候选、`advertised_ips` 回退、启动随机化只从默认路由地址选 IP）；实际环境 `lan_ips()` 返回 `['192.168.31.250']`，`advertised_ips(auto)` 一致；`python -m compileall -q server tests main.py gui`、`tests/js_check.py web/app.js`、Node `--check web/app.js` / `web/i18n.js` / `web/i18n-data.js` 均通过。
- **1.39 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 9,584,878 字节，2026-12-17 17:45:54，SHA256 `7B848744F747D316E6C177D6E17976A7A0C05C382A4506846B4496F298CE6B97`；`dist\DeepLink\DeepLink.sys` 不存在）。ISCC 编译 `DeepLink-Setup-1.39.exe` 成功（111,670,901 字节，2026-12-17 17:46:49，ProductVersion 1.39，FileVersion 1.39.0，SHA256 `165F8A86B08464FEB4A44FB5FC981F4A9E759F3F75CCC0303871C4ECFDB9122F`；日志确认 9 种安装语言、两份 README、`LICENSE` 和 `LICENSING.md`，且无 `DeepLink.sys`）。打包烟测：冻结版从隔离副本以 `--no-window --multi --port 8790` 启动，`/api/state?light=1` 返回 `server.version=1.39`、`ips` 与 `allIps` 均为 `192.168.31.250`、`publicIp=auto`；升级请以管理员运行 `DeepLink-Setup-1.39.exe`。
- **版本号 1.39。**

## 1.38（上一版）

- **修复 Windows 录音软件/语音软件里手机麦克风无声。** 根因是 Windows 将 `CABLE Input` 播放端点静音，导致从 `CABLE Output` 录音的应用只能读到全静音。现在每次向 CABLE（VB-Audio）输出打开播放流前，会通过 pycaw 检查并自动取消该端点静音；`CABLE Output` 仍是其他软件应选择的输入设备。
- **音频稳定性修复。** 音频组件改为共享一个 PyAudio 实例，避免多个实例在 `terminate()` 时互相影响；LoopbackCapture 和 AudioPlayer 在各自音频线程中初始化 COM，修复 `[Errno -9999] Unanticipated host error`；用 pycaw 的 `EndpointVolume` 获取静音控制，避免 `ctypes.cast` 与 comtypes 重复释放导致的访问冲突（0xC0000005）；AudioPlayer 目标切换失败后会自动重试，停止时正确唤醒并等待线程退出。
- **默认单实例。** 默认启动时若已有任意 DeepLink 实例在运行，会提示从已有托盘图标打开控制台并退出，不再自动占用下一个实例槽位；确需多开时显式使用 `--instance N`，`--multi` 仅供测试。窗口模式异常退出时会停止后台线程并关闭音频。
- **验证：** `tests/audio_link_test.py` PASS 23/23（测试前预热 PyAudio，消除冷启动导致的电平计时误判）；`tests/status_reading_test.py` PASS 22/0（用 `DEEPLINK_SENSOR_HELPER_FILE` 隔离本机提权助手状态）；CABLE Input 自动解除静音、单实例、设备/默认输出切换探测通过；`python -m compileall -q server tests main.py gui` 通过。已知：持续媒体流下切换 Windows 默认播放设备后，环回采集重建在压力测试中曾等待约 7–10 秒才恢复，这个问题仍会继续跟进优化。
- **1.38 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 9,584,169 字节，2026-12-17 16:49:02，SHA256 `325C20C0D86BBD5A94C3374CF15FA5FC58710EC038822377CE28C9C4F4DCBDC7`；`dist\DeepLink\DeepLink.sys` 不存在）。ISCC 编译 `DeepLink-Setup-1.38.exe` 成功（111,667,763 字节，2026-12-17 16:50:52，ProductVersion 1.38，FileVersion 1.38.0，SHA256 `0E8358758B76409FC7CEFE2364DAD14F42C2078E665F4F0636CDC4A3867A57BB`；日志确认 9 种安装语言、两份 README、`LICENSE` 和 `LICENSING.md`，且无 `DeepLink.sys`）。打包烟测：冻结版从隔离副本以 `--no-window --multi --port 8791` 启动，`/api/state?light=1` 返回 `server.version=1.38`，full state 含音频字段；先手动静音 CABLE Input 后在 8792 上运行 `tests/audio_link_test.py` PASS 23/23，测试结束 CABLE Input 已自动恢复为非静音。升级请以管理员运行 `DeepLink-Setup-1.38.exe`（当前 live 安装仍是 1.37）。
- **版本号 1.38。**

## 1.37（上一版）

- **手机端电脑状态自动显示。** 修复手机/平板页面必须展开「高级设置」才能显示电脑状态、更新不及时的问题：前端 `needsFullRuntime()` 在收到服务端 `welcome` 后对所有被控端返回 true，手机/平板以及旧浏览器轮询模式接入后会持续请求 `?full=1`，不再依赖手机开启「状态监视」或展开高级设置；PC 主控页原有逻辑不变。服务端的显式完整的 state 请求同样会立即启动并续租状态采集。
- **高级设置新增「更新频率（秒）」。** 服务端 `status_interval` 默认 1 秒，可设置 1–10 秒，替换旧的内部 `monitor_interval`；它统一控制 WebSocket 状态推送、旧浏览器设备轮询中的状态注入和浏览器 `?full=1` 轮询。修改后立即保存并向所有客户端广播。状态采集租约改为 `max(8 秒, 更新频率 + 2 秒)`；前端 WS 状态数据的新鲜度窗口随刷新间隔调整，避免大于 4 秒的间隔被误判为过期。
- **界面与多语言。** 高级设置界面语言下方新增「更新频率（秒）」数字输入和「应用」按钮，仅接受 1–10 的整数；9 种语言的标签、说明、保存成功和非法值提示均补齐（i18n 数组 364→368）。
- **验证：** `tests/web_mobile_status_test.py` PASS 20/0；`tests/web_pc_status_test.py` PASS 8/0；`tests/web_small_screen_test.py` PASS 30/0；`tests/web_blackout_test.py` PASS 40/0；`tests/status_reading_test.py` PASS 22/0（用 `DEEPLINK_SENSOR_HELPER_FILE` 隔离本机提权助手状态）；`tests/sensor_helper_test.py` PASS 19/0；Node `--check web/app.js` / `web/i18n.js` / `web/i18n-data.js`、`tests/js_check.py web/app.js`、`python -m compileall -q server tests main.py gui` 均通过。
- **1.37 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 8,951,118 字节，2026-12-16 17:34:45，SHA256 `5C62C79B6E54516683C68047C658D47B7BF453821D76D2CC22F80CF2DE59F07D`；`dist\DeepLink\DeepLink.sys` 不存在）。ISCC 编译 `DeepLink-Setup-1.37.exe` 成功（110,821,349 字节，2026-12-16 17:35:26，ProductVersion 1.37，FileVersion 1.37.0，SHA256 `A341AD6281311BF1359828B705D7EEF806CCFAF61083C8AFED34D9D14F6A8CEA`；日志确认 9 种安装语言、两份 README、`LICENSE` 和 `LICENSING.md`，且无 `DeepLink.sys`）。打包烟测：冻结版从隔离副本以 `--no-window --multi --port 8780` 启动，`/api/state?light=1` 返回 `server.version=1.37`、pairing true、`settings.statusInterval=1`，首屏 `status`/`audio` 为空；打包版上运行 `tests/web_mobile_status_test.py` PASS 20/0（无需展开高级设置即显示并持续刷新状态、更新频率校验和 6 秒频率生效）。测试进程、临时数据与测试服务已清理；升级请以管理员运行 `DeepLink-Setup-1.37.exe`。
- **版本号 1.37。**

## 1.36（上一版）

- **代码级资源释放与连接生命周期审计中的修复。** 沿用已有的 `_drop_track` 保护，并补齐审计发现的释放路径：麦克风采集中途关闭时持续 drain 轨道，避免未消费的音频帧堆积；`StatusCollector.stop()` 会等待采集线程退出，采集线程结束时关闭 LibreHardwareMonitor 的 Computer，Windows PDH 句柄也在异常路径关闭；`_push_status` 的状态检测循环出现单次异常时不再直接退出。
- **前端生命周期。** 关闭「iOS 兼容模式」、释放防睡眠或登录态失效时，隐藏的兼容视频会停止轨道、清空 `srcObject` 并移除节点；Wake Lock 请求使用代次校验，避免已释放的旧请求重新生效；设备被踢或重新进入配对时停止媒体会话并关闭 PC；手机端 WebRTC 连接失败采用有上限的指数退避重连（最多 5 次，约 0.5–8 秒），成功后重置，不再无限快速重建 PC；远端音频的 `MediaStream` 引用会被释放；摄像头快照轮询只在页面可见且摄像头活跃时执行。
- **验证：** `tests/status_reading_test.py` PASS 22/0（新增采集器线程等待、LHM 关闭和生命周期检查）；新增 `tests/mic_loop_leak_test.py` PASS 5/0；`tests/sensor_helper_test.py` PASS 19/0、`tests/disconnect_alert_test.py` PASS 44/0；`python -m compileall -q server tests main.py gui`、Node `--check web/app.js` / `web/i18n.js` / `web/i18n-data.js`、`tests/js_check.py web/app.js` 均通过。浏览器回归：`tests/web_pc_status_test.py` PASS 8/0、`tests/web_audio_test.py` PASS 27/0、`tests/web_blackout_test.py` PASS 40/0、`tests/web_sensor_hint_test.py` PASS 7/0、`tests/web_small_screen_test.py` PASS 30/0，配对/远程配对/iPad/Mac 探针回归通过。源码中的本机绝对路径、开发环境文件名和旧品牌文本已清理。
- **1.36 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 8,950,188 字节，2026-12-16 12:02:32，SHA256 `9EEDB2B8E285523B418178B7249596EE579D6C73AEDD7B23127B653B896A2C47`；`dist\DeepLink\DeepLink.sys` 不存在）。ISCC 重新编译包含许可证文件的 `DeepLink-Setup-1.36.exe` 成功（110,802,313 字节，2026-12-16 12:52:31，ProductVersion 1.36，FileVersion 1.36.0，SHA256 `CE92165DC659EC0F2080CBB76B4469756DA4B53525103FA9003F2AED9DFE8E10`；日志确认 9 种安装语言、两份 README、`LICENSE` 和 `LICENSING.md`，且无 `DeepLink.sys`）。打包烟测：冻结版从隔离副本以 `--no-window --multi --port 8780` 启动，`/api/state?light=1` 返回 `server.version=1.36`、pairing true，首屏 `status`/`audio` 为空；触发 `full=1` 并等待 LHM 加载后状态正常（CPU/GPU 名称、GPU 负载、`sensorsOk=true`）。测试进程、临时数据与测试服务已清理；升级请以管理员运行 `DeepLink-Setup-1.36.exe`。
- **许可证：** 项目采用 **MIT License + Commons Clause License Condition v1.0**（源码可用）：允许使用、修改、分发和商业使用；未经版权人书面许可，不得将本项目本身或其实质性修改版本收费出售、出租或收费分发。仓库新增 `LICENSE` 和 `LICENSING.md`；README、新手说明和安装包文件列表均已加入许可与再分发说明；版权人沈慈昭，转售授权联系：+86 13600858024（微信同号）、QQ 2232692552。
- **版本号 1.36。**

## 1.35（上一版）

- **虚拟机/硬件传感器不可用提示。** `server/status.py` 增加 `hardwareSensors` 标志：只有实际读到温度、风扇或显卡显存等硬件传感器时才为 true；LHM 已加载但所有传感器为空时为 false。PC 主控控制台在拿到状态后延迟约 4 秒显示「当前为虚拟机或硬件传感器不可用：温度、风扇和 GPU 硬件传感器读数无法显示（CPU 负载、内存、网络仍正常）」；高级设置无需展开。该提示只做说明，不改变温度/风扇的读取来源。新增 `web/i18n-data.js` 9 种语言文案。
- **GPU 负载 Windows GPU Engine 兜底。** 新增 `server/gpu_load.py` 的 `WindowsGpuLoad`，用 PDH 的 `\GPU Engine(*)\Utilization Percentage` 计数器；按引擎汇总各进程占用（忽略 `_Total`、负数、超过 100% 的异常值），取占用最高的引擎并封顶 100%。仅在 LibreHardwareMonitor 没有给出 GPU 负载或值为空时启用，不改变原有的 LHM/GPU Core 选择逻辑。`StatusCollector` 在启动/退出时创建、关闭该采集器；测试环境用 `DEEPLINK_DISABLE_LHM=1` 模拟没有硬件传感器的虚拟机，并新增 `tests/web_sensor_hint_test.py` 验证提示。
- **验证：** `tests/status_reading_test.py` PASS 19/0（新增 GPU Engine 汇总、回退、`hardwareSensors`）；`tests/web_sensor_hint_test.py` PASS 7/0（显式禁用 LHM 的测试服务：中文提示显示、未展开高级设置、`hardwareSensors=false`、英文翻译、无 JS 异常）；`tests/sensor_helper_test.py` PASS 19/0；`tests/disconnect_alert_test.py` PASS 44/0；Node `--check web/app.js` / `web/i18n.js` / `web/i18n-data.js`、`tests/js_check.py web/app.js`、`python -m compileall -q server tests main.py gui` 均通过。i18n source 与 8 个目标语言数组均为 364 条。
- **1.35 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 8,949,375 字节，2026-12-16 10:44:38，SHA256 `D37ABC90C6252E39A630C6563E46768E299AE3A86A33668FE026A23A6619E530`；dist 无 `DeepLink.sys`）；ISCC 编译 `DeepLink-Setup-1.35.exe` 成功（110,817,253 字节，ProductVersion 1.35，FileVersion 1.35.0，SHA256 `15EB1C3A74E02DF959BC7814CF6B05BE25091ADA63145E7F77BEDF88B6C81E2D`）。最终打包版隔离服务（`--no-window --multi --port 8780`，版本 1.35，首屏 light status/audio 均为空）上运行 `tests/web_pc_status_test.py` PASS 8/0；以 `DEEPLINK_DISABLE_LHM=1` 重启的打包版上运行 `tests/web_sensor_hint_test.py` PASS 7/0，接口返回 `hardwareSensors=false`，GPU 负载由 Windows GPU Engine 回退给出 13.6%。测试进程、临时数据与测试服务已清理。升级请以管理员运行 `DeepLink-Setup-1.35.exe`。
- **版本号 1.35。**

## 1.34（上一版）

- **修复：电脑主控控制台启动后状态信息不显示，必须展开「高级设置」才出现。** 根因是前端 `needsFullRuntime()` 只在手机开启状态监视或 PC 展开高级设置时才请求 `/api/state?full=1`，PC 主控页启动时只发 `?light=1`，服务端状态采集没有被显式 full 租约启动。现在 PC 主控页在启动/WS 握手前就持续请求 `full=1`，服务端立即启动并续租状态采集，打开控制台即可显示 CPU/GPU/内存等状态，不需要展开高级设置；状态采集仍按 8 秒 full 租约释放，音频组件仍按设备开关按需加载。
- **验证：** 新增 `tests/web_pc_status_test.py` PASS 8/0：全新测试服务首屏 `light=1` 时 status/audio 均为 null；打开 PC 控制台后启动阶段即请求 `?full=1` 并显示 CPU、GPU 名称和状态刷新时间，高级设置保持关闭，无 JS 异常；`tests/status_reading_test.py` PASS 12/0、`tests/sensor_helper_test.py` PASS 19/0；Node `--check web/app.js`、`tests/js_check.py web/app.js` 通过。
- **1.34 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 8,943,690 字节，2026-12-16 09:46:23，SHA256 `AA48D21D4DCD4C1E19E6AF070F8A2BDCD2FFD6794020E3B1DB1434AD43E68257`；dist 无 `DeepLink.sys`）；ISCC 编译 `DeepLink-Setup-1.34.exe` 成功（110,796,478 字节，ProductVersion 1.34，FileVersion 1.34.0，SHA256 `1BAE1428A46A3A1E2507942561EC91C59E14A1F4504685BE518430DFC3CFA3BA`）。最终打包版隔离服务（`dist\DeepLink\DeepLink.exe --no-window --multi --port 8896`，pairing true，首屏 status/audio 未加载）上运行 `tests/web_pc_status_test.py` PASS 8/0、`tests/web_blackout_test.py` PASS 40 checks；测试进程和临时数据已清理。当前机器上已安装的管理员版本未由验证环境升级（验证环境未以管理员身份运行），升级请以管理员运行 `DeepLink-Setup-1.34.exe`。
- **版本号 1.34。**

## 1.33（上一版）

- **品牌统一为 DeepLink深度连接。** 程序名、窗口标题、托盘提示、安装器、卸载登记、登录计划任务、数据目录、证书文件、浏览器本地存储键、9 种界面语言和文档统一使用 DeepLink 品牌；程序文件为 `DeepLink.exe`，安装包为 `DeepLink-Setup-*.exe`。旧版本安装包和 `backup` 目录中的历史备份按要求保留不动。
- **旧版本升级与数据迁移。** 安装器检测旧版本卸载项（优先 64 位 HKLM，其次 HKCU），安装前静默运行旧卸载程序；旧卸载程序缺失或卸载失败时提示先手动卸载，避免新旧版本并存。随后把旧数据目录及多实例 `-2` 到 `-16` 下的 `config.json` 迁移到 `%LOCALAPPDATA%\DeepLink`，写入迁移标记，由新版首次加载时把配置中的旧名称重写为 DeepLink；同时迁移 HKCU Run 自启动项、删除旧登录任务并注册新助手任务。浏览器中旧版 `localStorage` 偏好会在首次打开时迁移到 `deeplink.*` 键。
- **安装器：** 增加 9 种语言的迁移/清理失败提示；设置 `UsePreviousAppDir=no`、`UsePreviousGroup=no`，避免升级沿用旧目录或程序组；保留原 AppId 以识别旧版本并执行上述清理流程。
- **验证：** 改名后的源码回归：`tests/status_reading_test.py` PASS 12/0、`tests/sensor_helper_test.py` PASS 19/0、`tests/disconnect_alert_test.py` PASS 44/0；Node `--check web/app.js` / `web/i18n.js` / `web/i18n-data.js`、`tests/js_check.py web/app.js` 通过；`python -m compileall -q server main.py gui tests` 通过；旧版 `localStorage` 前缀迁移模拟通过（旧后缀键复制到 `deeplink.*` 并删除旧键）。针对最终打包版：`tests/web_blackout_test.py` PASS 40 checks、`tests/web_small_screen_test.py` PASS 30 checks。
- **1.33 发布验证：** 最终 PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 8,943,690 字节，2026-12-16 09:16:16，SHA256 `35EFC5C15E034321E2A74E0315062133F6CB2C2CC3BC0D419FBE54C0258E45E6`；dist 无 `DeepLink.sys`）。ISCC 编译 `DeepLink-Setup-1.33.exe` 成功（110,797,749 字节，ProductVersion 1.33，FileVersion 1.33.0，SHA256 `17A10619E731B979E5CCC2CF949222A2475B52AAB7652D01C23D9D650B9B7C37`）；最终 dist 文本/文件名旧品牌复扫 0 命中（根目录旧安装包与 `backup` 按要求保留）。打包烟测：隔离服务 `--no-window --multi --port 8780` 返回 `server.version=1.33`、pairing true、pairCode 7326；测试进程、临时数据和截图已清理。当前机器 live 仍是管理员安装的旧版本（1.32），验证环境未以管理员身份运行，未运行新安装器。
- **限制：** 验证环境未以管理员身份运行，无法实际运行管理员安装器来验证旧版本自动卸载、安装目录清理和计划任务重建；浏览器 `localStorage` 迁移已通过脚本模拟验证。实际升级请以管理员运行 `DeepLink-Setup-1.33.exe`。
- 版本号 1.33。

## 1.32（上一版）

- **全黑模式进入浏览器全屏。** 打开监控面板卡片下方的「全黑模式」时，会请求浏览器全屏，让页面隐藏地址栏/工具栏；点一下屏幕唤醒时退出全屏。全黑与监控面板共用同一套全屏辅助逻辑：关闭监控面板不会在全黑仍开启时误退全屏；全黑开关不计入功能计数，不改变服务端 API、防睡眠或媒体开关，也不改变 `deeplink.blackout` 偏好持久化。浏览器不支持普通网页全屏时（如部分 iPhone Safari）静默退化为铺满视口的纯黑层；刷新后偏好保留，但需再次打开开关才能进入全屏。
- **验证：** `tests/web_blackout_test.py` 40 项检查全部通过（v1.31 的 38 项基础上新增“开启后进入浏览器全屏”“点按唤醒后退出全屏”断言）；`tests/web_small_screen_test.py` PASS 30 checks、`tests/web_mac_probe.py` 退出码 0；Node `--check web/app.js` / `web/i18n.js` / `web/i18n-data.js` 与 `tests/js_check.py web/app.js` 通过；`python -m compileall -q server main.py gui tests` 通过。
- **1.32 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 8,942,568 字节，2026-12-16 01:02:49；dist 中无 `DeepLink.sys`）。ISCC 编译 `DeepLink-Setup-1.32.exe` 成功（110,787,943 字节，ProductVersion 1.32，FileVersion 1.32.0，SHA256 `8C1C50E34A3AE7B070EB25C313FFA1CE38F6786C83BE5168F34B83CE702504E0`；日志确认含 9 种安装语言和两份 README，且无 `DeepLink.sys`）。打包烟测：冻结版从隔离副本以 `--no-window --multi --port 8896` 启动，`/api/state?light=1` 返回 `server.version=1.32`、pairing true、pairCode 4309；针对打包版运行 `tests/web_blackout_test.py` PASS 40 checks、`tests/web_small_screen_test.py` PASS 30 checks、`tests/web_mac_probe.py` 退出码 0；测试副本未生成 `DeepLink.sys`，测试进程与临时数据已清理。当前 live 仍是管理员安装于 `C:\Program Files\DeepLink` 的 1.31（主进程与提权助手在运行，端口 8555/8556）。验证环境未以管理员身份运行，未运行 1.32 安装器；升级请以管理员运行 `DeepLink-Setup-1.32.exe`。
- 版本号 1.32。

## 1.31（上一版）

- **新增：监控面板卡片的「全黑模式」子开关（手机/平板页面）。** 在「监控面板」卡片下方新增独立的「全黑模式」子开关。打开后浏览器页面整页变纯黑（`#blackout` 固定覆盖视口、z-index 3000），适合配合「防睡眠」长时间当监控屏时省电、降低 OLED 烧屏风险；点一下屏幕即可唤醒，只关闭全黑层，不改变防睡眠、监控或媒体开关。偏好保存在浏览器 `localStorage` 的 `deeplink.blackout`，刷新/重载后保持；PC 主控控制台隐藏该子项，也不显示黑层。该开关不计入服务器 features 的五项开关，不改变服务端状态/API。9 种界面语言新增「全黑模式」「点按屏幕唤醒」文案。实现见 `web/index.html`、`web/app.js`、`web/style.css`、`web/i18n-data.js`。
- **320px 小屏修复：** 功能面板标题区域的长「控制对象」芯片会把页面撑宽并触发移动端缩放；现允许标题换行、截断该芯片，320×568 下无横向溢出。
- **验证：** 新增 `tests/web_blackout_test.py` 38 项检查全部通过（子开关显示、纯黑覆盖层置顶、点按唤醒保留防睡眠和监控状态、重载持久化、9 语言数组等长、英文文案及唤醒提示翻译、320px 布局、PC 主控页隐藏、无 JS 异常）；既有 `tests/web_small_screen_test.py` PASS 30 checks、`tests/web_mac_probe.py` 退出码 0；Node `--check web/app.js` / `web/i18n.js` / `web/i18n-data.js` 与 `tests/js_check.py web/app.js` 通过；`python -m compileall -q server main.py gui tests` 通过。
- 版本号 1.31。
- **1.31 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 8,942,568 字节，2026-12-16 00:46:24；dist 中无 `DeepLink.sys`）。ISCC 编译 `DeepLink-Setup-1.31.exe` 成功（110,796,294 字节，ProductVersion 1.31，FileVersion 1.31.0，SHA256 `A9BB78A22A1E472C1CB1F6D6EFD0BE4DD8575BEE95122DECBDBE36F81D0AA14B`；日志确认含 9 种安装语言与两份 README，且无 `DeepLink.sys`）。打包烟测：冻结版从隔离副本以 `--no-window --multi --port 8896` 启动，`/api/state?light=1` 返回 `server.version=1.31`、pairing true；针对打包版运行 `tests/web_blackout_test.py` PASS 38 checks，测试副本未生成 `DeepLink.sys`，测试进程已停止。当前 live 仍是管理员安装于 `C:\Program Files\DeepLink` 的 1.30（主进程与提权助手在运行，端口 8555/8556）。验证环境未以管理员身份运行，未运行 1.31 安装器；升级请以管理员运行 `DeepLink-Setup-1.31.exe`。

## 1.30（上一版）

- **风扇与 CPU/主板温度读取：可选的提权传感器助手。** 普通权限下 LibreHardwareMonitor 通常只能读到显卡传感器；本机 AMD RX 6650 XT 的 GPU 风扇/温度可读，但 ONDA H610M 的 IT8613E CPU/主板风扇和温度需要管理员权限。v1.30 新增 `server/sensor_helper.py` 和隐藏入口 `main.py --sensor-helper`：安装器在管理员安装到 Program Files 时提供可选的「安装提权传感器助手」任务（默认勾选；实际选项由安装器自动判断），并以 `schtasks /SC ONLOGON /RL HIGHEST` 注册名为 `DeepLink Sensor Helper` 的登录计划任务；卸载时删除任务。助手以只读方式通过 LibreHardwareMonitor 每 2 秒读取温度和风扇，写入 `%LOCALAPPDATA%\DeepLink\sensor-helper.json`（测试可用 `DEEPLINK_SENSOR_HELPER_FILE` 覆盖），15 秒未更新视为过期；有单实例互斥，默认拒绝非管理员运行，仅测试环境变量允许未提权。助手不监听网络端口，主程序仍以普通权限运行。`StatusCollector` 合并助手数据：本地同 ID 传感器优先，助手补空值和追加新源，并据此设置 `sensorsOk`。
- **安装器：** 新增「安装可选的提权传感器助手」任务（只在管理员安装模式且安装目录位于 `{commonpf}` 时显示，默认勾选）；安装后尝试启动该任务，未勾选/不允许安装时会清理旧任务；卸载时删除任务；新增该任务的中文、繁体中文、英文、日文、韩文、西班牙文、法文、德文、俄文 9 种提示文案。
- **验证：** `compileall` 通过；新增 `tests/sensor_helper_test.py` 19 项通过（状态文件路径/有效期/损坏处理、提权检查、本地/助手传感器合并、采集器集成）；未提权源码助手烟测成功写出 `sensor-helper.json`（本机普通权限只能读到 AMD 显卡风扇 0 RPM，CPU/主板 IT8613E 风扇未出现）。已保留 `tests/status_reading_test.py` 12 项通过、Node/js_check 通过。
- **限制：** 验证环境未以管理员身份运行，不能实际运行管理员安装器、创建/启动 `/RL HIGHEST` 计划任务或验证提权后的 CPU/主板风扇读数；该路径需在管理员安装环境中验证。用户级安装、升级到用户可写目录（如 `D:\app\DeepLink`）时不会出现提权助手选项。
- **1.30 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 8,942,568 字节，2026-12-15 23:55:02；构建前确认 `dist\DeepLink\DeepLink.sys` 不存在）。ISCC 编译 `DeepLink-Setup-1.30.exe` 成功（110,791,642 字节，ProductVersion 1.30，FileVersion 1.30.0，SHA256 `52ADED875F361788444794BEBA523673C667844092D3CEC998789FC4A6900D5D`；日志确认不含 `DeepLink.sys`，含 9 种安装语言和两份 README）。打包烟测：冻结版 `--sensor-helper` 在测试环境变量允许下成功写出 JSON（`ok=true`、`elevated=false`、GPU 风扇 1 个、温度 13 个）；冻结版 `--no-window --multi --port 8895` 以隔离数据目录启动，`/api/state?light=1` 返回 `server.version=1.30` 且 status/audio 为空，测试副本与 dist 均无 `DeepLink.sys`。live 已更新到 1.30（`D:\app\DeepLink`，PID 860，`/api/state?light=1` 返回 `server.version=1.30`、端口 8555、pairing true；验证环境无法实际运行管理员安装器，为手工复制并更新 HKCU 版本登记）。升级前后完整配置 JSON 对比无差异（端口 8555、配对码 9705、麦克风 `out-26`、延迟/码率 40/128/80/320 等全部保留）；live 的 `DeepLink.sys` 不存在，`DeepLink Sensor Helper` 计划任务未注册（手工用户级部署，符合预期）。限制：管理员安装器实际流程、计划任务创建/运行和提权后的 CPU/主板风扇读数未在验证环境验证；live 用户级安装不会出现助手选项，需管理员安装到 Program Files 才能启用。
- 版本号 1.30。

## 1.29（上一版）

- **CPU 频率读取修复。** 在部分平台（本机 i3-12100F）上 LibreHardwareMonitor 0.9.4.0 的 CPU Clock 传感器全为 None，旧逻辑会把传感器返回的空列表覆盖掉 psutil 的有效基准频率，状态接口返回 `clocks` 为空，界面显示 0 MHz。现在过滤无效的 LHM 频率值；新增 `server/cpu_freq.py`，通过 Windows PDH 的 `% Processor Performance` 计数器乘以基准频率读取各逻辑处理器当前频率，采样间隔不足约 0.25 秒或失败时回退。真机实测 8 个逻辑核心动态频率约 3.84–3.94 GHz（初始 1–2 秒会用 psutil 基准 3300 MHz）。
- **GPU 负载读取修复。** 旧代码遍历 LHM Load 传感器时反复覆盖 `out["gpu"]["load"]`，条件过宽导致最后写入的 `GPU Memory`（显存占用，通常为 0）覆盖了 GPU 核心负载。新增 `pick_gpu_load()`：优先取 D3D 各引擎中的最大负载（更接近任务管理器口径），没有引擎计数器时退回 `GPU Core`/`GPU Package`/`GPU Total`，忽略显存负载。真机实测 AMD RX 6650 XT 的 GPU 负载从误显示的 0.0% 变为约 11.4–12.0%。
- **附带修复。** `StatusCollector` 原先用 `self._stop` 保存停止事件，与 `threading.Thread._stop` 内部方法重名，调用 `join()` 会报 `TypeError: 'Event' object is not callable`；已改名为 `_stop_event`。前端状态渲染也会过滤 None/空频率。
- **验证：** `python -m compileall -q server tests` 通过，Node `--check web/app.js` 与 `tests/js_check.py web/app.js` 通过；新增 `tests/status_reading_test.py` 12 项全部通过（连续运行两次），覆盖 D3D 负载选择、GPU Core 回退、忽略 GPU Memory、无效 LHM Clock 过滤、Windows 动态频率回退与真实 PDH 读取；真机 `StatusCollector` 烟测确认 LHM 加载后 GPU 负载与 8 核动态频率正常输出。
- **1.29 发布验证：** PyInstaller 构建成功（`dist\DeepLink\DeepLink.exe` 8,933,656 字节；构建前确认 `dist\DeepLink\DeepLink.sys` 不存在）。ISCC 编译 `DeepLink-Setup-1.29.exe` 成功（110,780,296 字节，ProductVersion 1.29，FileVersion 1.29.0，SHA256 `E1E6E19C6F5077C4085DAF067568EFA985FB2419C8D9DF01F0EDD7D132D0CD74`）；包含 9 种安装语言和两份 README。隔离打包烟测：light 初始 status/audio 为空，full 加载后 8 核动态频率约 3860–3989 MHz、GPU 负载 10.1%、sensorsOk=true。live 已更新到 1.29（验证环境无法实际运行管理员安装器，为手工复制并更新 HKCU 版本登记）；配置保留端口 8555、配对码 9705、麦克风 `out-26`、延迟/码率 40/128/80/320。live 实测 `/api/state?light=1` 返回版本 1.29 且初始 status/audio 为空；`full=1` 后 8 个逻辑核心动态频率约 3853–3937 MHz、AMD RX 6650 XT 负载约 11.8%、温度 45.0、sensorsOk=true；空闲回收后进程会按设计自动重启（PID 6056→6992）。首次 1–2 秒用 psutil 基准 3300 MHz 属预期。
- 版本号 1.29。

## 1.28（上一版）

- **第二步：按功能独立启停音频/状态链路。** 将原来“一次启动全部音频组件”的运行时拆成麦克风组（接收播放器与本机试听）和扬声器组（采集、广播与混音）；麦克风开关只启动麦克风组，手机声音/混音只启动扬声器组，关闭对应开关或设备断开后停止并释放组件。本机试听只在麦克风开启且设置启用时运行；状态采集（CLR/LibreHardwareMonitor）改为按需加载，/api/state?full=1 或手机开启状态监视时启动，约 8 秒没有续租且无状态监视后自动停止。摄像头仍保持独立生命周期。为兼容旧客户端与测试，/api/state 不带参数仍保持完整状态；浏览器页面改为显式使用 `?light=1` 和 `?full=1`。
- **第三步：默认托盘模式的空闲进程回收与配对会话交接。** 即使组件已停止，WebRTC、音频库和 CLR 仍会留在 Python 进程里。默认托盘模式在媒体组件、摄像头、状态租约全部空闲约 12 秒后，自动启动一个新的服务进程并关闭旧进程以回收这些库；新进程沿用原实例号、端口和数据目录，跳过启动随机化与首条托盘提醒，并交接配对会话（会话 cookie 名和会话表通过受限环境变量传递，旧会话过期仍会被清理）。浏览器页面会在短暂断连后自动重连，已配对设备无需重新输入配对码。`--window` 和 `--no-window` 模式不自动回收，避免打断窗口测试和脚本化场景。
- **前端配合：** 高级设置或手机状态监视需要的完整状态现在会持续显式请求以续租，关闭后自动回到轻量请求；关闭最后一个媒体功能时会停止旧 PC 连接且不再发送空 offer，PC 失败重连也会检查是否仍有媒体功能。加载动画继续在需要时才显示。
- **验证：** `python -m compileall -q server main.py gui` 通过，`tests/js_check.py web/app.js` 和 Node `--check` 通过。改造过程中既有回归全部通过：`tests/disconnect_alert_test.py` 44 项、`tests/audio_settings_test.py` 29 项、`tests/ws_sync_test.py` 39 项、`tests/camera_switch_test.py`、源码浏览器回归 `web_audio_test.py`、`web_pair_test.py`、`web_remote_pair_test.py`、`web_small_screen_test.py` 30 项、`web_ipad_test.py`。源码生命周期探针确认：仅打开控制台保持 light；打开高级设置才加载状态，关闭约 8 秒后释放；设备页开启麦克风才建立音频链路，关闭后 PC 连接关闭且不再重建空连接。生命周期单元检查通过（无功能不加载、麦克风/扬声器互不启动、空闲回收门槛、会话交接与过期清理）。最终 1.28 打包实例 #16 通过 `tests/web_audio_test.py` PASS 27 checks；实测完整状态触发后自动进程回收（约 20 秒一次，配对码 2768），交接 1 个远程配对会话，重启后原 cookie 会话仍有效，轻量空闲约 50.6 MB 工作集/33.6 MB 私有内存。
- **1.28 发布验证：** ISCC 编译 `DeepLink-Setup-1.28.exe` 成功（110,772,344 字节，ProductVersion 1.28，FileVersion 1.28.0，SHA256 `6C1E164326EBC2FC351D1C0EBD394B0FC8AD074F70E47D6790B1A5979EC21A6F`；日志确认未包含 `DeepLink.sys`）。live 已更新到 1.28（`server.version=1.28`，`D:\app\DeepLink`；验证环境无法实际运行管理员安装器，为手工复制并更新 HKCU 版本登记），配置保留端口 8555、配对码 9705、麦克风 `out-26`、延迟/码率 40/128/80/320；重启后轻量空闲 49.6 MB WS/33.1 MB 私有，`/api/state?light=1` 的 status/audio 均为空。限制：`--window`/`--no-window` 不自动回收；开着麦克风/摄像头等媒体功能期间仍会持有相关重型库，等全部关闭并空闲后才回收。
- 版本号 1.28。

## 1.27（上一版）

- **第一步：打开麦克风后内存飙升的根因修复。** 以前一开麦克风内存就从 35MB 左右跳到约 300MB，排查确认主要不是音频缓冲或虚拟摄像头，而是 `numpy` 的 OpenBLAS 在 8 核机器上默认按核数建线程池，导入时额外预留约 225 MB 私有内存。v1.27 在 `main.py` 和 `server/__init__.py` 中、在 `numpy` 加载之前设置 `OPENBLAS_NUM_THREADS=1`、`OMP_NUM_THREADS=1`；音频/摄像头链路不做 BLAS 矩阵运算，不影响功能。源码对照：完整状态私有内存 289.2 MB → 64.2 MB；打包版 1.27 轻量空闲 51.6 MB WS/35.0 MB 私有，完整状态 196.7/69.1，headless Edge 开启麦克风+手机声音回归峰值 220.5/111.2，两路摄像头回归峰值 261.9/147.1。1.26 完整状态为 388.9/282.6。
- **第二步/第三步尚未实现。** 已加载的音频/状态/WebRTC 运行时在关闭功能开关、关闭控制台或断开设备后仍不会自动卸载，需要重启回收；按开关分别启停音频子链路（麦克风、手机声音）和视频链路，必要时用独立进程回收 WebRTC/状态库，留待下一步。摄像头服务本身仍按需启动并在视频轨道结束后自动关闭（1.26 起）。
- **验证：** `python -m compileall -q server main.py` 通过；源码 1.27 `tests/web_audio_test.py` PASS 27 checks（峰值私有 106.3 MB）；打包版 1.27 在隔离数据目录/证书下 `tests/web_audio_test.py` PASS 27 checks、`tests/camera_switch_test.py` PASS（清理后在线设备为空）。1.26 的完整回归记录见下节。
- **1.27 发布验证：** ISCC 编译 `DeepLink-Setup-1.27.exe` 成功（110,776,525 字节，ProductVersion 1.27，FileVersion 1.27.0，SHA256 `9610167A019DF0C11CEF202AC7847AFB7C83E1BCF44FBE921EF9C1F4683BB7FD`；日志确认未包含运行烟测生成的 `DeepLink.sys`）。本机 live 已更新到 1.27（`server.version=1.27`，`D:\app\DeepLink`；验证环境仍无法实际运行管理员安装器，为手工复制并更新 HKCU 版本登记），配置保留端口 8555、配对码 9705、麦克风 `out-26`、延迟/码率 40/128/80/320；重启后轻量空闲 49.7 MB WS/33.2 MB 私有，`/api/state?light=1` 返回空作用域。真实开启麦克风的效果仍需用户在 live 上确认（打包版 1.27 回归实测麦克风+手机声音峰值 111.2 MB 私有）。
- 版本号 1.27。

## 1.26（上一版）

- **内存再优化：打开控制台或仅连接设备不再拉起完整运行时。** `/api/state` 默认仍返回完整数据以兼容现有 API/测试；新增 `?light=1` 供浏览器常态轮询，`?full=1` 显式加载完整状态。无运行时返回 `status=null`、`audio=null` 和摄像头空态；`/api/status`、`/api/sensors`（新增 `available:false`）不再触发运行时。PC 观察者连接、设备 hello 和 legacy 设备通道都不再强制初始化音频/状态/摄像头组件；PC“高级设置”与手机“状态监视”按需加载完整状态。关闭控制台/仅断开设备后若已加载过完整运行时，仍需重启回收。
- **摄像头服务独立按需生命周期。** `CamHub` 从重型 `_Runtime` 分离；有摄像头轨道时才创建摄像头服务，所有轨道结束约 0.5 秒后自动 `close()`，关闭摄像头不影响音频；快照/视频流接口不再为了响应请求去加载其他运行时；退出时也会关闭；虚拟摄像头仍只在需要时开启。
- **WebRTC 重媒体层延迟到首个 offer。** 新增 `server/rtc_media.py` 集中 aiortc/numpy 媒体类，`server/webrtc.py` 保留轻量 `DevicePeer`，通过模块级按需加载/兼容层延迟导入；设备仅 hello 时不再加载 `aiortc`/`numpy`。
- **加载动画。** 完整状态加载（打开高级设置、手机开启监控）显示“正在加载…”转圈提示（超过约 180ms 才显示，避免闪烁）；摄像头区域等待画面时也显示转圈；9 种界面语言补充文案。浏览器音频/摄像头设置控件只提交改动字段并合并设置，不再一次性 POST 全部设置，避免受限权限下 `autostart` 写入失败导致 `POST 失败 /api/settings` 500。
- **实测（1.26 打包版、隔离数据目录、已有证书和配置、`--no-window` 轻量服务）：** 空闲工作集约 **45.8 MB**（私有 33.1 MB）；请求 `/api/state?light=1`、`/api/sensors`、`/api/status` 以及假设备 WebSocket 仅 hello（无功能）后保持约 **45.8–45.9 MB**（私有 33.1 MB）；请求 `/api/state?full=1` 加载完整状态后工作集约 **388.9 MB**（私有 282.6 MB）。源码探针确认：轻量控制页无 runtime；打开高级设置转圈提示出现并在加载完成后消失；模拟设备仅连接时内存平稳；摄像头区域转圈在启用/关闭摄像头时出现/隐藏。1.25 同口径：空载 48.4 MB，但任何 `/api/state` 后约 413.8 MB，接入设备后约 433.8 MB。
- **验证：** `python -m compileall -q server main.py` 通过；Node 语法检查 `web/app.js`、`web/i18n-data.js`、`web/i18n.js` 与 `tests/js_check.py web/app.js` 通过；`tests/disconnect_alert_test.py` 44 项通过；`tests/audio_settings_test.py` PASS 29/0；`tests/ws_sync_test.py` PASS 39/0；`tests/camera_switch_test.py` PASS（摄像头服务自动终止，清理后在线设备为空）；浏览器 CDP：`web_pair_test.py` PASS、`web_remote_pair_test.py` PASS、`web_small_screen_test.py` PASS 30 checks、`web_ipad_test.py` PASS、`web_audio_test.py` PASS 27 checks；导入探针确认 `server.webrtc` 无非延迟导入 `aiortc`/`numpy`，设备 hello 后源码进程 45.5→45.6 MB（1.25 同场景 71.6 MB WS/296.9 MB private）。
- **1.26 发布验证：** PyInstaller 重建 1.26 dist 成功（DeepLink.exe 8,916,104 字节；打包版首轮回归发现摄像头进程 `No module named 'PIL'`，在 `deeplink.spec` 的 hiddenimports 固定加入 `PIL`/`PIL.Image` 后修复）。隔离复制 live 配置/证书的打包版 1.26 回归：`tests/web_audio_test.py` PASS 27 checks、`tests/camera_switch_test.py` PASS（摄像头服务自动终止，清理后在线设备为空）。ISCC 重编译 `DeepLink-Setup-1.26.exe` 成功（110,763,906 字节，ProductVersion 1.26，FileVersion 1.26.0，SHA256 `A6CC875836D0B87CA0288735DD63183AA633F3F244B434E0A0B13C3465C87161`；日志确认不含运行烟测生成的 `DeepLink.sys`）。本机 live 已更新到 1.26（`server.version=1.26`，`D:\app\DeepLink`；验证环境仍无法实际运行管理员安装器，为手工复制并更新 HKCU 版本登记），配置保留端口 8555、配对码 9705、麦克风 `out-26`、延迟/码率 40/128/80/320 和多实例模式；重启后轻量空闲工作集约 48.2 MB（私有 33.1 MB），`/api/state?light=1` 返回空作用域，说明未加载完整运行时。
- 版本号 1.26。

## 1.25（上一版）

- **内存优化：默认改为轻量托盘模式。** 不加参数启动时不再创建 WebView2 桌面窗口和悬浮窗，只运行本地 HTTP/HTTPS 服务与一个原生 Win32 托盘图标（双击或右键菜单在默认浏览器打开控制台，托盘菜单可退出；启动时显示一次提示气泡）。原来的桌面窗口和悬浮窗保留为 `--window` 启动模式，命令行原有参数保持可用；`--no-window` 用于仅后台服务。这个改动把“启动后待机”的内存从 400+MB 降下来，代价是默认启动不再自动弹窗口。
- **按需加载重型运行时。** `server/app.py` 顶层不再导入 aiortc、音频/摄像头设备和状态采集模块；`Server.__init__` 不再创建音频播放器、环回采集、虚拟摄像头、Mix/Monitor 播放器和 LibreHardwareMonitor 采集线程，这些改为首次真正需要时由 `ensure_runtime()` 创建（`broadcaster/player/capture/cam/status/mix/monitor` 属性首次访问时按需创建）。WebRTC 模块与 ICE 解析在设备 WebSocket 握手/候选地址处理时才导入；证书模块把 `cryptography` 导入延后到确实需要生成/重签证书时。托盘的“打开控制台”、设备接入、查看状态/传感器、音频设备选择等会按需加载运行时。
- **断连提醒适配轻量模式。** 默认托盘模式下，设备/音视频连接异常断开时弹出托盘气泡并播放 Windows 自带提示音（轻量模式没有任务栏按钮可闪烁）；`--window` 模式仍保持原来的任务栏闪烁+声音。开关仍是高级设置里的“连接异常断开时提醒”，默认开启。
- **实测（1.25 打包版、D:\app 测试目录、已有证书、隔离数据目录）：** 轻量托盘空闲时工作集约 **48 MB**（1.25 实测 48.4 MB，私有 33.5 MB / USS 30.8 MB；1.24 构建同代码实测 47.9 MB），首次启动（生成自签证书）约 **55.0 MB**；打开控制台并请求 `/api/state` 后工作集约 **413.8 MB**，模拟接入设备后约 **433.8 MB**。控制台/设备会按需加载完整音频/状态/摄像头运行时；当前版本在关闭控制台、断开设备后不会自动卸载，需从托盘退出并重新启动才能回到约 48 MB 的轻量待机。`--window` 模式仍加载 WebView2 和完整运行时，空闲内存较高。以上为工作集/私有内存指标，任务管理器显示口径可能略有不同。
- **验证：** `python -m compileall -q server main.py gui` 通过；`tests/disconnect_alert_test.py` 44 项通过；PyInstaller 打包后的轻量托盘模式烟测通过（启动→托盘图标→打开/关闭、`/api/state`、模拟设备断开→托盘气泡/提示音、退出码 0）；源码与 `--window` 回退路径在低完整性开发工作区受限，正式 D:\app 路径验证正常。
- **1.25 发布验证：** PyInstaller 重建 1.25 dist 成功（DeepLink.exe 8,911,488 字节，`dist\DeepLink\DeepLink.sys` 不存在）；ISCC 编译 `DeepLink-Setup-1.25.exe` 成功（110,756,385 字节，ProductVersion 1.25，FileVersion 1.25.0，SHA256 `412F5C8A013E2E314BC36314A668A522C43955C7C50ECBE25B5B94B1D79B1131`）；live 已升级到 1.25（`server.version=1.25`、`disconnectAlert=true`、端口 8555/8556、旧端口/配对码 `9705`/音质 `128` 保留），启动日志显示“轻量托盘已启动”且无 WebView2 子进程；测试期间已有手机在重启后自动重连并恢复 speaker WebRTC 链路。验证环境未以管理员身份运行，仍无法实际运行安装器，live 为手工复制并更新 HKCU 版本登记。
- 版本号 1.25。

## 1.24（上一版）

- **新增：设备/音视频连接异常断开提醒（仅电脑端）。** 已连接设备的 WebSocket / 旧浏览器设备通道异常断开时，或 WebRTC 音视频连接进入 `failed`、`disconnected` 后持续超过宽限期时，Windows 主窗口在任务栏闪烁并播放 Windows 自带提示音（`MessageBeep`）。默认开启，可在「高级设置 → 连接异常断开时提醒」关闭；主动踢出、一对一顶替设备、legacy 主动离开和程序正常退出不会误报；同一设备 30 秒内去重；WebRTC `disconnected` 有 5 秒宽限期，恢复连接则取消提醒。主窗口已关闭到托盘时仍会响铃；任务栏闪烁需要主窗口在任务栏有按钮。仅电脑端提醒，手机端断开后通常已无法收到提示。界面与 9 种语言同步新增文案。
- **验证：** `tests/disconnect_alert_test.py` 通过 44 项检查（设置默认值/持久化/API 映射、服务端回调/冷却/开关/关闭、legacy 与现代设备 close 的 expected 逻辑、WebRTC failed 与 disconnected 宽限/恢复、WindowManager 闪烁/系统音 mock、前端开关与 9 语言数组对齐）；`python -m compileall -q server main.py gui` 通过；Node 语法检查 `web/i18n.js`/`web/i18n-data.js`/`web/app.js` 通过；`tests/js_check.py web/app.js` OK。
- **1.24 发布验证：** 源码窗口模式烟测（端口 8895）与 PyInstaller 1.24 打包后的窗口模式烟测（端口 8896，隔离数据目录）均通过：日志记录服务端“设备异常断开提醒”和窗口“异常断连提醒”，无主窗口句柄未就绪/FlashWindowEx 未生效/任务栏闪烁失败警告（实际可见闪烁和可听提示音未人工观察）；ISCC 重编译安装包成功（110,736,022 字节，ProductVersion 1.24，SHA256 2538F1C86BBE9626D5151CEE338C08E234B256A51293C12E43F5BE22F8DEDB34）；本机 live 已更新到 1.24（`server.version=1.24`、`disconnectAlert=true`、端口 8555/8556），旧配置端口/配对码/音质参数保留。验证环境仍无法通过 UAC 实际运行安装器，live 为手工复制并更新 HKCU 版本登记；真实 iPhone 息屏断开尚未实测，托盘隐藏时没有任务栏按钮可闪烁（仍有声音）。
- 版本号 1.24。

## 1.23（上一版）

- **新增：配对验证与远程访问保护。** 远程访问在配对前只能打开静态页面并提交配对码；除 `/api/pair` 外的 `/api/*` 一律返回 401，配对成功后颁发 HttpOnly 会话 Cookie（按实例和进程隔离，30 天空闲过期），同一远端 IP 5 分钟内最多允许 8 次失败（超限返回 429）。未配对客户端不接收设备列表、电脑状态、音频或摄像头数据；配对码错误不再泄露设备信息。原有的 WebSocket hello 配对方式保持兼容，供旧客户端使用。
- **兼容：iPhone 5c / iOS 10.3 等旧浏览器可用 HTTPS 轮询配对。** 对于无法建立 WebSocket（自签证书下的旧 Safari）、缺少 `AbortController`/`Promise.finally` 或没有 WebRTC 的设备，客户端改用 `POST /api/device/register|poll|leave` 轮询设备通道，配对后仍可查看设备列表、电脑状态和监控面板；服务器同时拒绝旧浏览器对麦克风、扬声器、摄像头和防睡眠功能的开启请求。已用 headless Edge 模拟无 WebSocket/旧 API 和 320px 小屏通过验证，但未在真实 iPhone 5c（iOS 10.3）上实测；真机上的 Safari 仍因不支持 WebRTC 而无法使用实时音视频。
- **新增：同一台电脑多实例运行。** 默认启动会自动占用 1–16 号中第一个空闲实例；实例 2 起使用独立的 `%LOCALAPPDATA%\DeepLink-N` 配置目录、窗口标题带 `#N`，端口冲突时自动换用可用端口，互不影响。可用 `--instance N` 指定实例，`--multi` 是测试用跳过单实例锁的选项。 
- **新增：设置项。** 高级设置增加对外显示 IP（自动或当前局域网 IP，只影响展示/访问地址，不改变实际监听网卡）、4 位数字配对码修改、立即随机 IP/端口/配对码、每次启动时自动随机（默认关）、开机自启（默认关，写入当前用户 `HKCU\...\Run`）、关闭主窗口最小化到右下角托盘（默认开，原生窗口关闭事件 + WinForms NotifyIcon；托盘右键可退出）。配对码修改后现有已配对会话保持有效，服务重启后需使用新码；所有新设置默认保持最低风险，并保留已有配置文件中未修改的值。安装器只替换程序目录，不删除 `%LOCALAPPDATA%\DeepLink` 下的个人设置。开机自启的注册表写入已在测试环境尝试，但被当前权限/策略拒绝，需在正常用户环境中再次验证。
- **新增：应用界面多语言与安装器语言选择。** 高级设置可选择 `window.DeepLinkI18n` 驱动的界面语言：自动（跟随浏览器/系统语言）、简体中文、繁體中文、English、日本語、한국어、Español、Français、Deutsch、Русский；纯静态 `web/i18n-data.js` + `web/i18n.js`，不引入运行时网络依赖，保持旧 Safari 可解析的语法。安装向导支持 9 种语言，简体中文排最前，按 Windows UI 语言默认选择，且每次显示选择页、不沿用上次安装语言。新增 `README-新手指南.md`，安装包会随 `README.md` 一起放入程序目录。
- **传输与隐私说明：** 页面/信令继续使用自签 HTTPS，音视频使用 WebRTC 自带的 DTLS-SRTP 加密；不新增会改变音质的加密层。配对与会话是基于局域网自签证书的简单防误用措施，不替代可信局域网假设，不建议把服务端口转发到外网。
- **验证：** `tests/web_pair_test.py` PASS、`tests/web_remote_pair_test.py` PASS、`tests/web_small_screen_test.py` PASS 30 checks；界面语言切换与自动语言（en/ja）在 headless Edge 中验证通过；`tests/js_check.py web/app.js` OK，Node 语法检查 `web/i18n.js`/`web/i18n-data.js`/`web/app.js` 通过，`python -m compileall -q server main.py gui` 通过。PyInstaller 重建 dist 后在隔离数据目录做烟测：1.23 的 `/api/state` 返回 server.version=1.23，`/i18n-data.js` 与 `/i18n.js` 返回 200；用 v1.22 live 配置启动时，所有旧配置键均保留，新增的 `public_ip`、`randomize_on_start`、`autostart`、`minimize_to_tray`、`language` 补齐默认值。ISCC 编译 1.23 安装器成功（exit 0，9 种安装语言，README.md 与 README-新手指南.md 已打包）。真实 iPhone 5c/4s、实际安装引导/语言选择界面与覆盖安装流程（验证环境未以管理员身份运行，无法通过 UAC 运行安装器）及开机自启注册表写入仍需在目标管理员环境实测。
- 版本号 1.23。

## 1.22（上一版）

- **改进：iPhone 5c / 4s 等 320px 超小屏配对界面。** 新增超窄屏专用顶栏布局：用 margin 代替旧 Safari 不支持的 flex `gap`，配对码输入框独占整行，输入字号改为 16px（避免 iOS 聚焦自动放大导致错位），主内容区与面板收紧间距；顶栏增加 `-webkit-sticky` 回退，`inset` 改为四方向偏移，`env()` 与 `aspect-ratio` 增加降级规则，超小屏下取消配对框入场动画。320×568 与 320×480 视口验证配对输入和「验证」按钮可见、中心命中且无横向溢出。
- **修复：iPhone 5c（iOS 10.3）配对码输入框不出现。** 根因线索：iOS 10.3 没有 `AbortController` 与 `Promise.finally`，旧 `pollState()` 请求 `/api/state` 直接抛错被吞掉，且没有 WebRTC 时 `doSync()` 会在 `new RTCPeerConnection` 处崩溃；如果 WebSocket 也未连接，配对框永远不显示。`web/app.js` 新增带超时降级的 `fetchTimeout()`（有 AbortController 时照旧取消，没有则用 Promise.race），`syncMedia()` 去掉 `.finally` 改用双回调，`doSync()` 先检测 `RTCPeerConnection`，不支持的设备会提示「当前系统不支持实时音视频（需 iOS 11+ 或现代浏览器），配对、状态和监控仍可使用」并自动关闭麦克风/摄像头/扬声器开关。配对框显隐改用 add/remove class。
- **兼容性边界：** iPhone 5c 最高 iOS 10.3，Safari 10.3 不支持 WebRTC，因此可正常配对、显示连接状态与监控/状态页，但不能使用麦克风/摄像头/外放（这些需要 iOS 11+）；iPhone 4s 最高 iOS 9.3.6，Safari 9 不支持当前前端使用的 async/await、fetch，真机无法运行当前脚本（本次只完成 320×480 的布局适配；如需 4s 真机接入需另做 legacy 极简页）。本机只通过 Chromium 模拟 320px 视口与缺失 API 验证，未在真实 5c/4s WebKit 上实测。
- **验证：** 新增 `tests/web_small_screen_test.py`，PASS 30 checks（5c/4s 布局、缺 AbortController+WebSocket 时靠轮询显示配对框、缺 AbortController+RTCPeerConnection 时端到端配对成功且媒体开关提示回退）；`tests/web_audio_test.py` PASS 27、`tests/web_pair_test.py` PASS、`tests/web_ipad_test.py` PASS、`tests/web_mac_probe.py` 通过、`tests/ws_sync_test.py` PASS 39/0、`tests/audio_settings_test.py` PASS 29/0、`tests/camera_switch_test.py` PASS（非目标设备持续推流 8 秒 RSS +1.9 MB / +0.0 MB）、`tests/obs_retry_test.py` PASS 16、`tests/js_check.py` OK、`python -m compileall -q server` OK。
- 版本号 1.22。

## 1.21（上一版）

- **新增/修复：麦克风与扬声器输出的音质、延迟分别可调。** 旧版 `latency_ms` / `opus_kbps` 只保存但不参与音频链路；现在四项设置全部生效：
  - 麦克风上传（设备浏览器 → 电脑）：`opus_kbps`（默认 192，界面 96–510 kbps）通过浏览器 `RTCRtpSender.setParameters()` 设置发送码率，修改后立即作用于现有发送器；`latency_ms`（默认 60，20–300ms）控制电脑端麦克风播放缓冲。
  - 扬声器输出（电脑 → 手机/Mac）：新增 `speaker_kbps`（默认 256，界面 96–510 kbps）与 `speaker_latency_ms`（默认 80，20–300ms）。服务端用可配置 Opus 编码器替换 aiortc 固定 96 kbps/voip 默认值（改为设置的码率 + `application=audio`），并按扬声器缓冲限制发送广播队列帧数；浏览器在支持时设置 `playoutDelayHint` / `jitterBufferTarget`。切换扬声器设置后设备自动重协商。
  - 高级设置拆成麦克风音质/缓冲、扬声器输出音质/缓冲四项；设置通过 WebSocket 广播给已连接设备，`welcome` 也带完整 settings，避免首次同步使用旧默认值。
  - 兼容性：麦克风码率依赖浏览器 `RTCRtpSender` 能力，不能设置时提示并沿用浏览器默认值；播放延迟提示按引擎特性检测。本机仅用 Edge/Chromium 模拟 Mac 验证，真实 Safari/WebKit 与 Firefox 未实测。
- **验证**：`tests/audio_settings_test.py` PASS 29 / 0 failed（设置 API/WS 广播、范围钳制、AudioPlayer 缓冲、TunableOpusEncoder 实测 96→约 85.0、256→237.1、510→478.3 kbps、DevicePeer.handle_offer 编码器注入与队列）；`tests/web_audio_test.py` PASS 27 checks（模拟 Mac UA 的 headless Edge：四个控件、主控/设备同步、真实 WebRTC 连接、麦克风 maxBitrate 192k→320k、扬声器缓冲 80→120ms 触发重协商）；`tests/obs_retry_test.py` PASS 16；`tests/ws_sync_test.py` PASS 39 / 0；`tests/web_ipad_test.py` PASS；`tests/web_pair_test.py` PASS；`tests/camera_switch_test.py` PASS（非目标设备持续推流 8 秒 RSS +1.8 MB / +0.1 MB）；`tests/web_mac_probe.py` 通过；`tests/js_check.py` OK。
- 版本号 1.21。

## 1.20（上一版）

- **移除蓝牙 / 2.4G 外设电量读取，只保留主机与被控设备电量。** 删除 `server/batteries.py` 的 BatteryScanner（XInput、Windows.Devices.Power、WinRT BLE GATT 扫描），`/api/state` 不再返回 `peripherals`，电量面板、悬浮窗中的外设电量区和 `winsdk` 依赖一并移除。主机电脑自身的电池（`server/status.py` 的 `pcBattery` / 界面“电脑电池”）与已连接设备通过浏览器上报的 `battery` / `batteryNote`（如 iPadOS 不提供电量）保持不变。原因：手柄、鼠标、耳机等 2.4G / 经典蓝牙设备大多不提供通用电量接口，原扫描代码还存在 WinRT 调用错误。
- **修复：Mac / 其他桌面浏览器作为被控端接入时功能开关点不动。** 根因：功能卡片的可见轨道是 `<span class="track">`，包在 `<span class="switch">` 内，透明 checkbox 通过绝对定位覆盖轨道；旧 CSS 只有 `inset:0` 而没有显式宽高，Safari/WebKit 会按 checkbox 固有尺寸布局，点击轨道中央落在没有点击行为的 `<span>` 上。现在给 `.switch input` 显式设置 `width:100%; height:100%`，所有卡片、设备行和配对开关共用这套样式。验证：`tests/web_mac_probe.py`（Edge CDP 模拟 Mac UA、强制 `maxTouchPoints=0`，真实派发鼠标点击）确认 Mac 页面 `os=macos`、开关可切换并同步服务器 features，PC 控制界面点击目标设备开关也生效；真实 Safari 环境未在本机复测，更新后请刷新 Mac 浏览器页面一次。
- **回归**：`tests/ws_sync_test.py` PASS 39 / FAIL 0；`tests/camera_switch_test.py` PASS（非目标设备持续推流 8 秒时 RSS +1.8 MB / +0.2 MB）；`tests/web_ipad_test.py` PASS；`tests/web_pair_test.py` PASS；`tests/obs_retry_test.py` PASS（16 项）；`tests/js_check.py` OK。
- 版本号 1.20。

## 1.19（上一版）

- **修复：OBS 虚拟摄像头偶尔读不到，失败后长时间无法恢复。** 根因：`CamHub._maybe_vcam()` 的 `_obs_tried` 标记在任意一次启动/送帧失败后就会永久禁止重试；失败时旧虚拟摄像头句柄也没有释放，切换到已有视频轨的新控制对象时又会保留这份失败状态，所以一次失败后即使 OBS 已恢复、摄像头还开着也不会再出现画面。现在：OBS 启动或送帧失败时先关闭并释放句柄，再按 1/2/4/8/10 秒退避自动重试（不永久放弃）；恢复成功会记录「OBS 虚拟摄像头已恢复输出」，启动失败与发送失败分别记录原因；分辨率变化先关闭旧输出、约 0.3 秒后按新尺寸重开；切换控制对象或当前目标接入新摄像头轨时重置重试计时。测试：新增 `tests/obs_retry_test.py`，用假 pyvirtualcam 验证启动失败、发送失败、退避期间不重复尝试、分辨率变化和目标切换重置重试（16 项通过）。
- **修复：手机只输入配对码、不点“验证”/不按回车也会自动确认并连接。** 根因：服务端校验收到的配对码后，在 `pairRequired` 时立即关闭 WebSocket；手机端 3 秒后自动重连，而 `sendHello()` 会读取输入框中尚未确认的码，于是输入后放着等自动重连就会被当成手动提交；另外收到 `pairRequired` 时还有一次 600ms 的自动重试。现在：自动重连只发送用户确认过并保存的 `state.cachedCode`；收到 `pairRequired` 后设置配对锁、停止自动重连并显示“等待验证”，同时清除失效缓存；只有点击「验证」或按 Enter 才发送输入框里的码；配对成功后才把确认过的码写入 localStorage。输入框的 `input` 事件仍只做数字过滤，绝不自动提交。测试：新增 `tests/web_pair_test.py`，验证只输入未确认 5 秒不会发送 hello/不会上线，点击「验证」后才接入。
- **回归**：`tests/ws_sync_test.py` PASS 39 / FAIL 0；`tests/camera_switch_test.py` PASS（非目标设备持续推流时 RSS 仅 +1.8 MB、+0.3 MB）；`tests/web_ipad_test.py` PASS；`tests/js_check.py` OK。
- 版本号 1.19。

## 1.18（上一版）

- **修复：iPad（iPadOS 桌面 UA）被识别成 macOS，并可能显示成“主控/控制对象”。** 根因：iPadOS 13+ 的 Safari 默认使用 Macintosh 桌面 UA，旧检测只按 UA 判断，于是把 iPad 当 macOS；同时手机/平板端设备卡仍把“当前控制对象”写成“主控”，且旧 localStorage 的 master 角色或 `?view=pc&role=master` 仍可能让页面进入主控界面。现在：① `detectOS()` 把 `Macintosh + navigator.maxTouchPoints > 1` 判为 `ipados`，设备卡显示 iPadOS，默认名为 `iPad-xxxx`；旧自动名 `手机-xxxx` 升级后自动迁移为 `iPad-xxxx`。② 手机/平板固定为被控端，`isPC`、角色记忆和 URL 里的 `view=pc/role=master` 全部忽略并清理；设备关系文案改为「电脑控制中」「本机 · 被控端（电脑当前控制本机）」，不再把被控端标成“主控/控制对象”。
- **改进：iPad 读不到电量时给出明确原因。** iPadOS 浏览器不提供 `navigator.getBattery()`（Battery Status API），旧界面只能显示“电量未知”；现在被控端遥测会上报 `batteryNote`（如“iPadOS 不向网页提供电量”），电脑端设备卡、电量条和状态接口都会显示“电量不可读”及原因；有 Battery API 的安卓/桌面浏览器仍正常显示百分比。电量本身受浏览器限制无法从 iPadOS 网页读取，不属于程序故障。
- **修复：切换“控制对象”后，预览取景框和 OBS 画面仍停留在旧设备。** 根因：旧摄像头管道只允许第一台接入的设备占用，其他设备的视频轨被 `busy` 拒绝；且主控设备切换只更新 `primary_id`，既不消费新目标的轨，也没有把输出源切换过去。现在 `CamHub` 同时消费所有设备的视频轨（继续防止 aiortc 无界队列造成内存暴涨），只对当前控制对象的帧做 JPEG 编码并送入 MJPEG / 快照 / OBS 虚拟摄像头；手选「设为控制对象」、设备上下线、单机/多机切换都会同步摄像头目标，旧画面立即失效，预览取景框和 OBS 跟着当前控制对象切换；当前控制对象没有摄像头时明确显示未推流，不会拿其他设备画面顶替。
- **修复：前后摄切换混乱、快速切换时画面错位。** 摄像头重协商带上 `seq`，旧 answer 不会套到新 PC 上；设备端上报实际 `facingMode`（只有一个摄像头/驱动不支持时，电脑端按钮跟随真实方向并提示）；重复的 `cam-face` 不再触发无意义的重协商；同一设备重协商后的旧视频轨会被持续消费并丢弃，不再与新轨争抢或让 OBS 反复开关。
- **测试**：新增 `tests/camera_switch_test.py`（双设备切换、连续重协商、非目标轨内存监控、前后摄切换）和 `tests/web_ipad_test.py`（Edge 模拟 iPadOS 桌面 UA + maxTouchPoints、角色强制、电量不可读文案）；`tests/ws_sync_test.py`、`tests/js_check.py` 回归通过。
- 版本号 1.18。

## 1.17（上一版）

- **修复：多台设备同时开摄像头时服务端内存无上限增长，最终耗尽系统内存并拖垮整个系统（含 DSH）。** 根因：同一时刻只允许一台设备占用摄像头，第二台设备的视频轨进入 `CamHub.run_track()` 时因 `busy` 直接返回，之后不再有人消费该远端轨；但 aiortc 仍会持续解码并把每一帧放进 `RemoteStreamTrack` 内部**无界** `asyncio.Queue`，两路 720p@30 每秒可堆积约 100MB/s，十几分钟就能涨到 40GB。现在 `DevicePeer` 对所有没被本端消费的远端轨道（相机忙、功能关掉、未知类型）都会调用接收器停止（找不到接收器时退化为持续读取丢弃），不再积压解码帧（`server/webrtc.py` `_handle_track()` / `_drop_track()`）。验证：模拟两台设备同时开摄像头 18 秒，修复前服务端内存 172MB→2243MB 且断开后不回落；修复后峰值为 233MB，断开后回落到 170MB。
- 版本号 1.17。

## 1.16（上一版）

- **摄像头面板改版：用实时快照预览替换「OBS 检测中…」。** 原来「摄像头」面板右上角只显示 OBS 注册状态、预览区走 MJPEG 流，流不可用时只有一个「无画面」占位；现在预览区改为每秒刷新的快照（`/api/cam/snapshot.jpg`，1.2 秒一次），有画面就显示并更新时间戳，没画面显示占位并自动重试；右上角保留「推流中 W×H @ fps · OBS 虚拟摄像头已启用」或「未推流」信息。同时删掉了原来单独的「摄像头快照」面板（功能已并入摄像头面板预览）。
- **新增：手机前后摄像头切换。** 摄像头面板加了「前摄 / 后摄」分段按钮：手机端切换本机采集（`getUserMedia` 的 `facingMode`，不支持时自动回退默认摄像头；已开着摄像头会自动重新采集并重协商），电脑端可远程切换当前被控设备的摄像头。状态会记住（`localStorage.deeplink.camFacing` + 服务端 `cam_facing`），两端同步（服务端 WS 广播 `cam-face`，`/api/devices/{id}/cam-face` 远程控制）。
- 版本号 1.16。

## 1.15（上一版）

- **修复：摄像头画面严重偏色（脸发蓝），iOS / 安卓都一样。** 根因在 OBS 虚拟摄像头送帧的通道顺序：`server/cam.py` 的 `_maybe_vcam` 把 PIL 的 RGB 图先转成了 BGR（`np.asarray(img)[:, :, ::-1]`）再交给 `pyvirtualcam`，但 pyvirtualcam 默认输入格式是 **RGB**（`PixelFormat.RGB`），于是红色通道和蓝色通道互换 → 人脸发蓝、红色变蓝。现在直接按原样送 RGB（`np.ascontiguousarray(np.asarray(img, dtype=np.uint8))`）。网页预览 / 快照 / MJPEG / `/cam` 页面走的都是 JPEG，本来就没有偏色；只有 OBS 虚拟摄像头受此影响，已修。
- **修复：电脑端左上角连接状态永远显示「已连接」。** 之前只看 WebSocket 是否连上服务器；现在电脑端改为按实际设备数显示：有被控设备时「已连接 · N 台设备」（绿色），没有设备时「等待设备接入」（青色），连不上服务器才是「未连接」（灰色）。手机端逻辑不变。
- 版本号 1.15。

## 1.14（上一版）

- **修复：OBS 的「视频采集设备」里看不到 OBS Virtual Camera（只报 `DecodeDeviceId failed`）。** 根因：OBS 33（Steam 版）把虚拟摄像头模块目录从 `<OBS>\data\obs-plugins\win-dshow\` 改成了 `<OBS>\core\win-dshow\data\`，但系统注册表（`HKLM\SOFTWARE\Classes\CLSID\{A3FCE0F5-3493-419F-958A-ABA1250EC20B}\InprocServer32`）仍指向旧路径（该目录已不存在）→ 任何程序用 DirectShow 打开 `OBS Virtual Camera` 都会 `BindToObject` 失败（ffmpeg 实测报 `Unable to BindToObject for OBS Virtual Camera`）；OBS 的 dshow 枚举会静默跳过绑定失败的设备 → 设备列表为空。而 DeepLink 的 pyvirtualcam 写入端不依赖这个注册，所以日志一直显示「OBS 虚拟摄像头已启用」、快照/MJPEG 也正常。现在：① 启动手机摄像头时新增 `server/obs_reg.py` 自动检测——注册路径失效但能在新旧布局/OBS 安装目录/Steam 库中找到 `obs-virtualcam-module64/32.dll` 时，用当前用户级注册表（`HKCU\Software\Classes\CLSID\{...}\InprocServer32`，无需管理员）把 CLSID 指向真实 DLL 并写日志；② 也可以手动以管理员身份运行 OBS 安装目录下的 `core\win-dshow\data\virtualcam-install.bat` 做全局修复。
- **新增 `/cam` 纯画面页（给 OBS 浏览器源用）**：`http://127.0.0.1:8555/cam`（`web/cam.html`，全屏黑底 + 手机摄像头 MJPEG 流，画面没来时显示提示，断开自动重连；`?fit=cover` 铺满、`?fit=fill` 拉伸）。OBS 里「添加 → 浏览器」填这个地址即可显示手机画面，不依赖虚拟摄像头。
- **README 新增「在 OBS 里用手机摄像头」章节**：方案 A（视频采集设备 → 选 `OBS Virtual Camera`，v1.14 自动修注册；没出现时手动跑 `virtualcam-install.bat`）+ 方案 B（浏览器源 → `http://127.0.0.1:8555/cam`）+ 注意事项（不要同时开 OBS 自己的「启动虚拟摄像机」，同一个虚拟摄像头只能有一个发送方）。
- 版本号 1.14。

## 1.13（上一版）

- **修复：「Mac 浏览器作为被控端进入时被识别成了主控端」。** 根因：旧版里「主控」标签表示的是「电脑端五张大开关当前控制的那台设备」（服务端 `_primary()` 默认取最近接入的设备），而不是这台设备自己的角色；所以任何新接入的电脑/手机都会被打上「主控」标签，Mac 以被控端进来自然被误认为主控端。现在：① 顶部新增「本机角色」芯片，明确显示这台设备当前是「主控端」还是「被控端」；② 设备列表与提示里的「主控/设为主控」统一改名为「**控制对象** / 设为控制对象」，含义就是「电脑端大开关控制哪台设备」；③ 电脑端大开关上方显示「控制设备: xxx」，手机端显示「本机 · 当前控制对象」或「本机：被控端（电脑端开关控制另一台）」。
- **新增：从浏览器进入的其他电脑，第一次打开先选一次角色。** 弹层给两个选项：**被控端**（像手机/平板一样接入，把本机麦克风/扬声器/摄像头给主控电脑用）或**主控端**（打开控制界面，看电脑状态、控制已接入设备、改设置）。选择记忆在浏览器本地（`localStorage.deeplink.role`），以后不再询问；可在「高级设置 → 本机角色」里随时改。规则：① 电脑端程序窗口（`?view=pc`）与主控电脑本机浏览器（本机地址访问）**不询问**，直接按主控端处理；② 手机/平板打开自动作为被控端，不询问；③ 若未来关闭「网页端主控」能力（`WEB_MASTER_SUPPORTED=false`），浏览器电脑会直接被控端接入不询问——接口已留好；④ 主控端网页仍是原来那套 `?view=pc` 控制界面（`server/app.py` 在渲染 `/` 时按访问来源注入 `window.__DEEPLINK_LOCAL__`，`web/app.js` `decideRole()`/`applyRoleChoice()`，`web/index.html` `#role-modal`、`#role-chip`、`#role-field`）。
- **监控面板（息屏显示）改版：桌面时钟效果。** 顶部「DEEPLINK · MONITOR」标签旁显示本地日期+星期；时钟改为超大数字（`#mon-ts`，`clamp(58px, 19vw, 176px)`，等宽字体、发光效果、每秒跳动），横屏/窄屏自动适配；CPU/GPU/内存/网络/风扇/频率沿用原布局。
- **新增：息屏显示自定义颜色。** 「高级设置 → 监控面板颜色」可用取色器选任意颜色（默认霓虹青 `#00e5ff`），带「恢复默认」按钮；颜色保存到 `config.json`（`monitor_color`），电脑端与手机端实时同步，监控层的时钟、标签、数值、边框发光全部跟随该颜色（`web/style.css` 的 `--mon-fg` / `--mon-fg-rgb`，`web/app.js` `applyMonitorColor()`）。
- **修复：设备卡片 / 外设电量的电池图标被拉得巨大。** `.dev-batt .batt` 与 `.peri-batt .batt` 之前没限制 SVG 尺寸（有电量数据时才暴露），已固定为 26×13（`web/style.css`）。
- 版本号 1.13。

## 1.12（上一版）

- **修复：「装完新版本后手机端行为还像旧版，刷新一下手机页面才正常」——手机浏览器缓存了旧版前端脚本。** 排查 v1.11「麦克风还是滋滋声」时发现：手机/平板页面在升级后一直跑着缓存里的旧 `app.js`（旧版 AEC 双声道采集逻辑），所以 v1.11 的修复（AEC 默认关 + 单声道采集）根本没在前端生效，手动刷新一次手机页面后立即恢复正常。根因：服务端静态资源（`app.js`/`style.css`）和页面响应没有任何 `Cache-Control` 头，手机浏览器按启发式缓存一直用旧文件。现在服务端对所有 GET 页面、脚本、样式和状态接口统一返回 `Cache-Control: no-store, no-cache, must-revalidate, max-age=0` + `Pragma: no-cache` + `Expires: 0`，并给 `index.html`/`float.html` 的资源引用加上 `?v=版本号`（服务端渲染时自动填入当前版本，`web/index.html`、`web/float.html`、`server/app.py` `_make_nocache_middleware()`、`_html()`）。以后装新版本，手机端自动加载新脚本，不用再手动刷新。
- **说明（更正 v1.11 的归因）**：v1.11 的 AEC 默认关闭 + 一次性迁移 + 开 AEC 时单声道采集修复本身是有效的（刷新后实测麦克风正常、电平 0.004 干净）；之前出现的滋滋声是旧版前端脚本（AEC 双声道）仍在运行导致。以后若升级后发现行为与更新日志不符，先确认手机页面是否刷新过（v1.12 起已自动处理）。
- 版本号 1.12。

## 1.11（上一版）

- **修复：打开「麦克风 → 电脑」后电平拉满、全是滋滋滋的杂音。** 根因：v1.10 新增的「手机麦克风回声消除（AEC）」默认开启，安卓 Chrome 在 `echoCancellation: true` 时会切到系统「语音通话」采集通道（AAUDIO_INPUT_PRESET_VOICE_COMMUNICATION），该通道按单声道+硬件语音处理工作；再叠加原来的 `channelCount: 2` + `sampleRate: 48000` 约束，在一加平板 8 代上麦克风直接输出满幅噪声。修复：① `mic_aec` 默认改**关**（`server/settings.py`），麦克风走原来的 48k 双声道原始采集；② 打开 AEC 时改为**单声道采集**（`channelCount: 1`、不强制 `sampleRate`、保持 `noiseSuppression:false/autoGainControl:false`），并在约束不被支持时退回默认采集（`web/app.js` `acquireMic`）；③ 旧配置一次性迁移：`mic_aec_ver < 2` 时强制 `mic_aec=false`（避免 v1.10 写进 config 的 `"mic_aec": true` 继续生效）；④ 高级设置里 AEC 选项/说明改为「开（实验性…单声道采集）/ 关（默认：麦克风最干净）」，并注明部分安卓设备开 AEC 有杂音时请关掉。v1.10 的环回自动跟随修复（数字回声环路）不受影响，继续有效。
- **「像笔记本一样麦克风+扬声器同时开」的用法**：默认设置下即可同时开（麦克风干净），平板外放的声学回声可通过打开 AEC 尝试压制；若开启后听到滋滋声/失真就保持关闭（戴耳机或只单开一个开关更稳）。
- 版本号 1.11。

## 1.10（上一版）

- **修复：「Windows 默认输出已经改回 NICEHCK，但手机/平板还是有回声」——环回采集的自动跟随其实没生效。** 根因：PortAudio 在进程第一次初始化时会把当时各 hostApi 的默认输出设备缓存下来；App 里环回采集线程的 PyAudio 一直活着，所以之后每 0.5 秒检测「当前默认输出」时，`pyaudiowpatch.get_default_wasapi_loopback()` 读到的仍是旧缓存（进程启动时的默认输出，比如 CABLE Input），`_resolve_target() != running_device` 永远不成立 → 界面/日志看不出任何异常，但环回始终采着旧设备，手机麦仍被采回去。现在改用 Core Audio COM（`IMMDeviceEnumerator::GetDefaultAudioEndpoint` + `PKEY_Device_FriendlyName`，`ctypes` 直接调，不新增依赖）实时读取当前默认输出/输入端点，再按名称匹配 out-N / in-N（`server/audio_devices.py`：`_default_endpoint()`、`default_render_name()`、`default_capture_name()`、`default_output_id()`、`default_loopback_id()`），COM 失败时才回退旧逻辑。已用 `IPolicyConfig::SetDefaultEndpoint` 临时切换系统默认输出做端到端验证：`系统默认输出变化，环回采集跟随切换 in-33 → in-35`，切回后 `in-35 → in-33`（`tests/probe_switch_default.py`）。
- **新增「手机麦克风回声消除（AEC）」开关**（高级设置，默认开）：手机浏览器 `getUserMedia` 的 `echoCancellation` 现在由服务端设置控制（`settings.mic_aec` / 前端 `micAec`，默认 `true`），用于「像笔记本一样麦克风+扬声器同时开」时抵消平板/手机自己外放被自己麦克风收回去的回声；戴耳机或只开麦克风可在高级设置里关掉（`server/settings.py`、`server/app.py`、`web/index.html`、`web/app.js` `acquireMic`/`applySettings`，改动后若麦克风正开着会自动重新采集并重协商）。
- **回声提示条的文字同步补充**：默认输出改回真实设备后若仍听到平板自己回声，属于声学回声，打开上面的 AEC 即可。
- 版本号 1.10。

## 1.09（上一版）

- **新增回声风险提醒（针对「没开本机试听，手机麦克风声音却从平板/手机里出来」）。** 原因不是程序回归，而是 Windows 设置：默认输出设成 CABLE Input 时，「手机麦克风 → 电脑」把手机麦播到 CABLE Input，而「电脑声音 → 手机」的环回默认跟随系统默认输出、采的正是 CABLE Input 的环回 → 手机麦声音被采回来又传给手机。现在服务端会检测「麦克风播放目标」与「环回采集端点」是否是同一块输出设备（`audio.echoRisk/echoLoopName/echoMicName`，`server/app.py _echo_info`）：是的话，功能开关下方显示琥珀色「回声风险」提示条，并说明改法（把 Windows 默认输出改回扬声器/耳机；或把该默认输出静音——实测静音不影响环回采集，电脑本机无声但手机照常有声；或只开麦克风/电脑声音其中一个）；在两端打开第二个开关时也会弹提示。高级设置「环回采集设备」说明同步补充回声说明。
- **修正说明**：`server/app.py` 的 `_state_payload()` 新增 `echoRisk / echoLoopName / echoMicName` 三个字段；前端 `renderEchoWarn()` 渲染提示条（`web/app.js`、`web/style.css` `.echo-warn`、`web/index.html` `#echo-warn`）。
- 版本号 1.09。

## 1.08（上一版）

- **修复：「手机麦克风 + 电脑声音」同时开启时，电脑声音到手机没声音（iPad/安卓都不出声，但电脑端采集电平在动）。** 根因在服务端 WebRTC 协商：手机同时开麦克风与「电脑声音 → 手机」时，offer 里有两条音频通道（第 1 条是手机→电脑的麦克风，第 2 条是电脑→手机的播放通道）。服务端添加广播音轨时直接 `addTrack()`，被 aiortc 挂到了第一条音频通道（麦克风那条）上，结果 answer 里手机要收声音的那条通道变成 `inactive`，服务端根本没有往它发数据 → 手机自然听不到；只开「电脑声音 → 手机」不开麦克风时是正常的。现在改为在 offer 里挑出客户端声明为 recvonly 的那条音频通道，把广播音轨挂上去并设为 sendonly（`server/webrtc.py` `handle_offer`）。已用与浏览器同结构的 offer（麦克风 sendonly + 电脑声音 recvonly）验证：模拟手机收到 589 帧远端音频；只开电脑声音的单通道场景不受影响。
- **测试改进**：`tests/fake_phone.py` 的 offer 结构改成与浏览器 `web/app.js doSync` 完全一致（麦克风/摄像头 sendonly、电脑声音单独 recvonly），避免以后测试再漏掉这类多 m-line 协商问题（`tests/audio_link_test.py` 的「手机端收到电脑声音」用例从此可覆盖该回归）。
- 版本号 1.08。

## 1.07（上一版）

- **修复：「电脑声音 → 手机」没声音（iPad/手机连上后听不到电脑声音）。** 根因：之前「环回采集设备」固定成创建配置时的那条系统默认输出；把 Windows 默认输出改成 VB-CABLE 后，旧配置还采着原来的扬声器通道（无声），自然传不出电脑声音。现在环回默认改为「自动（跟随系统默认输出）」：改了 Windows 默认播放设备后自动跟着换，并每 0.5 秒检测一次默认输出变化；旧配置里的固定环回值会自动迁移为自动；只有你在高级设置里手选具体环回设备时才固定。
- **新增「本机试听 · 测手机麦克风」**（电脑端主页，混音面板下方）：打开开关后，手机麦克风的声音直接在本机扬声器/耳机播放出来，方便确认麦克风输入是否有效。试听输出默认「自动」= 首选真实扬声器/耳机（避开虚拟声卡和 CABLE，防止试听声音又灌回虚拟麦克风造成回声），也可手动选输出设备。
- **修复：手机麦克风 → 电脑的声音失真/发闷（隐藏已久）。** 收到的 WebRTC 音频帧是 s16 整型数据，之前直接当 float32 送给播放器，且立体声交错缓冲被按"平面声道"错误拆开，实际播到 CABLE Input 的是严重失真/爆音的波形。现在统一在 `server/webrtc.py` 的 `frame_to_pcm()` 里做正确解交织 + 归一化（int16→[-1,1] float32，兼容 packed/planar 与单声道），「本机试听」和「手机麦克风电平」也用同一份归一化数据。已用模拟手机（440Hz 正弦）验证：双向音频 600+ 帧正常、电平 0~1 正常。
- **新增两条实时电平条**：`手机麦克风电平`（手机麦→电脑）与 `电脑声音采集电平`（电脑声音→手机采集）；对着手机说话/在电脑放音乐，条子有跳动就说明对应链路在传声音，不用靠听也能判断哪一环没通。
- **iPad/iPhone 远端声音自动播放兜底**：Safari 拦截自动播放时，会提示「已收到电脑声音，点一下屏幕开始播放」并在下一次触摸屏幕时自动重试。
- 修复：高级设置里把环回采集设备从「具体设备」切回自动 / 手动切换设备后采集不生效（`LoopbackCapture.restart` 此前只关流不重开）。
- 版本号 1.07。

## 1.06（上一版）

- **修复：先开「手机麦克风」再开「电脑声音」，电脑端五个功能开关会一下全暗、设备从列表里消失。** 根因：手机每次切换开关都会重建 WebRTC 连接，手机会先关掉旧连接；服务端收到旧连接的「已关闭」事件时，误把它当成"这台设备掉线了"，把整台设备会话（含设备列表条目和消息发送通道）一起关了。现在服务端只在当前连接真正失败时才丢弃该连接，并且设备保留在列表里、等手机自动重新协商；开关状态变化也会立刻推给电脑端（不再等 2 秒轮询）。经无头浏览器自动化复现验证：开麦→开电脑声音后设备保持在线，两侧五个开关状态一致，连接稳定。
- **修复：浏览器发来的 ICE 候选被服务端丢弃 / 服务端发给浏览器的候选格式不对**（`server/app.py`、`server/webrtc.py`）：手机与电脑的 WebRTC 打洞此前只靠对端反射勉强成功，遇到复杂网络会连不上或很慢；现在双向候选都能被正确解析与添加，连接更快更稳。
- 电脑端/手机端开关状态同步延迟从最多 2 秒缩短为即时（服务端处理完 offer 就广播设备状态）。
- 版本号 1.06。

## 1.05（上一版）

- **修复：手机/浏览器打不开界面（端口被浏览器屏蔽）。** 上一版把端口设成 6666 后，浏览器（Edge/Chrome/Safari/手机自带浏览器）按规范直接拒绝访问 6665–6669 等受限端口，服务器其实在正常监听，但任何浏览器都打不开。现在：① 前端端口输入会校验并提示避开屏蔽端口；② 服务端保存端口前也做同样的校验（`server/ports.py`）；③ 启动时若发现配置的端口被屏蔽或已被占用，会自动改用一个可用端口并写回配置（日志与界面都会提示）。
- **修复：改了端口后旧端口仍能打开、配置里的端口和实际监听不一致。** 现在主机端口切换成功后，安全端口（主端口 +1）同步切换；手机访问地址提示会立即刷新。若安全端口被占用，会给出明确警告。
- **修复：声卡变化后播放/环回设备残留旧配置导致音频报错刷屏。** 例如装了 VB-CABLE 后设备编号整体后移，旧配置指向不存在的输出/环回设备（日志每 2 秒一条 `Invalid number of channels`）。现在启动时校验配置里的播放设备与环回设备是否还存在：不存在则自动回退（播放→优先 CABLE 虚拟声卡，环回→默认输出环回）并写回配置，同时把回退写入日志；界面高级设置里显示的就是回退后的真实设备。
- 界面「服务端口」下方新增说明：为什么推荐 8000–8999、安全端口 = 主端口 +1、旧端口何时关闭。
- 版本号 1.05。

## 1.04（上一版）

- **修复：手机与电脑功能开关不同步。** 查明的根因有两个：① 电脑主窗口从 1.00 起一直以「手机视图」在跑（窗口地址缺 `?view=pc`），所以 PC 面板全被隐藏、五张大开关实际控制的是电脑页面自己而不是手机；② 电脑页面自己还冒充一台手机注册进设备列表，与手机形成两套互不相干的状态。现在：PC 窗口按 PC 视图运行、五张大开关直接读/写服务端上主控设备的真实开关状态；手机端与电脑端共享同一份状态，任何一端操作后另一端即时刷新（WebSocket `devices-changed` 推送 + 操作后主动对账，不再依赖 2 秒轮询）。
- **手机与电脑都能看到「当前接入了哪些设备 / 哪台是主控」。** 接入设备面板在手机端也显示（只读列表 + 每台设备的开关状态）；电脑端显示每台设备的开关与「设为主控」按钮；主界面大开关上方标明「控制设备: xxx」，手机端标出本机是否主控。
- **新增自签 HTTPS（端口 = 服务端口 + 1）。** 手机端麦克风/摄像头与防睡眠需要安全上下文（HTTPS 或 localhost），此前手机用 `http://IP:端口` 打开时 `navigator.mediaDevices` 不存在、麦克风/摄像头开关会立刻被回退——这是手机端开关「点了又弹回去」与电脑端不一致的另一原因。现在首次启动自动生成自签证书（存 `cert/`，局域网 IP 变化会自动重签），`http://` 非本机访问自动跳转到 `https://IP:(端口+1)/`；手机首次打开点「继续前往/高级→继续访问」即可。
- **关闭主窗口即退出程序**（此前隐藏的悬浮窗会让 WebView 事件循环常驻，关窗后进程仍在后台）：主窗关闭时连带销毁悬浮窗再退出；并新增**单实例锁**，重复启动时提示「已在运行中」并退出，不再出现多个 DeepLink 进程叠加占用。
- **修复：PC 配对面板大号配对码一直显示 `----`**（元素 id 与顶栏输入框重名）；**配对开关此前无对应服务端接口**（已补 `POST /api/pairing`）。
- **安装时不再「关好几个 DeepLink」**：v1.04 起同时只允许一个实例；覆盖安装前安装器会先结束旧实例（最多 1 个），再替换文件。
- 记入待办（后续版本做）：后台进程与资源占用的深度优化（WebView2 子进程回收、音频线程/传感器关闭后的彻底释放、空闲 CPU 占用、内存占用等），留待正式功能测试结束后统一做。本轮先解决进程叠加问题。
- 版本号 1.04。

## 1.03

- **新增「电量」面板**（位于电脑状态上方）：本机电池 + 已连接手机电量 + 无线外设电量，带电池图标、电量条、充电 ⚡ 标记；没数据时自动隐藏。
- **CPU 温度源可选**：主界面「CPU 温度」读数来源可手动指定（自动 / ACPI 热区 / 具体传感器），并显示当前来源。解决部分主板（无 CPU 温度传感器）一直显示 `--°C` 的问题——自动模式下会依次尝试 CPU → ACPI → GPU 温度。
- **风扇转速源可选**：自动（全部风扇）或指定单个风扇，读取方式与 FanControl 同源（LibreHardwareMonitor）。
- **配对模式**：可选「一对多 / 一对一」。一对一模式下新设备接入会自动顶掉旧设备；切到一对一立即断开其余设备。已连接设备列表显示当前模式与「主控」标记（主界面大开关控制的就是主控设备）。
- **高级设置说明**：每个选项都加了中文说明（它是什么、什么时候需要改）。
- 服务端新增 `/api/sensors` 传感器源清单接口；设备上下线变化通过 WebSocket 实时推送，界面不再只靠 2 秒轮询。
- 版本号 1.03。

## 1.02

- 修复：高级设置里改一个选项后，其他选项数值消失（前后端设置键名不一致导致）。
- 修复：电脑端与手机端开关状态不同步、逻辑混乱。现在 PC 主界面五张大开关直接控制「第一台已连接手机」，状态以手机实际状态为准，最长 2 秒内自动同步。
- 设备列表过滤掉本机条目，只显示手机等被控设备。

## 1.01

- 高级设置新增「服务端口」：随时修改立即生效（新端口马上可用，旧端口重启后自动关闭；端口被占用会明确提示并拒绝修改）。
- 顶栏/高级设置显示手机访问地址提示。

## 1.00

- 首版：手机麦克风→电脑虚拟麦克风、电脑声音→手机、手机摄像头→电脑（WebRTC）、监控面板（OLED 纯黑）、防睡眠（Wake Lock + iOS 兼容）、电脑声音→虚拟麦克风混音（Soundpad 式）、外设电量显示、悬浮窗、一键安装包。
