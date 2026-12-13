# 成对换层转角与回流孔联合搜索

在 55 × 55 mm 六层 VL822 上，`route-pairs` 从当前铜线识别换层转角，联合搜索两根信号线、两个信号孔和一个共用地孔。新步骤将原板 SSRX0 这组换层点的最远回流距离从 49.57 降到 38.36 mil。上行口电容偏移的布局从 59.05 降到 49.16 mil。全程保留原始平面开窗、规则和孔径。

[原板本步对比](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/view-vl822.html#corner) · [原板四步总览](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/overall-vl822.html#corner) · [上行口偏移](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/view-tight.html#corner) · [错位电容调整](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/overall-triple.html#placement-DP19) · [最新离线候选](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/route-vl822/)

打开对比图，点击「定位 DP17 换层转角」，切换「优化前」和「优化后」。实线为本版铜线，青色虚线显示另一版的转角走线和孔位。绿色或黄色虚线连接信号孔和它在本版最近的回流点。画面省略覆铜。

## 从空线、空孔重新求解

三组均使用包含既有器件布局、封装约束、叠层和原始地平面开窗的测试快照。[上一阶段](file:///E:/HomeProject/free-router/docs/return-corridor.md)已完成地孔重排、相邻差分线避让和直线段成对移孔。下表只比较本次新增的转角调整，距离单位为 mil。

| 受检布局 | SSRX0 此组 P / N 调整前 | 调整后 | SSRX0 四处最大值 | 全板 22 处最大值 | 每根缩短 | 复核 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| [原板](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/view-vl822.html#corner) | 30.12 / 49.57 | 25.35 / 38.36 | 40.50 | 49.02 | 0.00255 mm | [报告](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/review-vl822.json) |
| [三组电容错位](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/view-triple.html#corner) | 30.12 / 49.57 | 25.35 / 38.36 | 40.50 | 49.02 | 0.00255 mm | [报告](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/review-triple.json) |
| [上行口电容沿 Y 偏移 −24 mil](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/overall-tight.html#corner) | 34.08 / 59.05 | 24.42 / 49.16 | 49.16 | 49.16 | 0.45381 mm | [报告](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/review-tight.json) |

- 本步只调整每板的 15 段 SSRX0 走线和两个信号孔，地孔保持原位。每板 2 处回流距离缩短，20 处保持原值。以四步调整前为基准，三组布局各自的 22 处均缩短，原板全板最大值从 87.96 降至 49.02 mil，现位于 HSD0+。
- 原板与三组错位布局的 SSRX0 每根长 35.29013 mm，上行口偏移布局为 34.83887 mm。均含两次换层的 3.0068 mm 孔壁，P/N 差小于 0.000001 mm。19 对点对点差分线的最大长度差 0.001018 mm。DP20 的两组端点单独复核，最大长度差 0.896709 mm，工程限值 1.27 mm。
- 三组均完成 104 网。原板和上行口偏移布局未移件，三组错位布局自动调整六颗串联电容。三组过孔数依次为 191、191、190。所有原始导入、端点配准和铜体接触冻结检查均为 0 未连、0 违规，SI 几何提示为零。两种地平面网格均连通。五条串联通道与 1,137 条其他端点路径的读回结果不变。
- [第二次完整重建](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/review-repeat.json)与原板最终铜线逐字节相同。[禁用本步的对照重建](file:///E:/HomeProject/free-router/runs/vl822-corners-20261212/review-control.json)与上一版铜线逐字节相同。

## 搜索机制

[转角搜索器](file:///E:/HomeProject/free-router/free_router/return_corner.py)只处理本轮完整重建的点对点差分对。它从两个过孔的铜线端点向外走，识别一侧的平行绕行和另一侧的斜切转角，允许其中一根先斜出孔。出现分支、焊盘中心、其他过孔、圆弧或线宽变化就停止延伸。网络名、坐标和器件位号不参与形状判定。

1. 只选择两根线的同次换层。共用回流孔必须是本次生成、孤立、有唯一归属的缝合孔，两根信号线以外没有第三个受检换层点依赖它。锁定网络和受保护的预布铜不参与。
2. 按入线与出线方向建立局部坐标。两个信号孔使用相同位移，保持相对间距。位移上限取两倍差分线中心距和 24 mil 中的较小者。在现有地孔、周围网格、信号孔附近圆弧及垂直平分线上取样，核对焊环覆盖、板边、孔距和固定铜线间距，再按较远一侧回流距离排序。单独的[地孔偏移测试](file:///E:/HomeProject/free-router/tests/test_return_corner.py)会触发三个孔同时移动。
3. 同步压缩入线绕行、调整出线转角。若信号孔沿出线反向移动 u，绕行压缩 w，斜切延伸 m，则每根线的理论缩短量为 `2(√2−1)w + (2−√2)m − √2u`。沿入线方向的位移在两层抵消。只接受两根都缩短、每层长度改变量匹配、耦合和换层对称保持、所有受检回流点不退化的候选。
4. [整板调度](file:///E:/HomeProject/free-router/free_router/route_pairs.py)默认在直线段滑移后尝试本步。每次整板求解最多接受一组转角调整。[导出流程](file:///E:/HomeProject/free-router/free_router/pair_job.py)在冻结检查失败后回到上一份成功候选并重检。[独立审计](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)按实物坐标核对移动量、逐层线长、成对换层次序和完整回流距离，再逐阶段恢复原铜线并验证 SHA-256。

本步处理带平行绕行与出线斜切的局部转角，其他拓扑沿用前序求解结果。距离是信号换层点到地孔或接地通孔焊盘的几何距离。45 mil 是此前探索用的目标，项目地孔检查限值为 100 mil。偏移布局仍有 7 处超过 45 mil，另两种布局各 5 处。尚未实测阻抗、眼图或辐射。使用候选前仍需回到编辑器重铺铜和运行原生 DRC，并复核 U1.77 的 9 个散热孔工艺。

## 复跑原板

下列 PowerShell 命令在仓库根目录运行，依赖本机输入快照、检查器和 JDK。只需最新候选时可运行 final 对应的命令。其余两个样本可替换为[三组错位输入](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/input-triple/)或[上行口偏移输入](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/input-tight/)。

```powershell
$case = 'runs/return-corner-' + (Get-Date -Format yyyyMMdd-HHmmss)
$src = 'runs/vl822-joint-20261212/junctionverified-audit'
$fixture = 'runs/vl822-ground-20261212/input-104'
$base = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$jar = "$base/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$z = "$base/p4-3313-z.json"
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'

foreach ($stage in @('base','final')) {
    $flags = @()
    if ($stage -eq 'base') { $flags = @('--no-return-corners') }
    $out = "$case/route-$stage"
    python -B -m free_router route-pairs --work $fixture --reference-gap 9.35 --budget 120000 --relief-limit 5 --backtracks 0 --layer-z $z --check-clearance $jar $prep --supply-array 4 --via-size 18 8 @flags --out $out
    if ($LASTEXITCODE -ne 0) { throw 'Routing failed' }
    python -B -m bench.audit_pair_trial --source $src --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out "$case/review-$stage.json" --plane-cells 2 1
    if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
}
python -B -m bench.trial_view --routed "$case/route-final" --review "$case/review-final.json" --compare "$case/route-base" "$case/review-base.json" --out "$case/compare.html"
if ($LASTEXITCODE -ne 0) { throw 'View failed' }
```
