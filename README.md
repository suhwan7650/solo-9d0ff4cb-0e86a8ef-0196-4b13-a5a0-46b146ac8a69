# 线阵读行 / 连续扫片缺陷串口检修台 · Read-Line & Defect-UART Inspection Service

本仓库交付两套逐拍仿真能力，共用同一套“监测时钟下标 = 一拍”的契约与
Python 标准库服务：

1. **`POST /read-line`（原能力，完整保留）**：每次试读 **8 个像素**，
   由可综合、无锁存器的 `rtl/read_line.v` 产生 `shift_clk` / `line_done`，
   并由独立判定器回答“主钟在行内停高/停低时换钟会不会多读或少读一个像素”
   ——结论是恰好 8 个。
2. **`POST /defect-uart`（新增，连续扫片亮斑上报）**：传入阈值 `1～254`
   与逐拍主/备钟、行请求、8 位像素、`cts` 及可选复位，由
   **可综合、无锁存器的 `rtl/defect_uart.v`** 仿真连续多行采集、
   18 字节缓冲、亮斑编码与 2 拍/比特 UART 发送，返回逐拍
   `ready` / `shift_clk` / `line_done` / `tx` 以及**实际发出的完整字节**。
3. 服务可通过 **Docker Compose** 一键启动；容器内安装 Icarus Verilog，
   两个端点的逐拍波形都由**真实编译运行的 Verilog 模块**产生；
   无 iverilog 时自动回退到与 RTL 逐拍等价的 Python 孪生模型。
4. 两套独立的 Verilog↔Python 等价核验：读行 **133** 组向量、
   缺陷串口 **173** 组向量（含随机多行/255/CTS/中途复位）全部逐拍一致；
   另有 **41** 项单元 + HTTP 契约测试。

打开服务首页 `http://localhost:8000/` 是原读行控制台（右下角有通往
`/defect` 连续扫片控制台的悬浮入口）；`http://localhost:8000/defect`
是新的缺陷串口控制台，可一键载入 7 个内置场景、调整阈值并查看波形、
字节与逐条判定。

---

## 1. 快速开始（Docker Compose）

```bash
docker compose up --build
# 服务监听 http://localhost:8000
#   /                读行检修控制台（read-line）
#   /defect          连续扫片缺陷串口控制台（defect-uart）
#   /healthz         健康检查与两个 Verilog 后端状态
#   /examples        读行内置场景清单
#   /examples/main_stop_high        取一个可直接 POST 的读行样例
#   /defect-examples                缺陷串口内置场景清单
#   /defect-examples/defect_basic   取一个可直接 POST 的缺陷样例
```

新增端点的最小验证（仓库自带可直接提交的样例
`examples/payload_defect_basic.json`）：

```bash
curl -s -X POST http://localhost:8000/defect-uart \
  -H 'Content-Type: application/json' \
  --data @examples/payload_defect_basic.json
# -> tx_bytes = [240, 50, 60, 70, 80] = [0xF0, 0x32, 0x3C, 0x46, 0x50]
```

也可以先用场景快捷方式（服务端生成完整六列序列）：

```bash
curl -s -X POST http://localhost:8000/defect-uart \
  -H 'Content-Type: application/json' \
  -d '{"scenario":"defect_pipeline"}'
# 两行各 9 字节并行流水线，共发出 18 字节，缓冲峰值占用 15/18
```

原读行端点用法不变：

```bash
curl -s -X POST http://localhost:8000/read-line \
  -H 'Content-Type: application/json' \
  --data @examples/payload_stop_high.json
```

端口可用环境变量调整：`READ_LINE_PORT=8080 docker compose up --build`
（compose 端口映射支持 `${READ_LINE_PORT:-8000}`）。

可选：在容器内运行两套 Verilog↔Python 等价检查：

```bash
docker compose --profile verify run --rm verify
# 依次运行 tests/verify_equiv.py（133 向量）
#          与 tests/verify_defect_equiv.py（173 向量）
```

---

## 2. 本地运行（不使用 Docker）

需要 Python 3.11+（仅标准库）。若希望服务直接仿真 Verilog，安装 Icarus
Verilog（Debian/Ubuntu：`apt-get install iverilog`），或把本地解压的
iverilog `bin` 目录加入 `PATH`（也可用 `READ_LINE_IVERILOG` /
`READ_LINE_VVP` 显式指定）。

```bash
python3 app.py                 # 监听 0.0.0.0:8000，两个端点同时可用
READ_LINE_PORT=8123 python3 app.py
READ_LINE_ENGINE=python python3 app.py   # 强制 Python 周期模型
READ_LINE_ENGINE=verilog python3 app.py  # 强制 iverilog（缺失则报错）
```

运行测试与等价核验：

```bash
python3 -m unittest discover -s tests -v   # 41 项单元/HTTP 契约测试
make test                                 # 同上
make check                                # 41 项测试 + 两套等价核验（需 iverilog）
make equiv                                # 读行 133 向量等价核验
make equiv-defect                         # 缺陷串口 173 向量等价核验
```

> 无 iverilog 时，`tests/verify_*.py` 打印 `SKIP` 并以码 2 退出；
> `make check` 把码 2 视为跳过，真实不一致（码 1）仍会让目标失败。
> `tests/test_defect_uart.py` 中真实 Verilog 后端测试在缺少 iverilog 时
> 自动 skip，其余测试全部通过。

---

## 3. `POST /read-line` 接口契约（原能力，未改动）

### 请求体

| 字段 | 类型 | 说明 |
|---|---|---|
| `main_clk` | `int[0/1][]` | 主钟逐拍电平序列（同一监测时钟采样），必填 |
| `backup_clk` | `int[0/1][]` | 备钟逐拍电平序列，必填，长度须与主钟相同 |
| `read_req` | `int[0/1][]` 或拍号整数或 `{"start":i,"width":w}` | 一次读行脉冲；可省略（默认第 1 拍一个脉冲） |
| `reset` | `int[0/1][]` | 可选同步复位列；缺省仅第 0 拍复位 |
| `engine` | `"auto"`/`"verilog"`/`"python"` | 仿真后端，默认 `auto` |
| `scenario` | 字符串 | 快捷方式：服务端生成内置场景 |

兼容别名：`main`/`main_clock`/`mclk`/`main_levels`、
`backup`/`backup_clock`/`bclk`/`backup_levels`、
`read_request`/`read_line`/`req`/`request`/`read_pulse`、
以及新增的 `line_req`/`line_request`；也接受裸数组
`[main_clk, backup_clk]` 或 `[main_clk, backup_clk, read_req]`。

内置场景名：`normal_main`、`main_stop_high`、`main_stop_low`、
`main_stop_high_early`、`main_stop_low_late`、`main_never_rises`。

### 响应体（节选）

```json
{
  "ok": true,
  "engine": "verilog-iverilog",
  "module": "read_line",
  "beats": 180,
  "main_clk": [ ... ], "backup_clk": [ ... ], "read_req": [ ... ],
  "shift_clk":  [0,0,1,1,0, ...],
  "line_done":  [0,0,0,0,0, ..., 1, 0, ...],
  "events": [ {"beat": 3, "type": "shift_rise", "source": "main", "pixel": 1} ],
  "analysis": { "ok": true, "checks": { "...": true }, "violations": [] },
  "warnings": []
}
```

`shift_clk[i]` / `line_done[i]` 是模块在第 `i` 个监测上升沿之后的寄存器
输出，与输入第 `i` 拍严格同拍。输入非法返回 HTTP 400；序列不足以读完
8 像素时仍返回 200 与波形，但 `analysis.ok=false`。

模块时序语义、关键场景实测表与综合说明见下文第 5、6 节及
`rtl/read_line.v` 头部注释（与本仓库初版完全一致，本任务未修改其行为）。

---

## 4. `POST /defect-uart` 接口契约（新增）

### 4.1 请求体

| 字段 | 类型 | 说明 |
|---|---|---|
| `threshold` | `int` | 亮斑阈值，**必填，取值 1～254**；`0`/`255`/`256`/布尔/非整数均 HTTP 400。`255` 保留为“行内含无效像素”标记，故上限 254 |
| `main_clk` | `int[0/1][]` | 主钟逐拍电平，必填，非空 |
| `backup_clk` | `int[0/1][]` | 备钟逐拍电平，必填，长度与主钟一致 |
| `line_req` | `int[0/1][]` | 逐拍行请求；可省略（默认第 1 拍一个脉冲）。支持 `line_req`/`line_request` 及读行的全部 `read_req` 等别名 |
| `pixels` | `int[0..255][]` | **逐拍 8 位像素**，必填，长度与时钟一致；只有移位上升沿同拍的采样值进入当前行 |
| `cts` | `int[0/1][]` | 逐拍 CTS；可省略（默认全程高）。仅在发起始位的同拍采样 |
| `reset` | `int[0/1][]` | 可选同步复位列；缺省仅第 0 拍复位 |
| `engine` | `"auto"`/`"verilog"`/`"python"` | 默认 `auto`（有 iverilog 用真实 `defect_uart.v`） |
| `scenario` | 字符串 | 快捷方式：`defect_basic`、`defect_invalid_255`、`defect_all_below`、`defect_mask_all`、`defect_stop_switch`、`defect_cts_gated`、`defect_pipeline` |

所有序列等长 `N`（上限 20000 拍）；下标 `i` 即同一监测时钟的第 `i` 个
上升沿（一拍）。别名兼容与 `POST /read-line` 一致（`main`/`mclk`、
`backup`/`bclk`、`pixel`/`pix`/`px`、`cts_level`/`clear_to_send`、
`thresh`/`bright_threshold` 等）。JSON 解析失败、字段缺失/越界/长度
不一致均返回 HTTP 400。

最小规范请求（`examples/payload_defect_basic.json` 的几何，`N=220`）：

```json
{
  "threshold": 50,
  "main_clk":   [0,0,0,1,1,1,0,0,0,1,1,1, ...],
  "backup_clk": [0,0,1,1,0,0,1,1, ...],
  "line_req":   [0,1,0,0, ...],
  "pixels":     [0,0,0,10,0,0,0,0, 0,20, ...],
  "cts":        [1,1,1, ...]
}
```

### 4.2 响应体（`examples/payload_defect_basic.json` 实测，Verilog 后端）

```json
{
  "ok": true,
  "service": "defect-uart-inspection",
  "module": "defect_uart",
  "engine": "verilog-iverilog",
  "threshold": 50,
  "beats": 220,
  "main_clk": [ ... ], "backup_clk": [ ... ], "line_req": [ ... ],
  "pixels": [ ... ], "cts": [ ... ], "reset": [1,0,0,...],
  "ready":     [1,0,0, ..., 1,1, ...],
  "shift_clk": [0,0,0,1,1,0, ...],
  "line_done": [0, ..., 1, 0, ...],
  "tx":        [1,1, ..., 0,0,0, ...],
  "buffer_count": [0,0, ..., 5,5, ...],
  "tx_bytes":      [240, 50, 60, 70, 80],
  "tx_bytes_hex":  ["f0", "32", "3c", "46", "50"],
  "frames": [
    {"start_beat": 48,  "byte": 240, "byte_hex": "f0", "cell_consistent": true, "stop_ok": true},
    {"start_beat": 68,  "byte": 50,  "byte_hex": "32", ...},
    {"start_beat": 88,  "byte": 60,  "byte_hex": "3c", ...},
    {"start_beat": 108, "byte": 70,  "byte_hex": "46", ...},
    {"start_beat": 128, "byte": 80,  "byte_hex": "50", ...}
  ],
  "lines": [
    {"index": 0, "accept_beat": 1, "done_beat": 47,
     "shift_rise_beats": [3,9,15,21,27,33,39,45],
     "sources": ["main","main","main","main","main","main","main","main"],
     "pixels": [10,20,30,40,50,60,70,80],
     "invalid_255": false, "mask": 240, "mask_hex": "0xf0",
     "qualifying": [50,60,70,80], "message": [240,50,60,70,80]}
  ],
  "analysis": { "ok": true, "checks": { "...": true }, "violations": [],
                "counts": { "accepted_lines": 1, "completed_lines": 1,
                            "uart_frames": 5, "tx_byte_count": 5,
                            "peak_buffer_occupancy": 5,
                            "frame_starts": [48,68,88,108,128] } },
  "events": [ {"beat":1,"type":"line_start","line":0},
              {"beat":3,"type":"shift_rise","source":"main","pixel_index":1,"pixel":10},
              {"beat":47,"type":"line_done"}, {"beat":47,"type":"line_message",
               "bytes":[240,50,60,70,80]},
              {"beat":48,"type":"uart_start","byte":240,"byte_hex":"f0"},
              {"beat":67,"type":"uart_frame_done","byte":240,"start_beat":48} ],
  "warnings": []
}
```

关键字段：

- `ready[i]` / `shift_clk[i]` / `line_done[i]` / `tx[i]`：DUT 在第 `i` 个
  上升沿之后的寄存器输出，与输入第 `i` 拍同下标同拍。
- `buffer_count[i]`：该拍之后 18 字节环形缓冲的占用（检修可观测内部量）。
- `tx_bytes`：从**权威 `tx` 波形**按 2 拍/比特帧解码出的**完整字节**
  （复位打断或窗口截断的残帧不计入，并在 `analysis`/`decode_warnings`
  中说明）；Verilog 后端还会与测试台独立 UART 监视器的 `+BYTES` 日志
  及 Python 孪生三方比对，不一致时追加 `engine_mismatch` 事件。
- `lines`：每行的握手拍、完成拍、8 个移位沿、钟源、采样像素、掩码与
  入队字节，便于逐行审计。
- `analysis.checks` 逐条对应题面条款（见 4.4）；`ok=false` 时
  `violations` 给出具体违例。输入本身非法仍是 HTTP 400。

其他路由：`GET /defect-examples`、`GET /defect-examples/<name>`
（返回可直接 POST 的完整请求体与 `meta` 期望字节）、`GET /defect`
（中文控制台）。服务对 `OPTIONS`/跨域开放 `Access-Control-Allow-Origin: *`。

### 4.3 模块时序语义（与题面逐条对应，`rtl/defect_uart.v`）

端口：

| 端口 | 方向 | 含义 |
|---|---|---|
| `clk` | in | 同一监测时钟；数组下标 = `posedge clk` 拍 |
| `rst` | in | 同步高有效复位；清在途行与缓冲、恢复主钟、`ready=1`、`tx=1` |
| `threshold[7:0]` | in | 阈值 1～254（协议层校验） |
| `line_req` | in | 逐拍行请求（电平握手，可连续多拍） |
| `main_clk` / `backup_clk` | in | 主/备钟逐拍电平 |
| `pixel[7:0]` | in | 逐拍像素；移位上升沿同拍采样 |
| `cts` | in | UART 允许发起始位的同拍电平 |
| `ready` | out reg | 可开新行就绪 |
| `shift_clk` | out reg | 沿用 read_line 的移位时钟 |
| `line_done` | out reg | 每行第 8 脉冲落下拍高 1 拍（多行各一次） |
| `tx` | out reg | UART 串行输出，空闲为 1 |

行为要点：

1. **握手开新行**：非复位拍，`line_req[i]` 与**本沿之前的已注册
   `ready`**（即响应数组 `ready[i-1]`；beat 0 复位值为 1）同高即接受
   新行；请求当拍不产生移位，从请求之后的首个被选钟源上升沿开始，
   与 `/read-line` 完全同构。
2. **就绪与并行**：`ready = (采集 FSM 空闲) && (缓冲占用 ≤ 18-9)`。
   读行采集的约 40～50 拍内 `ready=0`；一行报告至多 9 字节
   （1 掩码 + 8 像素），故开新行时要求 ≥9 空闲，保证最坏情况下
   入队不溢出 18 字节缓冲。行在第 8 脉冲落下拍把报告**原子写入**环形
   缓冲并回到 IDLE；此时若余量仍 ≥9，`ready` 当拍之后即重新拉高——
   上一行正在串口发送（每字节 20 拍）时即可并行采下一行
   （`defect_pipeline` 实测：行 1 done@47、行 2 接受@48、done@95，
   期间 UART 已发出 3 字节，行 2 入队后峰值占用 15）。
3. **移位与换钟沿用读行**：移位上升沿与所用钟源上升沿同拍，高电平
   固定 2 拍；主钟连续 6 次相邻无跳变判停（`STOP_BEATS=6`），判停当拍
   建立粘滞 `main_stopped/use_backup`，从其后第一个备钟上升沿起移位。
   与单行版的唯一差异：**钟源选择跨行走粘滞**——主钟判停后、复位前，
   后续所有行都续用备钟；复位才恢复主钟与沿历史。
4. **同拍采像素与报告编码**：每个移位上升沿同拍把 `pixel` 总线存入
   当前列 `cap[k]`。第 8 脉冲落下拍计算报告：
   - 任一列 `== 8'hFF` → 整行亮斑作废，只入队 `[0x00]`；
   - 全部像素 `pixel < threshold`（达标判据为 `pixel >= threshold`，
     边界相等算达标）→ 不入队任何字节；
   - 否则入队 `[mask] + 按列序达标的像素`；`mask` 第 `k` 位置 1 当且仅当
     第 `k` 列达标，**bit0 = 首列**。
5. **UART 帧**：`tx` 空闲为 1；帧 = 起始 `0` + 8 数据位（**低位在前**）
   + 停止 `1`；每个比特单元格固定 **2 拍**，整帧连续 20 拍
   （帧起始拍 `s` 的电平行：起始 `s,s+1`；数据 bit k 在 `s+2+2k`、
   `s+3+2k`；停止在 `s+18,s+19`），相邻帧可在第 20 拍紧接发起。
   发送器空闲且缓冲非空时，仅当**同拍 `cts==1`** 才弹出队首字节并
   发起始位；`cts=0` 时保持空闲与字节，逐拍重试；帧一旦开始，CTS
   拉低/拉高都不影响本帧（`defect_cts_gated` 覆盖延迟开门与帧内拉低）。
6. **复位**：任一 `rst=1` 拍同步清空采集 FSM/移位计数/8 像素缓存/
   判停与换钟粘滞位（恢复主钟）、清空 18 字节环形缓冲指针与占用、
   中止在途 UART 帧并置 `tx=1`、`shift_clk=0`、`line_done=0`、
   `ready=1`。复位打断的残帧不计入 `tx_bytes`。

### 4.4 内置缺陷场景与实测黄金值（Verilog 后端）

| 场景 | 拍数 | 阈值 | 行/接受→完成 | 移位钟源 | 发出字节 | 判定 |
|---|---:|---:|---|---|---|---|
| `defect_basic` | 220 | 50 | 1 行 @1→47 | 主×8（沿 3..45） | `F0 32 3C 46 50`（起始 48/68/88/108/128） | ✅ |
| `defect_invalid_255` | 220 | 128 | 1 行 @1→47 | 主×8 | `00`（第 3 列=255 作废） | ✅ |
| `defect_all_below` | 200 | 128 | 1 行 @1→47 | 主×8 | 无字节，`tx` 全程为 1 | ✅ |
| `defect_mask_all` | 260 | 1 | 1 行 @1→47 | 主×8 | `FF 01 02 04 08 10 20 40 80`（9 字节） | ✅ |
| `defect_stop_switch` | 240 | 50 | 1 行 @1→40 | 主×3（3,9,15）+备×5（22,26,30,34,38），判停@21 | `F0 32 3C 46 50` | ✅ |
| `defect_cts_gated` | 220 | 50 | 1 行 @1→47 | 主×8 | 同 basic，首帧起始推迟到 beat 70 | ✅ |
| `defect_pipeline` | 460 | 1 | 2 行 @1→47、@48→95 | 行1 主×8；行2 主×8（51..93） | 两行各 9 字节共 18 字节，峰值占用 15 | ✅ |

`analysis.checks` 覆盖：长度/二进制、复位状态、就绪规则、握手拍对齐、
每行 8 脉冲/宽度 2/沿对齐、`line_done` 每行一拍、无多余脉冲、换钟期限
与跨线粘滞、像素采样与掩码编码、报告拼接==UART 完整字节、2 拍/比特
帧格式与停止位、CTS 仅门控起始、Verilog/Python 一致。

---

## 5. `rtl/read_line.v` 模块时序语义（原能力，摘要）

`POST /read-line` 的完整契约见第 3 节与 `rtl/read_line.v` 注释；要点：

1. 复位后两钟均低；请求被接受后进入 RUN，从请求之后的**首个主钟上升沿**
   开始，每个被选钟源上升沿产生一个移位脉冲（一个像素）。
2. 移位上升沿与所用钟源上升沿**同拍**；高电平固定 2 拍
   （`HIGH_BEATS=2`），钟源半周期 2~4 拍 ⇒ 相邻上升沿间隔 ≥4 拍 ⇒
   移位低电平也 ≥2 拍。
3. 主钟相邻拍连续 6 次无跳变判停（`STOP_BEATS=6`）；正常钟单段最多
   4 个同值采样不会误判；判停拍 = 冻结沿下标 + 6。
4. 判停当拍置粘滞 `main_stopped/use_backup`（下一拍生效）；若仍有像素，
   从判停之后第一个备钟上升沿起移位，早于“判停后第二个备钟上升沿”的
   最迟起点，直到凑满 8 脉冲。
5. 第 8 个脉冲落下拍 `line_done=1` 仅一拍，行 FSM 进入 DONE，此后
   `shift_clk` 永久保持低。

关键场景实测（Verilog 后端，`tests/verify_equiv.py` 与服务返回一致）：

| 场景 | 主脉冲 | 备脉冲 | 判停拍 | 首个备钟移位拍 | done 拍 | 判定 |
|---|---:|---:|---:|---:|---:|---|
| `normal_main`（半周期3） | 8 | 0 | — | — | 47 | ✅ |
| `main_stop_high`（第3上升沿停高） | 3 | 5 | 21 | 22 | 40 | ✅ |
| `main_stop_low`（第3下降沿停低） | 3 | 5 | 24 | 26 | 44 | ✅ |
| `main_stop_high_early`（仅2脉冲停高） | 2 | 6 | 15 | 16 | 38 | ✅ |
| `main_stop_low_late`（6脉冲后停低） | 6 | 2 | 42 | 43 | 49 | ✅ |
| `main_never_rises`（主钟常低） | 0 | 8 | 7 | 10 | 40 | ✅ |

---

## 6. 仓库结构

```
.
├── app.py                     # 服务入口（python3 app.py，两个端点）
├── Dockerfile                 # python:3.11-slim + iverilog；构建期编译两套 RTL+TB
├── docker-compose.yml         # read-line 服务（:8000，含 /defect-uart）+ verify profile
├── requirements.txt           # 无第三方依赖（仅说明）
├── .dockerignore / .gitignore
├── Makefile                   # make test/check/equiv/equiv-defect/serve/compose-*
├── README.md
├── examples/
│   ├── payload_normal_main.json / payload_stop_high.json / payload_stop_low.json
│   ├── payload_defect_basic.json          # 5 字节黄金报告
│   ├── payload_defect_invalid255.json     # 单行 0x00 作废
│   ├── payload_defect_stop_switch.json    # 主停高换备钟
│   ├── payload_defect_cts_gated.json      # CTS 延迟开门
│   └── payload_defect_pipeline.json       # 两行 18 字节并行流水线
├── rtl/
│   ├── read_line.v            # ★ 单行读行模块（原交付，行为不变）
│   └── defect_uart.v          # ★ 连续扫片+18B缓冲+亮斑编码+UART（新增）
├── sim/
│   ├── tb_read_line.v         # 读行文件驱动 TB（4 列输出）
│   └── tb_defect_uart.v       # 缺陷串口 TB（6 列向量 + 4 列输出 + 独立字节监视）
├── service/
│   ├── server.py              # stdlib HTTP 服务与路由（/read-line、/defect-uart、页面/示例）
│   ├── protocol.py            # /read-line 请求解析/别名/场景校验
│   ├── engine.py              # read_line 的 iverilog 后端（编译一次复用）+ Python 回退
│   ├── reference.py           # read_line 的逐拍 Python 孪生模型
│   ├── analysis.py            # 读行题面不变量独立判定器
│   ├── scenarios.py           # 读行典型停高/停低场景生成器
│   ├── webui.py               # 首页中文读行控制台（含 /defect 入口）
│   ├── defect_protocol.py     # /defect-uart 解析/阈值与像素校验/别名/场景快捷方式
│   ├── defect_reference.py    # defect_uart 逐拍 Python 孪生 + 复位感知 UART 解码器
│   ├── defect_engine.py       # defect_uart 的 iverilog 后端 + Python 回退 + 三方比对
│   ├── defect_analysis.py     # 缺陷串口题面条款独立判定器
│   ├── defect_scenarios.py    # 7 个缺陷场景生成器（含黄金字节）
│   └── defect_webui.py        # /defect 连续扫片中文控制台（原生 HTML/JS）
└── tests/
    ├── test_read_line.py      # 读行 20 项单元 + HTTP 契约测试
    ├── test_defect_uart.py    # 缺陷 21 项协议/黄金语义/HTTP/粘滞换钟/Verilog 后端测试
    ├── verify_equiv.py        # 读行 133 向量 Verilog↔Python 等价核验
    └── verify_defect_equiv.py # 缺陷 173 向量（7 场景+160 随机+6 阈值边界）等价核验
```

---

## 7. 综合与无锁存器说明

- `rtl/read_line.v` 与 `rtl/defect_uart.v` 都只有**一个**
  `always @(posedge clk)` 时序块；所有输出（`shift_clk`、`line_done`、
  `ready`、`tx`）及全部状态/计数器/缓冲指针均为 `reg`，在同步复位分支
  与每个状态分支（含 `default`）中都有显式赋值，不会推断锁存器。
- `defect_uart.v` 的 18 字节缓冲为 `reg [7:0] mem [0:17]` 寄存器数组，
  环形指针 + 占用计数提交；行报告在完成拍以 `for` 循环向互不相同的表项
  写入至多 9 字节，UART 每帧单字节读出，同拍读写由指针/计数统一提交，
  无组合 `always`、无 latch 风险，可直接用 Yosys / Design Compiler /
  Vivado 综合（参数 `PIXELS=8`、`STOP_BEATS=6`、`HIGH_BEATS=2`、
  `BUF_DEPTH=18`、`MIN_FREE=9` 可按节拍定义调整）。
- Icarus Verilog 11/12 以 `-g2012 -Wall` 编译两套 RTL+TB **零警告**；
  Docker 构建期会强制执行该编译检查（`Dockerfile`）。
- 逐拍等价：`tests/verify_equiv.py`（133 组）与
  `tests/verify_defect_equiv.py`（173 组，含随机相位/冻结点/多行请求/
  随机 255/随机 CTS/中途复位）中，真实 iverilog 仿真的
  `ready/shift_clk/line_done/tx` 与 Python 孪生**逐拍完全一致**；
  缺陷 TB 的独立 UART 字节监视器、Python 波形解码器与服务返回字节
  三方一致。

## 8. 常用命令

```bash
make test           # 41 项 Python 单元/HTTP 契约测试（无 iverilog 也可跑，Verilog 用例自动 skip）
make check          # 上述测试 + 两套 Verilog↔Python 等价核验（需 PATH 中有 iverilog）
make equiv          # 仅读行 133 向量等价核验
make equiv-defect   # 仅缺陷串口 173 向量等价核验
make serve          # 本地启动服务（端口可用 PORT=8123 make serve）
make compose-up     # docker compose up --build
make compose-down   # 停止 Compose 栈
make verify-img     # docker compose --profile verify run --rm verify
make clean          # 清理 __pycache__ / *.vvp / *.vcd
```

服务路由一览：`GET /`、`GET /defect`、`GET /healthz`、
`GET /examples[/<name>]`、`GET /defect-examples[/<name>]`；
`POST /read-line`（别名 `/read_line`）、`POST /defect-uart`
（别名 `/defect_uart`、`/defect`）。
