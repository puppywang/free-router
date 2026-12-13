# 共用连接器的两组差分线联合重布

四层 H723 和 RC4 AIO 在同一组错列通孔中都有两条总线要穿过。直通线对 PT_FCAND 走两列焊盘中间时，两腿短且等长，CAN2 的一根线却要绕过整排引脚，另一根只能大幅补长。现在 `route-link --clock --auto-refine` 会在分支阶段比较两种走法，直通线对改走外侧时让 CAN2 从焊盘之间直达目的端。原有器件位置保持不变。

## 同布局对照

两个对照页均可在原通道和联合重布间切换。初始只看底层，青色是 CAN2，橙色是 PT_FCAND。选择单对查看时会显示两层和逐端点差值。若已手动切换显示层，则保留用户设置。

| 读数 | [H723 对照](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/compare-h.html#ports) | [RC4 AIO 对照](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/compare-rc.html#ports) |
| --- | ---: | ---: |
| CAN2 连接器支路补长，mm | 14.389 → 8.395 | 11.323 → 5.325 |
| CAN2 中段未耦合估算，mm | 15.460 → 6.556 | 12.764 → 3.060 |
| CAN2 正腿至 J2 的平面路径，mm | 95.750 → 85.001 | 93.575 → 82.604 |
| PT_FCAND 每腿，mm | 32.063 → 37.214 | 32.063 → 37.214 |
| 两组四根线总铜长，mm | 296.737 → 285.541 | 257.703 → 246.063 |
| 两组合计缩短，mm | **11.196** | **11.640** |
| 六组成对端点最大接触点差，mm | 0.01798 → 0.01798 | 0.04101 → 0.04101 |
| 整板平面走线，mm | 2172.82 → 2141.05 | 2643.83 → 2648.03 |
| 整板过孔 | 199 → 198 | 214 → 219 |
| 原尺寸未连 / 违规 | 0 / 0 | 0 / 0 |
| 装配外形与孔距放大检查新增违规 | 0 | 0 |

两个版本的板框、器件、规则和布局 DSN 逐字节相同。原通道指上一版已完成三阶段布线的成品候选。两组线对的过孔位置、数量和其他固定信号铜线相同。普通网会重新布线，因此整板长度的变化还包括其他网络。中段未耦合按几何邻近关系估算，PT_FCAND 两版均为 0。六组成对端点为 CAN0 和 CAN2 各自从驱动器到保护器件、开关和连接器的三组路径，限值 0.127 mm，换层顺序逐对一致。本节使用平面铜长，不计过孔孔壁及器件内部传播时间。

## 算法与回退

1. [资格检查](file:///E:/HomeProject/free-router/free_router/port_corridor.py)从网表识别共用连接器的分支、直通总线和错列针脚。只允许释放上轮工具生成、与重新推导的原始铜线完全一致的无过孔无分支底层直通线对。USB、晶振、SWCLK、有分支的 CAN1 和其他继承信号继续锁定。
2. 在连接器间的净空内构造多组等间距转角，按两列孔的距离计算外侧入口和末端折返深度。调整远端出线斜切，避免整段调长线留在通孔焊盘里。直通线对经过完整路径、几何间距和等长检查后才可使用。
3. [成对入口与分支](file:///E:/HomeProject/free-router/free_router/tree_balance.py)在同一组信号孔上同时计算两腿的分叉和转角。H723 可以直接走斜线，RC4 自动识别另一列通孔并穿过其中的空隙。补长只作用于连接器独占的分支。
4. [联合比较](file:///E:/HomeProject/free-router/free_router/tree_layout.py)按同一布局求出中间和外侧两种完整差分方案。两者都可行时，外侧方案需要同时缩短两对总铜长和连接器支路补长，过孔数及任一对未耦合长度不能增加。保留预算内的原通道回退机会。随后对普通网分别尝试保留可用分段及整网拆线，按整板连通、SI、供电和 DRC 选择结果。
5. [对照检查](file:///E:/HomeProject/free-router/bench/compare_ports.py)重新载入同一上游铜线的两次分支求解并重放，检查输入、布线记录、固定铜线、器件位置和信号孔。对照页所列铜长由导出走线重新求和。另有[重命名、过孔、边界、非法释放与回退测试](file:///E:/HomeProject/free-router/tests/test_port_corridor.py)。

旧的独立 `refine-trees` 保留冻结行为，显式传入 `--port-exchange` 开启。自动流程默认开启，`--no-port-exchange` 可关闭。另一个实验开关 `refine-bus --reserve-ports` 会提前确定外侧位置，H723 能完成，RC4 该次选中的电阻排方向无法继续分支求解。自动流程将决定留到分支阶段。

## 代价与边界

- RC4 的 U5.4、U6.4 至 C22 的铜路分别从 19.81、6.54 变为 17.36、6.73 mm。选择器优先缩短较长的一路，因此多用 5 个过孔，整板总长增加 4.20 mm。相同器件位置的整网拆线候选只有 211 孔，但其较长一路为 23.60 mm。
- H723 的上述两路分别从 45.92、39.94 增至 47.67、41.70 mm。PCB 邻近与原理图邻近的电容筛选中，H723 有 4 项、RC4 有 5 项直线距离超出参考值。沿用[此前的供电距离检查](file:///E:/HomeProject/free-router/docs/switched-trees.md)。这些读数需要结合电路用途判断。
- 放大机械孔模型各有 4 项与同布局空板一致的孔距告警。实际钻孔间距最小值分别为 12.063、15.159 mil，项目阈值 11.8 mil。两板外形均为 95.00 × 65.02 mm，属于同系列硬件。本次支持同向、双列错排的通孔连接器及已识别的开关分支结构。其他朝向和任意多支路网络尚需扩展。
- 本次只生成离线候选。没有改写原始 PCB 或在线工程。投板前仍需编辑器重铺铜、原生 DRC、去耦与机械复核。尚未实测阻抗或时序。

## 审计产物

两块板从空板重新运行的三阶段中，分别核对了器件和焊盘、布局规则、布局 DSN、固定铜线、整板铜线、实际尺寸冻结 DSN，共 36 个文件与分阶段生成的对应结果逐字节相同。见[分阶段文件哈希](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/repeat.json)。

总线和分支阶段会对所有进入排名的候选重建 SES 走线，检查机械规则记录，重算评分和选择顺序。H723 原版和新版分别复核 2 和 3 个候选，RC4 分别复核 5 和 4 个。每个版本只将胜出方案作为整板结果。落选的失败记录只核对顺序、失败状态与完整验收文件是否矛盾。见[14 个候选的评分](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/rank-checks.json)、[总线复核](file:///E:/HomeProject/free-router/bench/audit_bus.py)与[分支复核](file:///E:/HomeProject/free-router/bench/audit_trees.py)。

| 板 | 完整流程 | 复核 | 同布局对照数据 | 实际尺寸锁定铜线 |
| --- | --- | --- | --- | --- |
| H723 | [58 网交互图](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/full-h.html#CAN2_H) | [重放与再导入](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/review-h-pipeline.json) | [数据](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/compare-h.json) | [DSN](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/h-pipeline/trees/layout-00-paired/physical/input.dsn) |
| RC4 AIO | [59 网交互图](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/full-rc.html#CAN2_H) | [重放与再导入](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/review-rc-pipeline.json) | [数据](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/compare-rc.json) | [DSN](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/rc-pipeline/trees/layout-01-paired/physical/input.dsn) |

## 六层 VL822 回归

对 55 × 55 mm 六层 VL822 的[原始布局](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/review-vl822.json)和[四种错位样本](file:///E:/HomeProject/free-router/docs/bridge-recovery.md)重新执行独立复核，使用此前保存的走线和冻结导入记录。五份结果均与原复核报告一致，104 网全通，SSRX0 两腿各有两个过孔，顶层到底层再回顶层。计入垂直孔壁后两腿长度差均小于 0.000001 mm，此值反映几何模型的数值误差。点对点最大长度差为 0.02774 mm，出现在叠加错位布局的 DP18。双端点分支 DP20 最大长度差为 0.89671 mm。详见[五组检查摘要](file:///E:/HomeProject/free-router/runs/tree-neck-20261212/vl822-checks.json)。

本轮新求解的是 H723 和 RC4 AIO。上述连接器策略用于平面直通总线与分支线对共用通道的情况。VL822 上的 SSRX0 沿用原有的 `route-pairs` 求解流程。

## 从仓库空板快照复跑

在仓库根目录运行以下 PowerShell，使用本机 JAR、JDK、DSN 预处理器和已保存的原通道对照。独立复核会校验上游输入及输出哈希。

```powershell
$base = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$jar = "$base/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$root = 'runs/port-check-' + (Get-Date -Format yyyyMMdd-HHmmss)
foreach ($k in @('h','rc')) {
    if ($k -eq 'h') {
        $work = 'bench/fixtures/h723'
        $source = 'runs/side-taps-20261212/h-pipeline/trees'
        $options = @('--max-move-mm','44','--layouts','2','--passes','14','--timeout','110')
    } else {
        $work = 'bench/fixtures/rc4'
        $source = 'runs/rc-cross-20261212/supply-pipeline/trees'
        $options = @('--max-move-mm','18','--layouts','3','--passes','20','--timeout','145')
    }
    $pipeline = "$root/$k-pipeline"
    python -B -m free_router route-link --clock --auto-refine --work $work --router $jar --dsn-prep $prep --drill 12 --hole-gap 11.8 --attempts 2 @options --out $pipeline
    if ($LASTEXITCODE -ne 0) { throw 'Routing failed' }
    python -B -m bench.audit_pipeline --routed $pipeline --recheck $jar "$root/recheck-$k" --out "$root/review-$k.json" --view "$root/full-$k.html"
    if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
    python -B -m bench.compare_ports --before $source --after "$pipeline/trees" --out "$root/compare-$k.json" --view "$root/compare-$k.html"
    if ($LASTEXITCODE -ne 0) { throw 'Comparison failed' }
}
```
