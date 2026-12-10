# 线阵读行检修台 · Read-Line Inspection Service

线阵检修台每次试读 **8 个像素**。本仓库交付：

1. **可综合、无锁存器的 Verilog 读行模块** `rtl/read_line.v`
   （单一时序 `always @(posedge clk)`，全部寄存器在复位与各分支均有赋值）；
2. **可通过 Docker Compose 启动的检修服务**（Python 标准库实现，零第三方依赖；
   容器内安装 Icarus Verilog，`POST /read-line` 的逐拍波形由**真实编译运行的
   `rtl/read_line.v`** 产生；无 iverilog 时自动回退到与 RTL 逐拍等价的 Python 模型）；
3. 独立的**时序不变量判定器**，直接回答检修员的问题：主钟在行内**停高**或
   **停低**时，换钟会不会**多读或少读一个像素**——结论是恰好 8 个。

打开服务首页 `http://localhost:8000/` 即是中文检修控制台，可一键载入
“主钟停高 / 主钟停低 / 全程主钟 / 主钟始终低”等场景并查看波形与判定。

---

## 1. 快速开始（Docker Compose）

```bash
docker compose up --build
# 服务监听 http://localhost:8000
#   /                检修控制台（浏览器打开）
#   /healthz         健康检查与 Verilog 后端状态
#   /examples        内置场景清单
#   /examples/main_stop_high   取一个可直接 POST 的请求样例
```

提交一次读行脉冲与同一监测时钟下采到的主、备钟电平序列（仓库自带三份
可直接提交的样例：`examples/payload_stop_high.json`、
`examples/payload_stop_low.json`、`examples/payload_normal_main.json`）：

```bash
curl -s -X POST http://localhost:8000/read-line \
  -H 'Content-Type: application/json' \
  --data @examples/payload_stop_high.json
```

也可以先 `GET /examples/main_stop_high` 取得与页面按钮相同的请求体。

`examples/payload_stop_high.json` 的最小规范形式（完整 180 拍见文件）：

```json
{
  "main_clk":   [0, 0, 1, 1, 1, 1, 0, 0, 0, 0, 1, 1],
  "backup_clk": [0, 0, 1, 1, 0, 0, 1, 1, 0, 0, 1, 1],
  "read_req":   [0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
}
```

> 节拍约定：数组下标 `i` 对应同一监测时钟的第 `i` 个上升沿（一拍）。
> 下标 `0` 为复位拍（规格要求复位时两钟均低，故 `main_clk[0]=backup_clk[0]=0`）；
> `read_req` 通常放在第 1 拍。返回数组与输入等长、同下标严格同拍。

端口可用环境变量调整：`READ_LINE_PORT=8080 docker compose up --build`
（compose 端口映射支持 `${READ_LINE_PORT:-8000}`）。

可选：在容器内运行 Verilog↔Python 等价性检查：

```bash
docker compose --profile verify run --rm verify
```

---

## 2. 本地运行（不使用 Docker）

需要 Python 3.11+（仅标准库）。若希望服务直接仿真 Verilog，安装 Icarus Verilog
（Debian/Ubuntu：`apt-get install iverilog`；或把本地解压的 iverilog
`bin` 目录加入 `PATH`）。

```bash
python3 app.py                 # 监听 0.0.0.0:8000
READ_LINE_PORT=8123 python3 app.py
READ_LINE_ENGINE=python python3 app.py   # 强制 Python 周期模型
READ_LINE_ENGINE=verilog python3 app.py  # 强制 iverilog（缺失则报错）
```

运行测试与等价性核验：

```bash
python3 -m unittest discover -s tests -v     # 19 项单元/HTTP 契约测试
PATH=/path/to/iverilog/bin:$PATH \
  python3 tests/verify_equiv.py             # 133 组向量：真实 Verilog vs Python 逐拍比对
make check                                  # 以上两者
```

---

## 3. `POST /read-line` 接口契约

### 请求体

| 字段 | 类型 | 说明 |
|---|---|---|
| `main_clk` | `int[0/1][]` | 主钟逐拍电平序列（同一监测时钟采样），必填 |
| `backup_clk` | `int[0/1][]` | 备钟逐拍电平序列，必填，长度须与主钟相同 |
| `read_req` | `int[0/1][]` 或拍号整数或 `{"start":i,"width":w}` | 一次读行脉冲；可省略（默认第 1 拍一个脉冲） |
| `reset` | `int[0/1][]` | 可选同步复位列；缺省仅第 0 拍复位 |
| `engine` | `"auto"`/`"verilog"`/`"python"` | 仿真后端，默认 `auto`（有 iverilog 用 Verilog） |
| `scenario` | 字符串 | 快捷方式：服务端生成内置场景（见下），此时无需序列字段 |

兼容别名：`main`/`main_clock`/`mclk`/`main_levels`、
`backup`/`backup_clock`/`bclk`/`backup_levels`、
`read_request`/`read_line`/`req`/`request`/`read_pulse`；
也接受裸数组 `[main_clk, backup_clk]` 或 `[main_clk, backup_clk, read_req]`。

内置场景名：`normal_main`、`main_stop_high`、`main_stop_low`、
`main_stop_high_early`（主钟仅 2 脉冲即停高）、
`main_stop_low_late`（主钟 6 脉冲后停低）、`main_never_rises`（主钟始终低）。

### 响应体（节选）

```json
{
  "ok": true,
  "engine": "verilog-iverilog",
  "module": "read_line",
  "beats": 180,
  "main_clk": [ ... ],
  "backup_clk": [ ... ],
  "read_req":  [ ... ],
  "shift_clk":  [0,0,1,1,0, ...],
  "line_done":  [0,0,0,0,0, ..., 1, 0, ...],
  "events": [
    {"beat": 1,  "type": "request"},
    {"beat": 3,  "type": "shift_rise", "source": "main",   "pixel": 1},
    {"beat": 21, "type": "main_stop", "stall_beats": 6},
    {"beat": 21, "type": "switch_to_backup"},
    {"beat": 22, "type": "shift_rise", "source": "backup", "pixel": 4},
    {"beat": 40, "type": "line_done", "pixel": 8}
  ],
  "analysis": {
    "ok": true,
    "checks": {
      "exactly_eight_shift_pulses": true,
      "pulse_widths_at_least_two_beats": true,
      "rise_aligned_to_clock_source": true,
      "first_rise_after_request": true,
      "source_counts_sum_to_eight": true,
      "switch_within_second_backup_rise": true,
      "line_done_exactly_one_beat": true,
      "done_on_eighth_pulse_fall": true,
      "shift_low_after_done": true,
      "trace_length_matches_inputs": true
    },
    "violations": [],
    "counts": {"main_pulses": 3, "backup_pulses": 5, "done_beat": 40, "...": "..."},
    "switch": {"module_stop_beat": 21, "first_backup_shift_beat": 22,
               "second_backup_rise_after_stop": 26, "...": "..."}
  },
  "warnings": []
}
```

- `shift_clk[i]` / `line_done[i]` 是模块在第 `i` 个监测上升沿之后的寄存器输出，
  与输入第 `i` 拍严格同拍。
- `analysis.checks` 是按题面条款逐条独立计算的检修判定；`ok=false` 时
  `violations` 给出具体违例（例如脉冲数不对、宽度不足、换钟过晚、done 宽度错误）。
- 输入非法（非 0/1、长度不一致、JSON 解析失败等）返回 HTTP 400；
  序列本身不足以读完 8 个像素时仍返回 200 与波形，只是 `analysis.ok=false`。

其他路由：`GET /healthz`、`GET /examples`、`GET /examples/<name>`、`GET /`（控制台）。
服务对 `OPTIONS`/跨域请求开放 `Access-Control-Allow-Origin: *`。

---

## 4. 模块时序语义（与题面逐条对应）

`rtl/read_line.v` 端口：

| 端口 | 方向 | 含义 |
|---|---|---|
| `clk` | in | 同一监测时钟；每个序列下标 = 一个 `posedge clk` 拍 |
| `rst` | in | 同步高有效复位（第 0 拍）；复位后两输出为低、沿检测历史清零 |
| `read_req` | in | 一次读行脉冲；请求当拍 FSM 仍在 IDLE，**不**触发移位 |
| `main_clk` | in | 主钟逐拍电平 |
| `backup_clk` | in | 备钟逐拍电平（全程正常，高/低各 2~4 拍） |
| `shift_clk` | out reg | 逐拍移位时钟 |
| `line_done` | out reg | 第 8 脉冲落下拍拉高、恰 1 拍 |

行为要点：

1. **起始**：复位后两钟均低；请求被接受后进入 RUN，从请求之后的**首个主钟上升沿**
   开始，每个被选钟源上升沿产生一个移位脉冲（一个像素）。
2. **脉冲形状**：移位上升沿与所用钟源上升沿**同拍**（沿检测后同一时钟沿置位
   `shift_clk`）；高电平固定 2 拍（参数 `HIGH_BEATS=2`，满足“至少两拍”），
   随后拉低；钟源半周期 2~4 拍 ⇒ 相邻上升沿间隔 ≥4 拍 ⇒ 移位低电平也 ≥2 拍。
3. **停判**：对 `main_clk` 做相邻拍比较，连续 6 次无跳变即判停
   （`STOP_BEATS=6`）。正常钟单段最多 4 个同值采样（3 次相邻同值比较），
   不会误判；冻结在某沿后，判停拍 = 冻结沿下标 + 6。
4. **换钟**：判停当拍置位粘住的 `main_stopped/use_backup`（下一拍生效）。
   若已读像素 `< 8`，则从**判停之后第一个备钟上升沿**起随备钟逐沿移位——
   早于题面允许的最迟起点“判停后的第二个备钟上升沿”，并一直读到第 8 个脉冲。
   切换是寄存器选择 + 沿触发，不产生组合毛刺、不重复计数。
5. **行完成**：第 8 个移位脉冲的落下拍（高电平 2 拍后的首个低拍）
   `line_done=1` 仅一拍，行 FSM 进入 DONE；此后 `shift_clk` 永久保持低，
   即使备钟仍在翻转。

### 关键场景实测（Verilog 后端，`tests/verify_equiv.py` 与服务返回一致）

| 场景 | 主钟脉冲 | 备钟脉冲 | 判停拍 | 首个备钟移位拍 | 判停后第2个备钟上升沿 | done 拍 | 判定 |
|---|---:|---:|---:|---:|---:|---:|---|
| `normal_main`（主钟半周期3） | 8 | 0 | — | — | — | 47 | ✅ |
| `main_stop_high`（第3上升沿停高） | 3 | 5 | 21 | 22 | 26 | 40 | ✅ |
| `main_stop_low`（第3下降沿停低） | 3 | 5 | 24 | 26 | 30 | 44 | ✅ |
| `main_stop_high_early`（仅2脉冲停高） | 2 | 6 | 15 | 16 | 20 | 38 | ✅ |
| `main_stop_low_late`（6脉冲后停低） | 6 | 2 | 42 | 43 | 47 | 49 | ✅ |
| `main_never_rises`（主钟常低） | 0 | 8 | 7 | 10 | 14 | 40 | ✅ |

所有场景均为 **8 个移位上升沿、done 恰好一拍、宽度/对齐/换钟期限全部通过**
——换钟不会多读或少读一个像素。另有 120 组随机相位/冻结点向量与 133 组
总比对向量，真实 iverilog 仿真与 Python 模型**逐拍完全一致**。

---

## 5. 仓库结构

```
.
├── app.py                     # 服务入口（python3 app.py）
├── Dockerfile                 # python:3.11-slim + iverilog，构建期编译检查 RTL
├── docker-compose.yml         # read-line 服务（:8000）+ verify 一次性 profile
├── requirements.txt          # 无第三方依赖（仅说明）
├── .dockerignore / .gitignore
├── Makefile                   # make test / equiv / serve / compose-up
├── examples/                  # 可直接 curl 提交的停高/停低/正常样例 JSON
├── rtl/
│   └── read_line.v            # ★ 交付的可综合、无锁存器读行模块
├── sim/
│   └── tb_read_line.v        # 文件驱动测试台（+VECTORS= +OUT=，逐拍对齐记录）
├── service/
│   ├── server.py              # stdlib HTTP 服务与路由
│   ├── protocol.py           # 请求解析/多别名/场景快捷方式/校验
│   ├── engine.py             # iverilog 后端（编译一次复用）+ Python 回退
│   ├── reference.py          # RTL 的逐拍 Python 孪生模型
│   ├── analysis.py          # 题面不变量独立判定器
│   ├── scenarios.py          # 典型停高/停低场景生成器
│   └── webui.py              # 首页中文检修控制台（原生 HTML/JS）
└── tests/
    ├── test_read_line.py      # 19 项单元 + HTTP 契约测试
    └── verify_equiv.py        # Verilog↔Python 133 向量等价核验
```

## 6. 综合与无锁存器说明

- `read_line.v` 只有一个 `always @(posedge clk)` 时序块；`shift_clk`、
  `line_done` 及所有状态/计数器均为 `reg`，在同步复位分支与每个状态分支
  （含 `default`）中都被显式赋值，不会推断锁存器。
- 未使用任何组合 `always`、`case` 全分支覆盖、无 `latch` 风险；
  可直接用 Design Compiler / Yosys / Vivado 等综合（参数
  `PIXELS=8`、`STOP_BEATS=6`、`HIGH_BEATS=2` 可按节拍定义调整）。
- Icarus Verilog 11/12 以 `-g2012 -Wall` 编译 RTL+TB 无警告（仅 timescale
  提示已在 RTL 内加 `` `timescale ``）。

## 7. 常用命令

```bash
make test          # Python 单元/HTTP 测试
make equiv         # Verilog 等价核验（需 PATH 中有 iverilog）
make serve         # 本地启动服务（自动探测 iverilog）
make compose-up    # docker compose up --build
make verify-img    # docker compose --profile verify run --rm verify
```
