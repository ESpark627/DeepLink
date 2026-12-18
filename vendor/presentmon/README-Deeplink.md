# PresentMon（DeepLink 内置，用于游戏 FPS 采集）

本目录随 DeepLink 1.43 分发官方 **PresentMon 控制台版**，只用于读取当前游戏的
呈现帧率（FPS），不注入、不 Hook 游戏进程。

## 版本与来源

| 项 | 值 |
| --- | --- |
| 软件 | PresentMon（Intel PresentMon，控制台程序） |
| 版本 | **2.6.1**（x64） |
| 可执行文件 | `PresentMon-2.6.1-x64.exe`（980,320 字节） |
| 上游仓库 | https://github.com/gametechdev/presentmon |
| 发布页 | https://github.com/gametechdev/presentmon/releases/tag/v2.6.1 |
| 下载地址 | https://github.com/gametechdev/presentmon/releases/download/v2.6.1/PresentMon-2.6.1-x64.exe |
| SHA-256 | `809C339627136CB618B1C702A330045614D90BED42A9A4C74F0D817D8142845A` |
| 数字签名 | Intel Corporation（Authenticode 有效，获取时已校验） |
| 许可 | MIT（见同目录 `LICENSE.txt`，版权归 Intel Corporation） |

本目录内 `PresentMon-2.6.1-x64.exe`、`LICENSE.txt`、`README.md`、
`README-ConsoleApplication.md` 均为上游发布包原文件，未做修改。
（`README-Deeplink.md` 是本项目新增的说明文件。）

## 为什么内置它

- 用户需求：性能监控增加“当前游戏帧数”，且尽量不增加安装步骤、不常驻新服务、
  不注入游戏（兼容反作弊游戏）。
- PresentMon 通过 Windows ETW 的 Present 事件统计帧率，是 Intel 官方工具，
  单个控制台 exe 即可运行，无需安装驱动/服务；只在检测到当前游戏时由
  DeepLink 的高权限数据采集助手（`server/sensor_helper.py`）拉起，
  游戏切换/退出/空闲后立即终止并清理 ETW 会话。
- 随 PyInstaller one-folder 包放入 `_internal/vendor/presentmon/`（见
  `deeplink.spec` 的 `datas`），不写入系统目录、不注册服务、不添加启动项。

## 运行依赖与权限

- 系统：Windows 10 64 位及以上（已验证 Windows 10 Pro 19045）。
- 权限：启动 ETW 跟踪会话需要 **管理员**，或当前用户属于本地组
  **Performance Log Users**（`BUILTIN\Performance Log Users`）。DeepLink 的
  传感器助手默认以最高权限运行，因此正常安装场景下满足要求。
- 未提权且不在该组时：PresentMon 会报 `access denied` / `failed to start trace
  session` 之类错误；FPS 状态会变为 `blocked`（附带简短 `detail`），不会让
  传感器/状态采集失败，也不会显示 `--`。
- 不需要 .NET、不需要安装 PresentMon、不需要额外服务。

## DeepLink 中的调用方式

由 `server/fps_collector.py` 的 `FpsCollector` 调用，典型命令：

```
PresentMon-2.6.1-x64.exe --output_stdout --no_console_stats \
  --no_track_gpu --no_track_input --no_track_display \
  --process_id <前台窗口PID> --session_name DeepLinkFPS --stop_existing_session
```

- 输出：stdout CSV（`Application,ProcessID,...,TimeInMs,...`），按行解析；
  只保留最近约 1 秒的 present 事件计算 FPS。
- 目标进程：先用前台窗口的 `--process_id`；若在一小段探测时间内没有帧且已知
  进程名，则自动改用 `--process_name <exe>` 重试（覆盖呈现进程与窗口进程不同的
  情况）。不会对每个进程或全部进程做常驻采集。
- 会话：固定 ETW 会话名 `DeepLinkFPS`，启动时 `--stop_existing_session`，
  退出/强杀后由 `logman stop DeepLinkFPS -ets` 清理残留。
- 进程：仅在有游戏候选窗口时存在一个 PresentMon 子进程（`CREATE_NO_WINDOW`
  不弹黑窗）；无游戏时为零；跨进程互斥（`Local\DeepLink_FpsCollector`）
  避免传感器助手与 fallback 状态 worker 同时启动 ETW。

## 可选环境变量

| 变量 | 作用 |
| --- | --- |
| `DEEPLINK_FPS_DISABLE=1` | 完全禁用 FPS 采集（状态恒为 `no_game`，`detail="disabled"`） |
| `DEEPLINK_PRESENTMON_PATH` | 指定其他 PresentMon exe 路径（升级/替换时用） |
| `DEEPLINK_FPS_HOLD_SECONDS` | alt-tab/切走后保留最近游戏状态的秒数（默认 10） |
| `DEEPLINK_FPS_GAME_PROCESSES` | 额外游戏进程白名单，逗号分隔（窗口化游戏用） |

## 升级 PresentMon

1. 从上游 release 下载新的 x64 控制台 exe，核对官方 SHA-256 与签名；
2. 替换本目录 exe，保留 `LICENSE.txt`/README；
3. 更新 `server/fps_collector.py` 中 `PRESENTMON_VERSION` /
   `PRESENTMON_EXE_NAME` 与本文件；
4. 运行 `tests/fps_collector_test.py`，并用真实游戏/前台窗口冒烟验证。

## 许可文本

MIT License，完整文本见同目录 `LICENSE.txt`：

```
MIT License

Copyright (c) 2017-2024 Intel Corporation

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
