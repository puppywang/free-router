# 回流孔、差分线与换层位置联合优化

本文保留三步优化的基准结果。现在的默认流程还会[联合重算换层转角与回流孔](file:///E:/HomeProject/free-router/docs/return-corner.md)。复跑本页的四个版本时均禁用最后的转角调整。

55 × 55 mm 六层 VL822 的三种布局均从空线、空孔接通 104 网。原板最远回流距离从 88.0 降至 49.6 mil，22 处全部缩短。原板保持器件位置和 191 个过孔。两次完整重建的走线文件 SHA-256 相同。

[原板交互图](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/overall-vl822.html#returns) · [差分线避让](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/overall-vl822.html#corridor) · [成对移孔](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/overall-vl822.html#slides) · [SSRX0](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/overall-vl822.html#DP17) · [离线候选](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/route-vl822/) · [重复运行复核](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/review-repeat.json)

选择「优化前」或「优化后」可在相同视角查看两个版本。绿色或黄色虚线从信号过孔指向该版最近的接地点。青色线段是联动调整的相邻差分线，青色虚圈标出另一版信号孔的位置。图中省略覆铜。

## 实测几何变化

起点是各自已完成差分对交换和局部回流修正的整板结果。每行按同一个换层点比较。距离用信号过孔中心到最近的参考地过孔或接地通孔焊盘中心的直线距离，单位 mil。分母为 22 个需接地回流的受检换层点。

| 输入与交互图 | 地孔重排前 | 重排后 | 相邻差分线避让后 | 成对移孔后 | 全程缩短 | 平均值变化 | 复核 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| [原布局](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/overall-vl822.html#returns) | 88.0 | 69.1 | 53.4 | 49.6 | 22/22 | 49.76 → 34.98 | [报告](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/review-vl822.json) |
| [三组串联电容错位](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/overall-triple.html#placement-DP19) | 88.0 | 69.1 | 53.4 | 49.6 | 22/22 | 49.99 → 35.17 | [报告](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/review-triple.json) |
| [上行口两颗电容沿 Y 偏移 −24 mil](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/overall-tight.html#DP17) | 88.0 | 69.1 | 59.0 | 59.0 | 20/22 | 52.17 → 36.40 | [报告](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/review-tight.json) |

前三个阶段和成对移孔后的数值均为整板最大值，最远点会变化。三组错位布局自动移动六颗串联电容，另外两组不移件。三组过孔总数分别为 191、191、190。相对只重排地孔的结果，三组均改变 22 段线和 7 个孔位，其中 1 个为地孔，另 6 个为成对信号孔。

- 19 对点对点差分线换层对称，含孔壁的最大长度差为 0.001018 mm。SSRX0 两根线均为 35.29268 mm，各换层两次，孔壁合计 3.0068 mm。
- DP20 单独按两个端点组复核。表贴端差 0.219177 mm，通孔端差 0.896709 mm，项目限值 1.27 mm。两端的长度差和连接器内部两触点之间的板上走线长度均保持原值。
- 三种冻结导入检查分别覆盖原始导入、端点配准和铜体接触，均为 0 未连、0 违规。五条串联通道的长度差保持不变，1,137 条其他端点路径的读回结果保持不变，SI 几何提示为零。地平面在 1 mil 和 2 mil 网格下均连通。
- [输入与边界](file:///E:/HomeProject/free-router/docs/ground-routing.md)包括已有的布局、器件约束、层叠、平面边界和原始开窗。几何检查不涵盖实测眼图、回流阻抗或辐射。交付物为离线铜线候选。回到编辑器后仍需重铺铜、原生 DRC 和 U1.77 的九个散热孔工艺复核。

## 工具如何决定改线

1. [地孔重排](file:///E:/HomeProject/free-router/docs/return-balance.md)仅重分配本次生成、有唯一归属且不与其他同网铜线或焊盘相连的缝合孔。[固定信号的对照复跑](file:///E:/HomeProject/free-router/runs/vl822-corridor-20261212/control.json)与上版走线文件逐字节一致。
2. [差分线避让](file:///E:/HomeProject/free-router/free_router/return_corridor.py)按回流距离排序，从两个信号孔的垂直平分线和邻近圆弧采样。只有候选地孔位置被另一对差分线单独挡住时才尝试重布。搜索识别 3、5、7 段的匹配折线，按 0.5 mil 步进同步移动。检查两端固定、等量缩短、换层点不变、无新增同网接触、无耦合或长度差退化。每次整板重建至多接受一处此类避让。
3. [成对移孔](file:///E:/HomeProject/free-router/free_router/return_slide.py)从铜线图找出两层引线共线且方向相反的换层孔，取 P、N 两孔可接受位移的交集。单次限制为 24 mil。每组都要保证层序、孔间距、各端点长度不变，所有换层点的回流距离不增加。每轮最多检查 128 个候选，不重复修改同一段线。
4. [整板调度与回退](file:///E:/HomeProject/free-router/free_router/pair_job.py)在每个成功阶段留存独立候选。某一步的几何或冻结检查失败时，退回上一步重新检查。验证证据缺失或被篡改时停止导出。[独立审计](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)按相反顺序恢复铜线，检查各阶段 SHA-256、孔径、引线、换层顺序、端点长度、参考层和实测几何距离。[对比工具](file:///E:/HomeProject/free-router/bench/trial_view.py)逐步核对改动和距离，再合并为整板视图。

原板上，DP20 的 HSD0 双线挡住 DP19 所需地孔。工具同步移动底层两组折线 21 mil，HSD0 每根线缩短 0.441883 mm，DP19 的两个换层点从 69.06、53.98 mil 变为各 40.61 mil。随后 HSD0 的一组换层孔沿 X 移动 −8 mil，DP6 的两组孔分别沿对角线移动 (−2, −2) 与 (1, 1) mil。电容接地引线保持不动。可以单独对比[相邻差分线变化](file:///E:/HomeProject/free-router/runs/vl822-corridor-20261212/verified-vl822.html#corridor)和[六个信号孔变化](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/view-vl822.html#slides)。

## 剩余的 SSRX0 约束

工程 SI 检查使用 100 mil 的地孔距离限值。为寻找进一步优化的空间，[地孔位置筛查](file:///E:/HomeProject/free-router/bench/return_window.py)另用 45 mil 作为探索目标，固定信号线和信号孔，要求另一根线的回流距离不增加。在 1 mil 全局整数网格上逐点评估候选地孔。

| 布局 | 两个距离约束内的点 | 避开 SSRX0 铜线和孔的点 | 两层均容纳完整地孔焊环的点 |
| --- | ---: | ---: | ---: |
| [原板](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/window-vl822.json) | 2,371 | 175 | 0 |
| [三组错位](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/window-triple.json) | 2,371 | 175 | 0 |
| [上行口偏移](file:///E:/HomeProject/free-router/runs/vl822-slides-20261212/window-tight.json) | 2,826 | 284 | 0 |

这些候选点同时受 Inner1 和 Inner4 的原始平面开窗限制。SSRX0 末端一侧是直角换层，另一侧是斜向换层，现有共线滑移无法移动这一组孔。下一类候选需要同时重算两侧转角、信号孔和共用地孔，保留原始开窗。连续坐标下的最优值尚未查明。

## 复跑

从仓库根目录执行。默认只需运行最新阶段。以下四次独立求解用于生成含三个中间变化的对照图。需要本机的输入快照、冻结检查器和 JDK。替换输入时可选[三组错位](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/input-triple/)或[上行口偏移](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/input-tight/)。

```powershell
$case = 'runs/return-series-' + (Get-Date -Format yyyyMMdd-HHmmss)
$src = 'runs/vl822-joint-20261212/junctionverified-audit'
$fixture = 'runs/vl822-ground-20261212/input-104'
$base = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$jar = "$base/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$z = "$base/p4-3313-z.json"
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'

foreach ($stage in @('base','balance','corridor','final')) {
    $flags = @()
    if ($stage -eq 'base') { $flags = @('--no-balance-returns') }
    if ($stage -eq 'balance') { $flags = @('--no-return-corridors') }
    if ($stage -eq 'corridor') { $flags = @('--no-slide-pair-vias') }
    $out = "$case/route-$stage"
    python -B -m free_router route-pairs --work $fixture --reference-gap 9.35 --budget 120000 --relief-limit 5 --backtracks 0 --layer-z $z --check-clearance $jar $prep --supply-array 4 --via-size 18 8 --no-return-corners @flags --out $out
    if ($LASTEXITCODE -ne 0) { throw 'Routing failed' }
    python -B -m bench.audit_pair_trial --source $src --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out "$case/review-$stage.json" --plane-cells 2 1
    if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
}
python -B -m bench.trial_view --routed "$case/route-final" --review "$case/review-final.json" --compare "$case/route-base" "$case/review-base.json" --through "$case/route-balance" "$case/review-balance.json" --through "$case/route-corridor" "$case/review-corridor.json" --out "$case/overall.html"
if ($LASTEXITCODE -ne 0) { throw 'View failed' }
python -B -m bench.return_window --routed "$case/route-final" --review "$case/review-final.json" --cap 45 --out "$case/windows.json"
if ($LASTEXITCODE -ne 0) { throw 'Window review failed' }
```

`--through` 按时间顺序指定实际发生的中间阶段。如果某个阶段没有可接受的修改，省去该阶段的重复快照。已有走线或孔的输入不会进入这三个自动优化步骤。
