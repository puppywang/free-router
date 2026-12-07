# 可反馈布线器（Feedback Router）设计草案

> 日期：2026-12-07
> 前置调研：[autorouting-alternatives-research.md](autorouting-alternatives-research.md)
> 目标：布线器不能只是一路往下布线。它要把**可归因、可执行**的状态和规则回传给布局 agent，让「布局 ↔ 布线」多轮迭代后收敛到整体合理的方案。

---

## 1. 问题定义

现状（`easyeda-all-in-one-mcp/pcb-flow/flow.mjs`）：

```
placer.py (SA, 代价=MST线长+交叉) ──► candidates ──► Freerouting ──► {incomplete, vias}
                                         ▲                                  │
                                         └──────── 只按标量排序选最优 ────────┘
```

- 回传给布局的只有一个标量（未布通数、过孔数），**没有位置、没有归因、没有改法**。
- 布局器优化的是「线长代理指标」，和真实可布性（拥塞、引脚逃逸、交叉、换层）相关性弱。
- Freerouting 是黑盒，它在哪里反复拆线重布、因为什么失败，外部都看不到。

芯片设计里的「可布性驱动布局」（routability-driven placement）解决的是同一类问题：用 RUDY 或全局布线估计拥塞，把拥塞图反馈给布局器，迭代收敛（RePlAce、DREAMPlace 等）。PCB 的规模小得多，但器件异构、有差分和退耦这类语义约束，而且多了一个会推理的 agent，所以这套思路可以搬过来，并且可以做得更「可解释」。

---

## 2. 总体架构：四层回路

| 回路 | 耗时 | 执行者 | 输入 | 输出 |
|---|---|---|---|---|
| **L0 内环** | 毫秒级 / 次 | 布局求解器（SA） | 坐标扰动 | RUDY 拥塞、引脚逃逸压力、飞线交叉，**直接并入代价函数** |
| **L1 全局布线** | 秒级 | 新布线器的 global 模块 | 一个布局 | 拥塞图、每网络粗路径与预估绕行和过孔、溢出热点及归因、**what-if 建议** |
| **L2 详细布线** | 十秒到分钟级 | 可插拔引擎（Freerouting 2.6 / fastroute / 自研） | L1 认可的 top-K 布局 | 真实布通率、过孔、DRC、失败网络卡点、差分偏差、退耦回路长度 |
| **L3 Agent** | 分钟级 | LLM | L1/L2 报告摘要 + 热力图 | **修改约束**（`floorplan.json`），不直接改坐标；决定接受或拒绝建议、何时停止 |

原则：

1. **反馈要可执行。** 每条问题都要带位置、相关网络、责任器件、建议动作和**预估收益**。
2. **建议由布线器自己验证。** what-if 用 L1 快速试算：例如「U3 转 180°」后重跑全局布线，拥塞溢出下降多少。只把确实有收益的动作报给 agent，避免 LLM 拍脑袋。
3. **agent 改约束，不改坐标。** 被接受的建议写成持久约束（例如「C14 距 U1.48 ≤ 2 mm」「U1 与 J2 之间预留 ≥ 2.4 mm 通道」）。约束随迭代累积，避免来回震荡。
4. **报告分层。** 机器读完整 JSON，agent 读 top-N 摘要和差异（diff），人看热力图叠加图。

---

## 3. 反馈内容（Router → Placement）

### 3.1 全局指标（每轮都有）

- 拥塞：总溢出（overflow）、最大格点利用率、超过 90% 的格点数（分层统计）。
- 预估或实测：总线长、过孔数、未布通网络数、DRC 数。
- 质量：绕行比（实际长度 ÷ 曼哈顿距离），按网络分布统计 p50/p90。
- 语义：退耦回路长度（电容焊盘 → 对应电源脚，加上到最近 GND 过孔的距离）、差分对内长度差和换层次数、晶振走线长度。

### 3.2 问题清单（issues，核心）

每条 issue 的结构：

```jsonc
{
  "id": "HS-3",
  "kind": "congestion",            // congestion | pin_escape | crossing | detour | unrouted | decap_loop | diffpair | channel
  "severity": 0.82,                // 0..1，已按对总代价的贡献归一化
  "region": { "x0": -12.0, "y0": -6.0, "x1": -2.0, "y1": 2.0, "layers": ["Top", "Inner1"] },
  "nets": ["CAN2_RX", "CAN2_TX", "SWDIO", "..."],
  "blame": [                       // 责任器件，按贡献排序
    { "ref": "U3", "score": 0.46, "why": "引脚顺序与 U1 的 PB5/PB6 相反，产生 4 次飞线交叉" },
    { "ref": "R15", "score": 0.21, "why": "占据 U1 西侧逃逸通道" }
  ],
  "suggestions": [                 // 布线器已用 L1 试算验证
    { "action": "rotate", "ref": "U3", "deg": 180, "gain": { "overflow": -11, "crossings": -4, "estVias": -3 } },
    { "action": "move", "ref": "R15", "dx": -3.5, "dy": 0, "gain": { "overflow": -6 } },
    { "action": "reserve_channel", "between": ["U1", "J2"], "min_width_mm": 2.4, "nets": 12 }
  ]
}
```

> 上面数值只是示意，并非 RC4 实测。

各类 issue 的来源：

| kind | 检测方式 | 典型建议 |
|---|---|---|
| `congestion` | L1 格点溢出聚类 | 移开或旋转责任器件，预留通道 |
| `pin_escape` | 每个密脚器件按边统计「需逃逸的网络数 / 该边可用通道 + 过孔位」 | 让出某侧空间、改变器件朝向、建议换引脚 |
| `crossing` | 飞线（或 L1 路径）在拓扑上的交叉对，按器件归因 | 旋转或镜像器件、调换同类器件顺序 |
| `detour` | 绕行比超过阈值的网络 | 把两端器件拉近 |
| `unrouted` | L2 失败网络，以及**卡点位置**（最后一次搜索被阻挡的区域） | 同 `congestion`，附具体卡点 |
| `decap_loop` | 回路长度超阈值 | 给出目标位置（贴脚、同层、就近打孔） |
| `diffpair` | 长度差、换层、耦合断开段 | 调整器件对齐、预留直线通道 |
| `channel` | 两个功能块之间通过网络数与可用宽度不匹配 | `reserve_channel` 约束 |

### 3.3 反向规则（rules，跨轮持久化）

有些问题不是「挪一下」能解决的，需要沉淀为布局规则。布线器提出候选规则，agent 决定是否写入 `floorplan.json`：

- `near`：`{ref:"C14", pin:"U1.48", max_mm:2.0}`（退耦、晶振）
- `reserve_channel`：`{between:["U1","J2"], min_width_mm:2.4}`
- `orient`：`{ref:"U3", allowed:[180]}`
- `order`：`{refs:["D8","U2","U1"], axis:"x"}`（连接器 → TVS → 收发器 → MCU 链）
- `keepout` / `layer_hint`：例如「CAN0 差分只走 Top 层」
- **引脚交换建议（回传到原理图）**：STM32 外设有多个备选引脚，换脚往往比挪器件收益更大。这类建议级别更高，需要人工确认。

### 3.4 迭代控制

- 每轮输出 `diff`：哪些 issue 消失、新增或变严重，指标变化多少。
- 记录已尝试且无效的动作（tabu），避免重复建议。
- 停止条件：硬目标达标（布通、DRC 为 0、退耦和差分满足要求），且连续 N 轮软指标改善小于 ε；或达到轮数和时间预算。

---

## 4. 接口（MCP 工具草案）

| 工具 | 作用 |
|---|---|
| `route_analyze(board, floorplan)` | L1：全局布线、拥塞、交叉、逃逸，生成 issues 和经 what-if 验证的 suggestions，**不改板** |
| `route_whatif(board, moves[])` | 让 agent 自己提出动作并试算收益 |
| `route_detail(board, engine, opts)` | L2：调用可插拔引擎，返回结果和 L2 类 issues（失败卡点、差分、退耦） |
| `route_report(run_id, format)` | 返回 `summary`（给 agent 的 top-N）、`full`（JSON）或 `overlay`（拥塞热力图 PNG，供多模态复核） |
| `route_diff(run_a, run_b)` | 两轮之间的差异 |
| `place_apply_constraints(rules[])` | 把被接受的规则写入 `floorplan.json`，重新求解布局 |

数据输入沿用现有 `pcb_flow_read_board` 的 `board.json`（器件、焊盘、网络、bbox）和 `floorplan.json`，再加 DSN 里的规则。这样与 EDA 解耦，立创 EDA 和 KiCad 都能接入。

---

## 5. 实现路线

| 阶段 | 内容 | 价值 |
|---|---|---|
| **P1 分析器**（1–2 天） | 不写新布线器，只解析**已有** DSN + SES + `board.json`：拥塞（实际走线密度）、绕行比、过孔分布、退耦回路、差分偏差、交叉归因，输出 issues 和热力图 | 现在就能让 agent 拿到结构化反馈，验证报告格式是否好用 |
| **P2 全局布线器 + what-if**（3–5 天） | 网格或容量图上的多层全局布线（A* 或 PathFinder 式协商拥塞），加上 RUDY 与逃逸估计；单次秒级，支持增量试算 | L1 回路成形，建议带预估收益 |
| **P3 接入布局器**（2–3 天） | RUDY 和逃逸压力进入 `placer.py` 的代价函数（L0）；约束类型 `near/order/orient/reserve_channel` 进入求解器 | 布局本身变成可布性驱动 |
| **P4 详细布线可观测**（视情况） | 给 L2 引擎加探针：优先 fastroute（Rust，代码量小，GPL），输出失败卡点和各区域拆线重布次数；不够再考虑自研详细布线 | L2 反馈从「结果」升级为「过程」 |
| **P5 闭环评测** | RC4 和小板组成基准集，比较「无反馈 / 有反馈」的收敛轮数、过孔、线长、退耦和差分达标率 | 也是参赛材料 |

技术选型倾向：全局布线器和分析器用 Python + numpy 先做出来（与现有 `pcb-flow/*.py` 一致），热点路径再下沉到 Rust。详细布线复用 Freerouting 2.6 或 fastroute，以进程方式调用，避免与 GPL 代码链接。

---

## 6. 决策与待定

已定（2026-12-07）：

1. 新布线器做成**独立仓库**（`free-router`），MCP 通过命令行或 JSON 调用。
2. 引脚交换（回写原理图）**单独设计，不进第一期**。
3. P1 分析器已实现，用法见仓库 [README](../README.md)。
4. MCP 已接入：`pcb_flow_analyze` / `pcb_flow_apply_moves`（easyeda-all-in-one-mcp，调用 `free-router analyze --json`）。
5. P2 全局布线器已实现（`free_router/groute.py`），默认开启（`engine: "global"`）：
   - 模型：gcell 网格（默认 50 mil）× 全部铜层，边容量 = 格宽 / 线距，焊盘占用按 0.85 折减，平面层乘 `plane_factor`；每格有过孔容量；平面网络的每个贴片焊盘预占一个扇出过孔。
   - 算法：按 Prim 顺序把每个网络连成树，多源 A*；PathFinder 协商拥塞，代价 =（基础 + 历史）×（1 + 当前惩罚 × 超限量）；奇偶层交替首选 H/V 方向，逆向走线加价，否则全局布线会低估过孔。
   - 输出：线长、信号过孔、平面扇出过孔、可解溢出、焊盘接入溢出（布局问题，单独统计）、每网络绕行比和过孔数、利用率热图。
   - what-if：先用代理指标（交叉、MST、RUDY）粗筛，再对前 `gr_verify_top` 个候选做增量全局布线（只重布受影响网络，再在邻域协商 3 轮），单次约 30–40 ms。打分以溢出 > 过孔 > 线长为序，交叉只作平手裁决。
   - RC4 实测：整板全局布线约 0.25 s，估计 2489 mm、32 个信号过孔、无溢出；完整预布线分析约 10 s，大部分时间花在代理粗筛上。
7. 性能轮（2026-12-07）：RC4 完整预布线分析 15.2 s → 约 0.6 s（纯 Python 约 0.95 s），问题、建议和推荐组合与优化前完全一致。
   - 代理粗筛改为增量模型 `whatif.ProxyModel`：缓存每个网络和器件对 RUDY、容量、MST、交叉的贡献，单次 12.9 ms → 0.6 ms，与整板重算逐项相等。（顺带修正：旧的基线 MST 取了舍入值，使 `mst_mm` 收益有约 0.029 mm 的固定偏差。）
   - 合法位置搜索向量化。
   - 全局布线器状态改为 numpy 数组，A* 有可选的 C 内核（ctypes，`python -m free_router.native.build`），与纯 Python 结果完全相同；what-if 只替换被移动器件的容量贡献、只重布受影响网络。整板布线 0.243 s → 0.048 s，单次 what-if 32 ms → 1.9 ms；49 IC / 500 网络的合成板整板 20 s → 1.65 s。
6. 新增问题类型 `plane_net_traces`：平面网络被布成长走线。RC4 上 GND / +3V3 共约 970 mm 走线在 Top，原因是 `dsn_prep.py` 没有在 DSN 里声明平面，Freerouting 把它们当普通信号布。建议在 DSN 中声明平面层，或把这两个网络排除出自动布线、每个贴片焊盘短引线加过孔打到平面。
8. L2 引擎实测（2026-12-08，详见 [router-engine-trial.md](router-engine-trial.md)）：默认改为 Freerouting 2.6 原生 CLI，同时在 DSN 里声明平面（`dsn_planes: solid`）。RC4 上 GND / +3V3 走线从约 890 mm 降到 0，总线长减少 20%，信号过孔持平。Freerouting 2.1.0 处理不了平面；fastroute 在这块板上不比 2.6 快，平面处理也更弱，保留为可选。free-router 可直接读 SES 评估布线结果。

待定：

- 大板（上千网络）整板全局布线仍需数秒，约 75% 在 A* 内。下一步可选：FastRoute 式模式布线（L/Z 形）打底、只在拥塞区迷宫搜索；整网布线与协商循环下沉到 C；多网络并行协商。这些会改变布线结果，需要重新标定。
