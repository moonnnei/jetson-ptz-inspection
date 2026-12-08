# 开机配置网页与服务管理

设备设置页作为独立服务运行。TX2 开机先提供这个网页，网页启动不要求相机在线、不需要事先输入相机密码，也不启动扫描或周期巡检。用户随后配置连接、检查相机、启动视频和巡检工作台。

默认端口：设备设置 `8780`，巡检工作台 `8775`，视频后端 `8774`。工作台与视频仍是不同进程。页面只管理自己启动的进程；旧进程占用端口时报告占用，不自动结束或接管它。

## 使用流程

1. 让电脑与 TX2 接入可互通的局域网，在路由器设备列表或 TX2 终端 `hostname -I` 找到当前地址。
2. 打开 `http://TX2当前地址:8780/`。填写相机 IP/主机名、HTTP 端口、RTSP 端口、流路径、相机用户名，保存配置。
3. 输入相机密码，点击检查连接。只读检查成功后启动全部服务，或分别启动视频与工作台。
4. 打开巡检工作台，按既有流程扫描、审核和采集。启动工作台不自动启用周期任务。
5. 修改相机连接参数之前先停止关联服务。页面显示实际状态；启动请求已提交不代表服务已就绪。

相机密码只留在设备设置服务的当前内存会话，不保存在配置、浏览器本地存储、命令参数或 systemd unit 中。重启设备设置服务或 TX2 后需要重新输入密码。配置文件保存的是连接参数；这不等于把相机变成无需认证设备。

TX2 的当前局域网地址由服务识别，启动工作台时生成允许访问的地址，不需要手动编辑 `allowed_hosts`。浏览器链接使用正在访问的 TX2 主机名/IP。TX2 地址变化后应使用新地址重新打开页面，必要时停止再启动工作台以更新地址列表。

这里的网络配置是相机连接配置与 TX2 地址显示。首版不修改 TX2 操作系统的 DHCP、固定 IP、网关、Wi-Fi，也不修改相机自身的 IP 设置。如果相机仍在旧静态网段，先用 SADP 或设备管理界面使它可达。网页不能在电脑和 TX2 已经断开的情况下远程改变网络。可用路由器地址保留减少地址变化。

## 一次性安装

安装和日常启动分开：systemd 安装需要本地管理员权限一次；日常网页和子服务用普通 `nvidia` 用户运行。先复制 [运行配置示例](../config/device_setup.runtime.example.json)到板端用户拥有的本地目录，将占位路径改成实际部署目录。

已有绝对路径的控制台配置时，可用迁移准备脚本读取旧路径，免去逐项编辑。以普通服务用户执行：

```bash
python3 /home/nvidia/jetson-ptz-inspection/scripts/prepare_device_setup.py \
  --legacy-config /home/nvidia/tx2-scene-initialization-20261023/console.local.json
```

它只创建独立的无密码运行配置，打印检查和安装命令；不启动服务、不修改旧配置或数据库。旧配置中模型、数据与档案根目录须为明确的绝对路径，避免迁移时把数据指向一个新的空目录。已有不同运行配置会拒绝覆盖。

运行配置中的内容：

| 字段 | 用途 |
| --- | --- |
| `project_root` | 含本次设备设置代码的工程绝对路径 |
| `console_config_path` | 既有无密码控制台配置，用于迁移已有连接信息 |
| `detector_root` | 已部署的 NCNN 仪表模型与运行程序目录 |
| `preview_script` | 本工程`scripts/start_meter_preview.py`的绝对路径；它加载既有运行目录中的`meter_server.py`并替换采流连接参数 |
| `console_root` / `data` | 既有现场档案根目录；`data`必须等于`console_root/var/inspection-console` |
| `console_port` / `preview_port` | 工作台与视频端口，必须不同于设置页端口 |
| `settings_path` | 新设备连接配置文件的独立位置，不能指向旧配置或数据库 |

runtime JSON 不接受密码字段或任意启动命令。路径由部署者配置，不在网页上提供任意文件修改功能。预览入口使用本工程的新适配器，保留既有视频服务的解码、检测和实时接口；不覆盖其源码与模型。直接启动旧`meter_server.py`仍会使用它原来的硬编码地址。

以下路径是安装示例，需替换成实际路径。先只检查并打印 unit，不写系统配置、不启动服务：

```bash
python3 /home/nvidia/jetson-ptz-inspection/scripts/install_device_setup.py \
  --runtime-config /home/nvidia/inspection-local/device-runtime.json
```

确认 `nvidia` 用户可以读取代码、模型和运行配置，并可以写入 `settings_path` 的父目录和既有数据目录。首次迁移前在工作台停止周期及当前任务，确认停止完成，再按实际 PID 有界停止旧控制台和视频进程；不能按名称批量杀死 Python 进程，也不能用旧数据库快照覆盖当前历史。

执行安装并启动设置页：

```bash
sudo python3 /home/nvidia/jetson-ptz-inspection/scripts/install_device_setup.py \
  --runtime-config /home/nvidia/inspection-local/device-runtime.json --apply
```

默认服务用户 `nvidia`、Python `/usr/bin/python3`、设置页端口 `8780`，可分别用 `--user`、`--python`、`--port` 显式设置。安装器拒绝 root 服务用户。示例中的各目录必须已经存在，安装器不会新建或覆盖现场档案。

unit 位于 `/etc/systemd/system/jetson-device-setup.service`。相同内容可重复安装，不同内容拒绝覆盖，升级前应保存旧 unit 并审查变更。安装启用设置页的开机自启，不启用相机子服务的无人值守自动启动。

## 查看状态与维护

```bash
systemctl status jetson-device-setup.service
journalctl -u jetson-device-setup.service -n 80 --no-pager
```

安装器以 `systemctl is-active` 检查即时启动结果；仍需在板端完成一次实际重启、网页访问及子服务启动验收，不能把生成 unit 或本机模拟测试写成已通过开机验收。

```bash
sudo systemctl restart jetson-device-setup.service
```

重启设置服务会结束其管理的子进程，并清除内存密码。先在网页停止自动任务并确认设备停止，维护时不要让另一套旧程序同时控制相机。systemd 的停止上限为120秒，供设置服务等待后台请求、依次停止工作台和视频；主进程如果提前退出，残留子进程可能立即被清理，并非始终再等120秒。该行为由 [systemd KillMode=mixed](https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html) 定义。真实相机STOP、维护重启和开机流程仍需板端验证。

取消开机启动并停止服务：

```bash
sudo systemctl disable --now jetson-device-setup.service
```

此命令不删除场景、模型、设置和照片。回退时保留当前数据，恢复旧启动方式；不要为回退代码恢复旧数据库。安装或激活失败时保留 unit 供诊断，查看上述状态与日志，不把失败报告当作成功安装。

设备设置与现有工作台面向可信局域网，不提供公网账户管理；不需要路由器端口转发。跨网段访问需由网络本身保证连通，而不是放宽全部主机校验。

安装器对ExecStart参数里的引号、反斜杠、百分号及美元符号作systemd转义，不通过shell拼接启动命令；转义规则参考 [systemd.service 命令行规则](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html)。WorkingDirectory按systemd229的标量路径语义写入，保留绝对路径并转义百分号，不增加该版本无法识别的外层引号。文档查询日期为2026-10-25。

## 本机TX2验证（2026-10-25）

已在Ubuntu16.04、Python3.5.2、systemd229设备上完成实际安装，设备模块41项检查通过。曾发现并修正Python3.5顶层相对导入差异和systemd229的WorkingDirectory引号差异；保留首次失败记录，最终unit检查无警告。

通过与网页相同的接口保存配置、检查海康相机、启动视频与巡检工作台、取得视频新帧并停止服务。实际重启后启动标识改变，8780设置页自动恢复，相机配置保留，密码清空，8774/8775默认未启动；随后可通过设置页接口重新启动。全程不执行新的扫描或周期采集，原数据库修订982及持久化内容完整保留。

界面在本机浏览器验证过编辑、保存、未保存阻止启动和无需刷新恢复；实际板端通过局域网HTTP/API核对。自动化浏览器访问板端超时，未据此声称实机鼠标点击与全部浏览器布局验收通过。实际换路由器/DHCP变化尚未做现场实验，动态地址处理有自动检查覆盖。
