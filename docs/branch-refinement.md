# 多端点长度优化与物理检查

2026 年 12 月 12 日，VL822 的 PCB2_2 保持 55 × 55 mm、六层、129 个器件、200 个过孔。最后一次保存读回 1,442 段走线。立创原生 DRC 为零，独立铜连通图无未布通或悬空。20 对、21 组端点和 5 条串联发送通道通过既有路径预算，25 个回流检查点无缺失。仍有一个 HSD0 过孔位置告警。

## 本轮调整

| 项目 | [前一版](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/verified-audit/summary.json) | [本次保存版](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/branchverified-audit/summary.json) |
| --- | ---: | ---: |
| Freerouting 冻结导入的线距及孔距错误 | 225 | 0 |
| HSD1 分层长度差 | 1.23 mm | 0.85 mm |
| HSD1 含孔壁的端点差 | 0.03727 mm | 0.03559 mm |
| HSD0 分层长度差 | 0.96 mm | 0.74 mm |
| HSD0 到 USB5 表贴排的差 | 0.20004 mm | 0.25255 mm |
| HSD0 到 USB5 通孔排的差 | 0.99913 mm | 0.94662 mm |
| 全板分层长度差合计 | 5.0 mm | 4.4 mm |
| 非平面网络中只接一层的过孔 | 1 | 0 |

HSD0 以较大的端点差优先优化。两条接口支路保持 5.685 mm 和 1.479 mm。导出规则给平面总长差的上限是 0.254 mm，回读值 0.252548 mm，余量约 0.00145 mm。这里的余量只描述版图几何。独立脚本对镜像 USB 2.0 分支按换层次数及 1.27 mm 端点预算检查。表贴排的一腿经过独立过孔，另一腿借镀通孔引脚换层，位置配对仍不满足要求。

## 共用主干还能改善多少

固定 USB-C 两侧支路和换层序列时，若只在两条共用主干上改变线长，两排的有符号差与平面总长差会增加同一数值。用原板的端点差 +0.200037 mm、−0.999133 mm 和平面差 +0.200037 mm 计算，编辑器上限允许前者最多增加约 0.053963 mm。因此较差端点的绝对差值至少为 0.945170 mm。保存版为 0.946622 mm，这类调整最多还能改善约 0.001452 mm。

该下限忽略障碍物和坐标离散性，仅适用于上述共同变化。重新安排连接器扇出、支路或换层后需重新计算。[保存坐标验算](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/refinement-acceptance.json)和[两次重放的第二份报告](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/branch-checked/report.json)均记录了计算结果。

## 为什么保留一个告警

- [离线试验](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/rejected-crossing.json)采用了成对独立过孔，几何告警为零，但两条接口支路增长到 7.677 mm、6.195 mm，平面总长差也超出编辑器预算。此方案未写入立创。
- [一次编辑器试验](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/branchgroup-audit/drc.json)把较大的差值降到了 0.642 mm，但平面总长差为 0.558 mm，未保存。此后搜索加入了编辑器默认的平面总长约束。最终复核保留了原有规则。
- HSD1 通过小幅平移 3 个拐角和 3 个过孔完成分层调整。LED1 移去 7 段、合计 27.968 mm 的无端点环线，端到端路径仍为 37.662 mm。PW1 的一对供电孔共用同一段顶层供电线，其中一孔只接顶层。工具补了一段 30 mil 宽、45 mil 长的底层线。

## 在本地重放

在仓库根目录执行，需已有未随源码分发的快照、规则文件和路由器。输出路径应为新目录。下列命令只读快照，不打开编辑器。

```powershell
$case = 'runs/vl822-joint-20261212'
$six = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$jar = "$six/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$settings = @('--work', "$case/verified-audit", '--layer-z', "$six/p4-3313-z.json",
              '--channels', 'runs/vl822-tool-limit-20261212/channels.json',
              '--native-source', "$case/verified.source",
              '--phase', '--branches', '--prune-loops', '--complete-feeds',
              '--repair-clearance', "$case/freeze-verified")
python -B -m free_router refine @settings --readback-source "$case/branchverified.source" --out "$case/branch-check"
python -B -m free_router freeze --work "$case/branchverified-audit" --router $jar --dsn-prep $prep --body-contacts --out "$case/freeze-check"
python -B -m unittest discover -s tests
```

在别的板上，先对同一输入快照运行 `freeze --router ... --dsn-prep ...`，再将其输出目录交给 `--repair-clearance`。工具核对原始 DSN、物理报告和快照摘要。新候选尚未在编辑器中保存时省略 `--readback-source`。所有开关均为显式启用。`--lock-net` 可重复使用。按 `--pair` 选择目标限制差分搜索及间距修复，启用的去环和电源补线仍作用于全板可选网络。

| 开关 | 适用条件和边界 |
| --- | --- |
| `--phase` | 已耦合且换层序列对应的两端差分对。移动过孔和相邻弯折，在两层间转移走线长度。保持原间距、换层次数、回流和串联通道预算。 |
| `--branches` | 每腿连接同一源器件和接口上的一个表贴、一个通孔引脚。联合收紧主干转弯，枚举短距离过孔滑移，独立计算每腿的 3 条路径。要求端点最坏差值下降，接口支路不增长。读取默认差分规则，专用规则仍由立创最终检查。 |
| `--repair-clearance` | 只接收匹配的冻结物理报告。修复不足量至多 0.2 mil 的已知类型，差分线宽还原幅度至多 0.1 mil，普通控制线只允许局部平移拐角。检查每个控制网端点组合。 |
| `--prune-loops` | 普通两端信号的单点附着环。遇到焊盘、过孔或其他同网铜接触即保留。删除后核验端点长度和换层次序。每网每轮最多去除一组。 |
| `--complete-feeds` | 仅限同组标记的两个供电孔，有明确线宽及一侧共用的整宽直线，另一侧有一个已连接的孔。新增直线最长为线宽的 3 倍。 |
| `freeze --body-contacts` | 在原始导入和焊盘端点对齐之外，单独输出一份同网铜内接触诊断。辅助路径位于已有焊盘内切圆或线段铜内，仅用于分析，禁止导入设计。 |

## 验证证据与边界

[保存凭据](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/branchverified-receipt.json)与[整轮重放](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/branch-replay/report.json)的读回指纹一致。重放从第一阶段成果出发，走线坐标及线宽的最大绝对误差为 0.000045 mil，过孔误差为零。原始间距修复中未直接解决的 HSD0 与 LED1 冲突以及 HSD1 的间距问题分别由去环和换层优化处理。采用[保存后的立创 DRC](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/branchverified-audit/drc.json)、[独立分层结果](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/branchverified-audit/layered.json)和[最终冻结导入结果](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/freeze-branchverified/report.json)复核。

原始 DSN 在 Freerouting 中仍有 19 组未连、42 条线端及 20 个孔悬空诊断。同网铜内接触显式化后剩 GND、VCC_1V、VCC_3V3 共 3 组，线端诊断为 22 条，过孔悬空为 0。两个导入结果均保留，剩余差异的原因尚未查明。独立图对平面网络的处理与实际铺铜有差别。

[逐孔记录](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/freeze-branchverified/via-contacts.json)中，58 个钻孔投影与同网贴片焊盘铜相交，包括散热焊盘下的孔。该数值按孔去重，未结合阻焊开窗、塞孔和盖铜工艺判定装配性。实际阻抗、串扰、眼图及晶振起振余量仍需实测。
