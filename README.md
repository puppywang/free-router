# free-router

PCB 布局与布线之间的「反馈层」。它分析一块已布局（可选已布线）的板子，输出**带位置、带归因、带验证收益**的问题清单和可持久化的布局规则，交给布局 agent 迭代。

设计背景见 [docs/feedback-router-design.md](docs/feedback-router-design.md)，方案调研见 [docs/autorouting-alternatives-research.md](docs/autorouting-alternatives-research.md)。

当前进度：**P1 分析器**。它不自己布线，只读取现有布局和布线结果（例如 Freerouting 导回后的铜皮）给出反馈。P2 会加入全局布线器，把 what-if 的代理评估升级为真实布线评估。

## 安装与运行

依赖：Python ≥ 3.10、numpy、Pillow。

```powershell
pip install -e .                      # 或直接在仓库根目录 python -m free_router ...
free-router analyze --work <pcb-flow 工作目录> --out runs/r1
free-router analyze --work <dir> --preroute --out runs/r0        # 只看布局，忽略已有走线
free-router analyze --work <dir> --moves moves.json --out runs/r2 # 先离线应用 agent 的移动再分析
free-router diff runs/r1 runs/r2                                   # 两轮对比：指标变化、已解决、新增、加重
python -m unittest discover -s tests                               # 测试
```

`--work` 指向 easyeda-all-in-one-mcp `pcb-flow` 的工作目录，会自动查找以下文件：

| 文件 | 必需 | 用途 |
|---|---|---|
| `work/board.json` | 是 | 器件、焊盘、网络（`pcb_flow_read_board` 产出） |
| `floorplan.json` | 建议 | 板框、固定器件、网络规则、铺铜平面（GND/电源平面），可选 `analysis` 阈值、`diff_pairs` |
| `work/tracks.json` | 否 | 已布线的走线和过孔；没有则只做布局分析 |
| `work/route.dsn` | 否 | Specctra 导出，提供精确焊盘尺寸和通孔/贴片层信息 |

也可以用 `--board/--tracks/--floorplan/--dsn` 分别指定。坐标单位为 mil，原点在板中心，y 轴向上（与 EasyEDA Pro 一致）。

## 输出

`--out` 目录下：

- `report.json`：完整结果，字段见下文
- `summary.md`：给 agent 读的精简摘要，包括指标、top-N 问题、建议移动和规则汇总
- `overlay.png`：拥塞热力图（有走线时用实际铜皮占用，否则用 RUDY 估计）叠加问题框和建议移动箭头，适合多模态复核
- `rudy.png`：仅在已布线时生成，是不含走线的布局拥塞估计

`--json` 让命令行只输出一份 JSON 摘要，方便 MCP 工具解析。

### report.json

```jsonc
{
  "meta": {"units": "mil", "board": {"outline", "layers", "planes", "fixed"}, "config", "timing_s"},
  "metrics": {
    "placement": {"crossings", "mst_mm", "rudy_peak", "rudy_overflow", ...},
    "routing":   {"vias", "total_mm", "unrouted", "dangling", "detour_p50/p90", "routed_peak", ...} | null,
    "semantic":  {"decaps_far", "decap_dist_p50_mm", "crystal_dist_max_mm", "diff_worst_skew_mm", ...}
  },
  "issues": [{
    "id": "DL1", "key": "decap_loop:U1",      // id 每轮重新编号；key 跨轮稳定，diff 用它匹配
    "kind": "decap_loop", "severity": 0.0..1.0,
    "region": [x0, y0, x1, y1], "nets": [...],
    "blame": [{"ref", "score", "fixed"?, "why"}],
    "detail": {...},
    "suggestions": [{"action": "move|move_rotate|make_room|delete_copper", "ref", "x", "y", "rot", "dx", "dy",
                     "gain": {"crossings", "mst_mm", "rudy_overflow"},   // 负数 = 变好
                     "legal": true, "blocked_by"?, "verified_by": "proxy", "why", ...}]
  }],
  "rules_proposed": [{"type": "near|orient|keepout|reserve_channel|diff_pair", ..., "why", "issue": "DL1"}]
}
```

### 问题类型

| kind | 含义 | 建议 / 规则 |
|---|---|---|
| `unrouted` | 同一网络的焊盘没有连在一起，给出最近的缺口 | — |
| `dangling_copper` | 不连任何焊盘的铜皮孤岛 | `delete_copper` |
| `congestion` | 拥塞热点（实际铜皮占用或 RUDY 估计），按穿过的网络和区域内的器件归因 | 把责任器件移出热点；`reserve_channel` |
| `crossing` | 飞线交叉：两个器件之间的总线「拧麻花」，或某器件交叉特别多 | 旋转；`orient` |
| `pin_escape` | 多脚器件某一侧的扇出带被无关器件占用 | 移出扇出带；`keepout` |
| `decap_loop` | 退耦电容离对应电源脚太远（默认 > 3.05 mm），含铜皮路径长度和过孔数 | 贴脚的合法位置及旋转；`near` |
| `crystal` | 晶振离 MCU 时钟脚太远，负载电容离晶振太远 | 移到时钟脚旁；`near` |
| `diffpair` | 差分对长度差、耦合率、过孔不对称、同一器件上的对脚不相邻 | `diff_pair` |
| `detour` | 实际走线长度远大于理想长度 | 把器件拉向连接对象 |

### 建议是怎么验证的

每条移动建议都先在副本上试做，用代理指标打分：飞线交叉数、最小生成树线长、RUDY 溢出。只保留合法（不与其他器件重叠、不超板框）且有改善的建议。退耦和晶振建议还会给出移动前后的距离。退耦建议是按顺序贪心生成的，同一组里的移动不会互相冲突；但不同问题之间的建议仍然可能抢同一个位置，`free-router diff` 和下一轮分析会暴露这种冲突。

## 迭代用法（agent 视角）

1. 读 `summary.md`，挑选采纳的建议和规则，写成 `moves.json` 或修改 `floorplan.json`。
2. 运行 `free-router analyze --moves moves.json`，离线验证，几秒内出结果。
3. 运行 `free-router diff`，查看指标与问题的增减，决定保留还是回退。
4. 满意后通过 EDA（例如 MCP 的 `pcb_flow_apply_placement` / `pcb_modify_component`）写回，再跑一次真实布线和分析。

## 在 MCP 中使用（easyeda-all-in-one-mcp）

MCP 提供两个工具，会自动找到已用 `pip install -e .` 安装的 free-router，或通过环境变量 `FREE_ROUTER_HOME` 指定的目录：

- `pcb_flow_analyze { workDir, refresh?, preroute?, moves?, compareTo?, top?, whatif? }`
  - 默认先从编辑器快照 `board.json`、`tracks.json` 和 `analyze.dsn` 再分析；`refresh: false` 复用 `work/` 下已有文件，不需要编辑器。
  - 返回 `summary.md` 内容和一段 JSON 摘要；报告写到 `<workDir>/work/analysis/<时间戳>/`。
  - 传 `moves` 只做离线试算，不写编辑器，也不会成为下一轮的对比基准。
  - `compareTo: "previous"` 附上与上一轮**真实板状态**的差异；如果一边已布线、一边未布线，只比较布局层面的指标和问题。
- `pcb_flow_apply_moves { workDir, moves }`：按位号把器件移到给定的 `{x, y, rot}`。会清空走线、过孔和铺铜（移动后原布线已失效），然后刷新 `board.json`。

典型一轮：`pcb_flow_analyze` → 挑建议 → `pcb_flow_analyze {moves}` 试算 → `pcb_flow_apply_moves` → `pcb_flow_autoroute` → `pcb_flow_analyze {compareTo: "previous"}`。

## 阈值

默认值见 `free_router/analyze.py` 中的 `DEFAULTS`。可以用 `--config cfg.json` 覆盖，也可以在 `floorplan.json` 里加 `"analysis": {...}`。常用项：

- `decap_max`：mil，默认 120
- `xtal_max`：mil，默认 250
- `rudy_thr` / `routed_thr`：拥塞热点阈值，默认都是 0.6
- `plane_factor`：平面层的走线容量，相对一个空闲层，默认 0.35
- `diff_skew_mm`：差分对长度差阈值，默认 1.0

## 已知局限（P1）

- what-if 用的是代理指标，不是真实布线。电源和地平面网络不计入线长与交叉，所以退耦移动的收益主要看移动前后的距离。
- 平面连接按「过孔或通孔落在该网络平面层上即视为连通」近似，不检查铺铜孤岛和热焊盘。
- 多点网络（如 CAN 总线）的差分长度差按整棵树计算，严重度已降权。
- 只读 EasyEDA Pro 的 pcb-flow 文件格式；KiCad 读取器留到后续。
