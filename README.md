# istat-dash

类 iStat 风格的 Linux 主机实时监控面板：单页深色界面、纯 Python 3 标准库实现、无第三方依赖，Docker 一键运行。最初为小米 8 SE（`sdm670`，Debian ARM64）定制，同样可运行在普通 Linux 主机或 NAS（如飞牛 fnOS）上。

![istat-dash 预览](docs/screenshot.png)

> 预览图为 8se 上的实际页面：CPU 与内存卡片底部会实时显示占用最高的前 5 个进程。

## 特性

- **CPU**：总使用率环形仪表、8 核利用率条、大小核集群当前频率与调频策略（governor）、60 点迷你折线
- **进程占用**：CPU 卡片底部「CPU 占用前 5」（单核满载 = 100%），内存卡片底部「内存占用前 5」（按 RSS），悬停每行可看 PID
- **内存**：已用 / 缓存 / 可用、交换空间、存储空间、内存压力条
- **GPU**：读取 `devfreq` 当前频率与活动估算（如 Adreno）；无 `devfreq` 时显示「不可用」
- **温度**：全部 `thermal_zone` 传感器，自动优先展示集群 / GPU / 电池等关键项，可展开全部
- **电池**：电量、充放电状态、温度、电压与限充区间可视化（8se 的 50–85% 限充；无电池信息时显示「不可用」）
- **网络**：主网卡（优先 `wlan0`，否则使用默认路由网卡，再退回首个非虚拟网卡）实时收发速率与累计流量
- **磁盘**：读写速率与容量占用
- **接口**：`GET /api/stats` 返回完整 JSON 快照，每 2 秒更新；页面每 2 秒轮询
- **监听**：双栈 `[::]:8744`（IPv4 + IPv6）或绑定失败时回退 `0.0.0.0:8744`

## 快速开始

要求：Linux 主机，Docker Engine + Docker Compose 插件（`docker compose` v2/v5）。

```bash
git clone git@github.com:gaiuse001/istat-dash.git
cd istat-dash
sudo docker compose up -d --build
```

启动后访问：

- IPv4：`http://<主机IP>:8744/`
- IPv6：`http://[<主机IPv6>]:8744/`

常用命令：

```bash
docker compose ps                 # 查看容器与健康状态
docker compose logs -f            # 查看日志
docker compose restart            # 重启
docker compose up -d --build      # 更新代码后重新构建并启动
docker compose down               # 停止并删除容器（镜像保留）
```

> 镜像基于 `python:3.12-alpine`，支持 `amd64` 与 `arm64`（8se 为 arm64，飞牛 NAS 为 amd64）。
> 容器名固定为 `istat-web-mise`；若同一主机上已手工创建过同名容器，先执行 `docker rm -f istat-web-mise` 再用 compose 启动。

## 容器配置说明

`docker-compose.yml` 中的关键参数都是功能所需：

| 配置 | 作用 |
| --- | --- |
| `network_mode: host` | 共享宿主机网络：读取真实网卡流量、直接监听宿主机 8744 端口、支持 IPv6 |
| `pid: host` | 共享宿主机 PID 命名空间：`/proc/<pid>/stat` 才能看到全部宿主机进程（进程占用排行必需） |
| `uts: host` | 共享主机名，页面顶部显示宿主机 hostname |
| `/sys:/host/sys:ro` | 只读挂载宿主机 sysfs，用于温度、电池、GPU devfreq、CPU 调频 |
| `healthcheck` | 每 30 秒请求 `/api/stats`，容器状态显示 `healthy` |

不需要 `privileged`。容器内不需要安装额外依赖。

### 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PORT` | `8744` | 监听端口 |
| `HOST_SYS` | `/host/sys` | 容器内宿主机 sysfs 路径，对应 compose 的 `/sys:/host/sys:ro` |

## 指标与数据来源

| 指标 | 数据来源 | 说明 |
| --- | --- | --- |
| CPU 使用率 / 分核 | `/proc/stat` 差分 | 每 2 秒采样 |
| CPU 频率 / governor | `/host/sys/devices/system/cpu/cpufreq/policy*` | 不存在时集群条为空 |
| 进程占用排行 | `/proc/<pid>/stat` | CPU：`utime+stime` tick 差分，单核=100%，>0.05% 取前 5；内存：RSS 取前 5；排除僵尸进程；同名进程不合并；首次采样约 2 秒后出现 |
| 内存 / 交换 | `/proc/meminfo` | 已用 = 总量 − 可用 |
| 温度 | `/host/sys/class/thermal/thermal_zone*` | 以厂商 `type` 命名展示 |
| 电池 | `/host/sys/class/power_supply/qcom-battery` | 8se 专用；普通主机/NAS 无此节点时显示「不可用」 |
| GPU | `/host/sys/class/devfreq/*` | 名称含 `gpu` 的 devfreq 设备（如 8se 的 Adreno 616，型号字段为固定值）；无则显示「不可用」 |
| 网络 | `/proc/net/dev` | 忽略 `lo` 与 docker/veth/bridge 等虚拟接口；优先 `wlan0`，否则选默认路由网卡（`/proc/net/route`） |
| 磁盘 | `/proc/diskstats` + `statvfs("/")` | 读写速率按 mmcblk/sd 设备统计，容量为容器根文件系统所在分区 |

**在普通 Linux / NAS 上**：进程排行、CPU、内存、温度、网络、磁盘均可正常显示；电池和 GPU devfreq 通常不存在，对应卡片会显示「不可用」，温度传感器数量因机型而异。8se 专属的电池限充区间和 Adreno GPU 信息只在 8se 上出现。

## HTTP 接口

| 路径 | 方法 | 说明 |
| --- | --- | --- |
| `/` 或 `/index.html` | GET | 单页监控面板 |
| `/api/stats` | GET | 当前指标快照（JSON，`Cache-Control: no-store`） |
| `/favicon.ico` | GET | 返回 204 |

`/api/stats` 顶层字段：

```
ok              采集是否成功
ts              Unix 时间戳（秒）
system          hostname / kernel / arch / uptime / load[3] / cpu_model
cpu             total / cores[{id,usage,freq_mhz,online}] / clusters[{cpus,cur_mhz,max_mhz,governor}]
memory          total_kb / used_kb / avail_kb / cache_kb / used_pct / swap_*
temps[{type,temp,id}]
battery         电量/状态/温度/电压/限充阈值；无电池时为 null
gpu             频率/活动估算/调频策略；无 devfreq 时为 null
net             iface / rx_bps / tx_bps / rx_total / tx_total
disk            total / used / free / pct / read_bps / write_bps
proc            top[{pid,cpu,name}]（CPU 前 5） / mem_top[{pid,name,rss}]（内存前 5）
```

## 项目结构

```
istat-dash/
├── Dockerfile            镜像构建（python:3.12-alpine，仅复制 server.py 与 index.html）
├── docker-compose.yml    推荐启动方式（host 网络 + host PID/UTS + /sys 只读挂载 + healthcheck）
├── server.py             数据采集与 HTTP 服务（标准库，无第三方依赖）
├── index.html            单页仪表盘（原生 HTML/CSS/JS，无构建、无 CDN）
├── .dockerignore         构建上下文排除项
├── .gitignore            Git 忽略项
├── README.md
└── docs/screenshot.png   页面预览图
```

## 安全提示

- `/api/stats` 与页面**没有登录鉴权**，默认对所有地址监听，仅建议在局域网使用。
- 如需公网访问，请放在带认证的反向代理/HTTPS 后面，或在防火墙/路由器上限制来源；不要直接把 8744 暴露到公网。
- 通过 IPv6 从公网访问时，除容器监听双栈外，还需要在路由器/防火墙放行入站 TCP 8744 到该主机。

## 参考

- 进程占用列表与整体信息布局参考了 [gaiuse001/statweb](https://github.com/gaiuse001/statweb)。
