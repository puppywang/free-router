# 多点差分、回流路径与并联电阻布局

这里保留进入分支优化前的结果。H723 和 RC4 AIO 已继续完成 [CAN0、CAN2 分支布线和接入孔复核](file:///E:/HomeProject/free-router/docs/switched-trees.md)。

`free-router refine-bus` 读取 [route-link 的已验收输出](file:///E:/HomeProject/free-router/docs/reversible-link.md)。输入包括原始项目、上一轮结果、求解器和 DSN 预处理器。程序核对这些文件的哈希，固定已经通过的 USB 和晶振走线，重新选择总线路径、普通网络拆线范围及器件位置。结果写入新目录。

## 两块四层板的复测

| 指标 | RC4 AIO，59 网 | H723，58 网 |
| --- | ---: | ---: |
| 原尺寸 Freerouting 复跑，未连 / 违规 | 0 / 0 | 0 / 0 |
| SI 提示数 | 9 → 6 | 10 → 5 |
| 回流缺口数 | 10 → 8 | 13 → 9 |
| 差分线上未配对的过孔数 | 13 → 10 | 13 → 10 |
| 全板分层长度差指标，mm | 30.6 → 18.0 | 59.3 → 40.1 |
| CAN2 分层长度差指标，mm | 16.89 → 10.71 | 27.32 → 20.79 |
| CAN2 中段未耦合长度估算，mm | 44.14 → 42.35 | 73.63 → 67.50 |
| 全板平面线长，mm | 2615.41 → 2654.88 | 2122.15 → 2122.29 |
| 全板过孔数 | 217 → 223 | 190 → 192 |

[RC4 对比图](file:///E:/HomeProject/free-router/runs/multidrop-20261212/ranked-rc.html#CAN1_H) · [RC4 复核数据](file:///E:/HomeProject/free-router/runs/multidrop-20261212/review-ranked-rc.json) · [RC4 搜索记录](file:///E:/HomeProject/free-router/runs/multidrop-20261212/rc-ranked/report.json)

[H723 对比图](file:///E:/HomeProject/free-router/runs/multidrop-20261212/ranked-h.html#CAN2_H) · [H723 复核数据](file:///E:/HomeProject/free-router/runs/multidrop-20261212/review-ranked-h.json) · [H723 搜索记录](file:///E:/HomeProject/free-router/runs/multidrop-20261212/h-ranked/report.json)

分层长度差指标为各层正负两线总长差的绝对值之和除以二。多点网络计入所有支路，接收端间的真正时延还需结合器件、走线路径和叠层分析。H723 上一轮 CAN0_L 有一段约 1.124 mm 的完全重合直线。表格和验收在两侧都按相同网络、层、线宽和端点去重，保留原文件和重复清单。图中原板线段条数按原文件计数。SI 提示按问题及网络汇总，一条提示可以包含多个回流缺口。

## 搜索与淘汰

1. [双线寻路](file:///E:/HomeProject/free-router/free_router/transit.py)识别两个通孔连接器之间的对称触点。两端可直连，也可在元件面串接一颗驱动 IC 和保护器件。对齐两个连接器的错位引脚，以 45° 汇入两条平行线，分别对 IC 至保护器件和保护器件至连接器进行成对搜索。逐个检查焊盘顺序、同网捷径、层、线宽、间距和长度差。
2. [时钟搜索](file:///E:/HomeProject/free-router/free_router/clock_escape.py)优先试单层直达。需要穿过两种参考平面时，考虑电容两个焊盘的位置和换层空间。找不到可用方案时，允许调整邻近主控电源引脚的未锁定去耦电容。
3. [并联电阻搜索](file:///E:/HomeProject/free-router/free_router/tap_bank.py)识别差分一侧的两颗并联电阻，要求另一端只通往同时连接对侧信号的 IC。联合搜索方向、间距和位置，要求电阻组到总线和到 IC 两边的几何估算都缩短。失败后，在其余候选中优先少碰其他差分线、两端都靠近参考电容的位置。每轮支持一组，默认最多三组位置，最后回退到原位。
4. [多网拆线](file:///E:/HomeProject/free-router/free_router/reseed.py)按实际铜形和移动焊盘确定冲突网络。`paired` 同时释放被切断差分对的两条腿，普通网络保留仍能连接端点的子树。`whole` 释放整条冲突网络。其余铜线允许 Freerouting 继续调整。显式关闭过孔进焊盘及贴焊盘选项，避免复用过孔改变规则。
5. [回流复核](file:///E:/HomeProject/free-router/free_router/clock_access.py)在无平面捷径的铜连接图上，从电容每一端追到首个接入孔。时钟过孔到两个接入孔的直线距离、两条焊盘引线长度均按 150 mil 做几何筛选。若超限，只对独立的单焊盘、单过孔支路尝试移孔，保留共享电源树。末尾独立检查平面连通与孔距。
6. [候选排序](file:///E:/HomeProject/free-router/free_router/bus_job.py)要求 SI 提示数严格减少，不增加问题种类与网络组合。每对分别检查分层差、未配对过孔、中段未耦合长度和每条腿的回流缺口。任何一项上升就淘汰。首组通过的布局会跑完两种拆线策略，再按提示数、回流、配对、线长等指标择优。该搜索有预算上限。

RC4 的第一组布局选中 `paired`，`whole` 留有未连。H723 第一组 `whole` 的整板提示已经降到 5 条，但 CAN2_L 的回流缺口从 2 增至 3，程序自动重排并联电阻。第二组 `whole` 保留 2 处缺口并通过其他检查。两组 `paired` 都产生了新的 SI 问题。

## 关键路径和布局代价

- CAN1 沿 U4 → D10 → J2 → J1 全程走顶层，距起点的逐站最大长度差 0.017513 mm，发生在 D10。到两个连接器的差值都小于 0.000001 mm。PT_FCAND 在底层直连，两条腿各 32.062805 mm。两对均为零过孔，未耦合中段估算为零。USB 正反插和晶振保留上一轮铜线。
- [RC4 的 SWCLK](file:///E:/HomeProject/free-router/runs/multidrop-20261212/ranked-rc.html#SWCLK) 到最近回流电容焊盘的距离由 301.1 降至 75.2 mil。C10 移动 11.61 mm，电源焊盘至 U1.106 的距离由 615.2 降到 111.9 mil。其独立地孔在普通网络布完后再次调整，距时钟孔从 152.1 降至 139.4 mil。电源孔距时钟孔 110.0 mil。
- [H723 的 SWCLK](file:///E:/HomeProject/free-router/runs/multidrop-20261212/ranked-h.html#SWCLK) 沿用 C1，最近回流焊盘距离由 202.2 降至 98.2 mil。地孔和电源孔距离分别为 146.6、115.4 mil。图中虚线标示几何距离。
- [RC4 的 R17 和 R18](file:///E:/HomeProject/free-router/runs/multidrop-20261212/ranked-rc.html#CAN2_H) 分别移动 17.87 和 13.12 mm。[H723 的 R17 和 R18](file:///E:/HomeProject/free-router/runs/multidrop-20261212/ranked-h.html#CAN2_H) 分别移动 30.68 和 41.35 mm。沿用上一轮的 18 和 44 mm 上限。H723 改动较大，需要结合机械约束确认。
- 两板剩余提示全部位于 CAN0 和 CAN2。这两对的正负两线分别接 5 / 4 和 4 / 6 个引脚。当前能优化电阻位置和拆线范围，尚未联合求解这些不对称支树的全部主干、支线和回流。

## 复跑

在仓库根目录运行以下 PowerShell。已有验证使用了同一台机器上的原始 pcb_work 路径和同一份 JAR。输出目录必须为新路径。可用 `--bank-limit 0` 关闭电阻调整，`--max-move-mm` 收紧新增器件的平移上限，或重复 `--lock-ref` 冻结当前器件。

```powershell
$case='runs/xboard-20261212'
$jar='runs/usb3-hub-mini-live-20261211/verified-55-six/p4-lock-bottom-north/guided-layered.jar'
$prep='D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA='D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS='-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$out='runs/bus-'+(Get-Date -Format yyyyMMdd-HHmmss)
foreach ($name in 'rc-crystal','h-release') {
    python -B -m free_router refine-bus --routed "$case/$name" --router $jar --dsn-prep $prep --out "$out/$name"
    if ($LASTEXITCODE -ne 0) { throw "Routing failed for $name" }
    python -B -m bench.audit_bus --routed "$out/$name" --recheck $jar "$out/recheck-$name" --out "$out/$name.json" --view "$out/$name.html"
    if ($LASTEXITCODE -ne 0) { throw "Audit failed for $name" }
}
```

[独立复核程序](file:///E:/HomeProject/free-router/bench/audit_bus.py)从父版和原始布局重建变更，重算可调整的布线种子，读取 SES，重放去重和回流孔调整，逐段比对输出。指定 `--recheck` 时会启动新进程复查原尺寸板、机械孔放大模型和对应空板。两块板各有 6 个机械孔纳入放大模型，放大后各有 4 条与空板一致的孔距告警，新增 0 条。H723 底层 GND 在冻结模型中排除了 21 个独立铜区，保留主连通区。

本次结果仅在离线副本中生成。回流距离和 SI 指标属于几何估算。尚未在立创编辑器重新铺铜、执行原生 DRC 或完成电气仿真与实测。
