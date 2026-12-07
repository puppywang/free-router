# Freerouting 之外的自动布局布线方案调研

> 调研日期：2026-12-07
> 背景来源：RC4 Red Panda 一体化 4 层板（`easyeda-all-in-one-mcp` Case 2）的 PCB 布局与自动布线流程。
> 说明：文中带【厂商口径】的数字来自厂商自己的页面或自建基准，未经独立验证。

---

## 0. 结论先行

1. **先改布局，再换布线器。** 从 `rc4_drc_clean.png` 看，问题主要出在布局：退耦电容远离对应电源脚，阻容摆位松散，于是 Freerouting 只能拉长斜线、多打过孔（126 个）。这种布局换哪个布线器都画不好。最值得投入的是布局阶段：由 agent 给出约束，再由确定性求解器摆放。
2. **免费且收益最大：把 Freerouting 从 2.1.0 升到 2.6.0（2026-11-25）。** 我们在 `RunFreerouting.java` 里绕开的 CLI 导出 / BatchOptimizer 问题，上游在 2.5 已改成确定性的 BatchOptimizer。2.6 还新增了差分对识别、长度约束、退耦电容识别，以及单次调用的 MCP / REST `autoroute_board`。另外从 2.5 起提供 Windows 原生 CLI，不再依赖 Java。
3. **商业 AI 方案只适合做对照，不适合做 MCP 的默认引擎。**
   - **DeepPCB**：只做布线，可直接读 EasyEDA Pro / DSN，有 API，按 $30/小时计费。适合花一两个小时给 RC4 做一次 A/B 对比。
   - **Quilter**：布局加布线，自动识别旁路电容，有免费的非商用账号。但没有公开 API，不能接进 agent 流水线，只能手动上传对比。
4. **不要让 LLM 一段一段地画线。** PCBWorld（arXiv 2607.05915）的结果是：在真实板上，逐动作布线的 LLM agent 明显不如 Freerouting，最难的数据集上全部是 0 分。agent 的价值在意图和约束、关键网络的结构化预布，以及对结果做评估和迭代，不在逐段走线。
5. **推荐架构：** 「agent 写约束 → 确定性布局 → agent / 脚本做关键网络与扇出预布并锁定 → 可插拔布线引擎跑剩余网络 → 量化指标反馈 → 迭代」。MCP 已经有 DSN/SES 这一层，只需把布线引擎改成可插拔，并补上布局约束和评估指标。

---

## 1. 现状回顾（RC4 板，来自会话 1505）

| 项 | 现状 |
|---|---|
| 工具链 | 立创 EDA 专业版（网页）+ 自研 `easyeda-all-in-one-mcp`（CDP 驱动） |
| 布局 | `pcb-flow/placer.py`：模拟退火，代价函数是 MST 线长、交叉数和隔离带；`floorplan.json` 固定少量器件 |
| 布线 | 导出 DSN → `dsn_prep.py` 注入规则 → Freerouting **2.1.0**（自写 `RunFreerouting.java` 绕过 CLI 问题）→ 导入 SES |
| 后处理 | `stitch.py` 缝合过孔，`silk_placer.py` 丝印，V4.1 内电层铺铜 |
| 规模 | 86 器件 / 414 焊盘 / 59 网络，4 层（L2=GND，L3=+3V3），STM32H725ZGT6 LQFP-144，3 路 CAN 差分，USB 90 Ω |
| 结果 | 59 s 布通，DRC 0，走线 4069 mm，过孔 126 个（114 个信号过孔加 12 个缝合过孔） |
| 主要痛点 | ① 布局质量差，退耦电容和晶振没贴近对应引脚；② 斜线长、过孔多，难以人工复核；③ 为 2.1.0 的 CLI 缺陷写了不少 workaround；④ 差分对、等长只能靠 DSN 注入和 EDA 侧规则兜底 |

另外，MCP 里已有 `pcb_flow_native_autoroute`（调用立创 EDA Pro V4.1 的 `startAutoRouting`，可选 ultraFast 本地或 quality 云端模式），但会话里没有看到它与 Freerouting 在 RC4 上的对比数据。

---

## 2. 候选方案一览

### 2.1 布线引擎

| 方案 | 类型 | 输入 / 输出 | 布局 | 自动化接口 | 成本 | 评价 |
|---|---|---|---|---|---|---|
| **Freerouting 2.6.0** | 开源 GPL-3.0，本地 | DSN → SES；KiCad 10 IPC（实验性） | 否 | CLI、REST `POST /v1/autoroute`、**MCP `autoroute_board`**；有 Windows 原生二进制 | 免费 | **首选升级**。2.6 新增差分对、长度和蛇形约束、退耦电容识别（暂时只识别，还不会按此布线）、铜皮自动重灌、优化器耐心档位。【维护者自建 PCBench（1142 板）口径】DRC 全清的板比例从 2.5 的 63.5% 升到 90.0%，代价是总耗时约翻倍。维护者每周约 4 小时，没有个人支持 |
| **fastroute** | 开源 GPL-3.0，Rust 移植版 | DSN → SES，命令行与 Freerouting 兼容 | 否 | CLI、KiCad 插件 | 免费 | 【README 口径】确定性模式下 SES 与 Freerouting 字节一致，速度快数倍、内存占用小。适合大批量「布局候选 × 布线」评估。社区很小，v0.1.x |
| **立创 EDA 内置布线**（`startAutoRouting`） | 闭源，本地 ultraFast 或云端 | 编辑器内直接操作 | 否 | 已封装为 `pcb_flow_native_autoroute` | 免费 | 零依赖、写回无损，应作为 A/B 基线之一。质量未知，需要实测 |
| **DeepPCB**（InstaDeep） | 商业云端，强化学习 | Altium、KiCad（插件）、**EasyEDA Pro/Std**、DSN | **否**（官网定位只做布线，输入为已布局板） | REST API（需申请 key）；企业版有 MCP | 1h $30、10h $280、30h $800；试用 30 min（≤100 器件、≤150 飞线、≤4 层） | 适合做「付费 AI 布线上限」对照。RC4 约 355 条飞线，超出试用上限，需要买 1h 包。【厂商口径】KiCad 板中位完成率 96.9% |
| **PCB Auto Router**（pcbautorouter.top） | 商业，本地 GPU，强化学习 | DSN → SES；KiCad 和 EasyEDA 插件 | 否 | 未见 CLI 或 API | 有 Pro 版，价格未公开 | 宣传很多但没有数据，可以不考虑 |
| **KiCadRoutingTools**（atomic14 / drandyhaas） | 开源 MIT，本地，Rust A* | `.kicad_pcb` 原生读写，配合 kicad-cli DRC | **有**（`place_optimize.py`、`place_route_loop.py`） | CLI、Python API、**9 个 Claude Code skills** | 免费 | 面向 agent 设计；支持差分、等长、平面、BGA/QFN 扇出，也有布局到布线的闭环。没有推挤，只做绕障。PCBWorld 测得真实板干净通过率 0.74（Freerouting 0.80）。项目非常小，星标个位数 |
| **tscircuit capacity-autorouter** | 开源 MIT，TS/Node 库 | tscircuit 内部格式 | 否 | npm 库 | 免费 | 算法清晰，可嵌进 JS MCP，但要自己写 DSN 和 EasyEDA 的适配。【竞品博客口径】4 层 RP2040：139/139 连接、103 过孔、约 209 s |
| **OrthoRoute** | 开源，GPU（CUDA） | KiCad IPC | 否 | KiCad 插件、无头模式 | 免费 | 作者明确说只适合超大规则背板和 BGA 逃逸，**不适用**于本板（PCBWorld 真实板通过率 0.02） |

### 2.2 布局加布线一体（生成式布局）

| 方案 | 类型 | 要点 | 能否接入 agent 流水线 |
|---|---|---|---|
| **Quilter** | 商业，云端或私有化（K8s + GPU） | 物理约束驱动：自动识别**旁路电容**、开关电源、晶振、电源/地网络，差分对带阻抗，BGA 扇出为 beta。读写 Altium、KiCad、Allegro、Xpedition，文档索引里有 EasyEDA 页面但内容为空，**未能确认支持**。有免费非商用账号（输入数据可能被用于训练） | **差**：没有公开 API，需要人工上传和下载。适合作为「布局应当长什么样」的参考答案 |
| **Flux Auto-Layout** | 商业，限 Flux 平台内 | 自称理解布局意图和网络类别；官方文档承认只适合中低复杂度、不一定收敛 | 差：必须迁到 Flux |
| **Cadence Allegro X AI** / **Altium**（Situs、ActiveRoute、AI 布局） | 商业 EDA 内置 | 生成式布局、平面层、关键网络 | 差：需要整套商业 EDA 许可 |

### 2.3 研究与生态参考

- **PCBWorld**（arXiv 2607.05915，LG AI Research，KDD'26 workshop）：基于 KiCad 的 Gym 环境，提供 58 个 Python API，以 DRC 作为奖励。真实板 D3-A 干净通过率：PPO 0.86、Freerouting 0.80、KiCadRoutingTools 0.74、GPT-5.4 0.65；更难的 D3-B：Freerouting 0.78，**所有 LLM agent 都是 0**。结论是逐步操作的 LLM 布线在可预见的时间内追不上经典布线器。
- **JLCPCB 博客：Claude Code 驱动 EasyEDA Pro**（2026-10）：流程几乎和我们一样，按分区规则脚本摆件，再用 Freerouting 2.1.0 无头布线、导入 SES，做的是 2 层 47 件的小板。说明这个思路行业里也在用，复杂度上我们已经走得更远。
- **KiCad MCP**（mixelpixx/KiCAD-MCP-Server、kicad-mcp-pro 等）：走 KiCad 10 IPC，可放件、布线、铺铜，但质量没有独立评测。

---

## 3. 建议方案（分阶段）

### 阶段 A：低成本快速改善（1–2 天）

1. **Freerouting 升到 2.6.0。** 用 Windows 原生 CLI 或 MCP / REST 的 `autoroute_board`，评估能否删掉 `RunFreerouting.java` 的 workaround。
   - 注意：2.2.0 起 Java 版本要求升到 25，用原生二进制可绕开。
   - 2.6 能从 DSN 读差分对和长度规则，`dsn_prep.py` 只需输出标准 Specctra 规则。
   - 设置 `--router.copperToEdgeClearanceUm`。
2. **把布线引擎做成可插拔。** `pcb_flow_autoroute` 增加 `engine: freerouting | fastroute | native | deeppcb` 参数，输入统一为 DSN（或编辑器状态），输出统一为 SES 或编辑器写回。
3. **补上质量指标**（扩展 `pcb_flow_metrics`），作为 agent 迭代的反馈：
   - 完成率、DRC、过孔数、总线长；
   - **退耦回路长度**：每个电容焊盘到对应电源脚的距离，以及到最近 GND 过孔的距离；
   - 差分对内长度差，CAN 和 USB 走线的换层次数；
   - 「绕行比」：实际线长 ÷ 曼哈顿距离，用来量化满屏斜线的问题。

### 阶段 B：布局重做（重点，2–4 天）

现在的 `placer.py` 只优化 MST 线长和交叉，不知道「这颗 100 nF 电容属于 VDD 第 x 脚」。建议改成**意图驱动的分层布局**：

1. **agent 写语义约束**（扩展 `floorplan.json`），不写坐标：
   - `decap_pairs`：每颗电容对应 U1 的哪个电源脚（可以从原理图网表推断，再由 agent 复核）；
   - `clusters`：晶振 Y1 和两颗 18 pF 贴 PH0/PH1；SMPS 电感 L1 贴 VLXSMPS；各路 CAN 收发器、TVS、终端电阻按「连接器 → TVS → 收发器 → MCU」排成链；
   - `edges`：J1/J2（Nidec 20P）、USB-C、SWD 放在板边，并约定朝向；
   - `keepout`：模拟电源区、DG419 直通路径。
2. **确定性求解分两层：**
   - 先用模板直接放退耦和晶振，按引脚方向偏移固定距离，挂在 MCU 四边，不交给模拟退火；
   - 再用模拟退火排功能块（cluster 作为刚体）和剩余散件。代价函数加入飞线拥塞，可以按网格统计飞线密度。
3. **布局 → 快速试布 → 指标 → 再布局的闭环。** 用 fastroute 或 Freerouting 少量 pass 给每个布局候选打分；`flow.mjs` 里已有 `explore` 雏形，可以复用。KiCadRoutingTools 的 `place_route_loop.py` 也可以参考。

### 阶段 C：关键网络与扇出交给 agent 和脚本（2–3 天）

经验丰富的人工布板流程也是：先扇出和关键网络，剩下的交给自动布线。

- **电源扇出**：内层已经是 GND 和 +3V3 平面，每个退耦和 MCU 电源/地脚用脚本生成「短线 + 打孔进平面」，然后锁定。这一步能显著减少 Freerouting 处理的电源连线，退耦回路也会变短。
- **差分对**：CAN0/1/2 和 USB 由脚本按并行线模板预布（同层、对称、少换层），锁定后再跑自动布线。
- **晶振、SMPS 回路**：模板预布。
- 自动布线器只处理剩余的普通信号线（RC4 上应在 60% 以内）。

### 阶段 D：外部 AI 引擎对照（可选，约 $30）

在**同一份阶段 B 布局**上：

- 跑一次 DeepPCB：1h 包 $30，直接上传 EasyEDA Pro 工程或 DSN；
- 导出 KiCad 版本，在 Quilter 免费非商用账号上跑一次布局加布线，看它把退耦和功能块放在哪里，作为改进布局规则的参考。

用阶段 A 的指标横向比较 Freerouting 2.6、fastroute、立创内置、DeepPCB 四个引擎，再决定是否给 MCP 接 DeepPCB API 作为可选的付费引擎。

---

## 4. 是否迁移到 KiCad？

- **好处：** agent 生态最完整，包括 IPC API、`kicad-cli` DRC、Freerouting 和 DeepPCB 插件、KiCadRoutingTools 的 Claude skills、PCBWorld、Quilter 原生支持。工程目录里本来就有 `rc4-red-panda-aio.kicad_sch`。
- **代价：** 参赛作品是**立创 EDA MCP 本身**。如果迁到 KiCad，参赛主线就讲不通了。
- **建议：** 主线仍走立创 EDA，用 DSN/SES 作为统一交换层，引擎可插拔。KiCad 只作为离线评测和对照的工作台，比如跑 Quilter、KiCadRoutingTools、PCBWorld 指标。

---

## 5. 来源

- Freerouting 仓库与发布记录：<https://github.com/freerouting/freerouting>，<https://github.com/freerouting/freerouting/releases>
- fastroute 目录页：<https://productflo.io/ai-tools/fastroute>
- KiCadRoutingTools：<https://github.com/atomic14/KiCadRoutingTools>
- OrthoRoute：<https://github.com/bbenchoff/OrthoRoute>
- tscircuit autorouter：<https://github.com/tscircuit/tscircuit-autorouter>
- DeepPCB：<https://deeppcb.com/>，<https://deeppcb.com/pricing/>，<https://deeppcb.com/freerouting-vs-deeppcb/>，<https://deeppcb.com/deeppcb-api-your-pcb-design-ai-agent/>
- Quilter 文档：<https://docs.quilter.ai/>；Altium 播客「AI PCB Autorouting: What's Real and What's Hype」：<https://resources.altium.com/p/ai-pcb-autorouting-whats-real-and-whats-hype>
- Flux Auto-Layout：<https://www.flux.ai/docs/tutorials/copilot-use-cases/auto-layout>
- PCB Auto Router：<https://www.pcbautorouter.top/>
- Cherry Blossom 横评（竞品自评）：<https://www.trycherryblossom.com/blog/ai-pcb-autorouter-comparison>
- PCBWorld：<https://arxiv.org/abs/2607.05915>
- JLCPCB「Claude Code PCB Design」：<https://jlcpcb.com/blog/claude-code-pcb-design>
- KiCad MCP：<https://github.com/mixelpixx/KiCAD-MCP-Server>
