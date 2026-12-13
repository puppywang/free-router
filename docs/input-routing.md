# 55 mm 六层 VL822 的 103 网自动重布

**原布局和偏移布局都自动接通了全部 103 条非地网络，207 组待连接点清零。** 此次保留 GND 的已有走线和参考层。三种 Freerouting 冻结检查均报告一组 GND 未连。原始工程与立创 EDA 云端板没有改动。本次结果用于离线回归，尚未完成生产签核。

| 输入 | 自主动作 | 文件 |
| --- | --- | --- |
| 原布局 | 调整布线顺序，器件未移动 | [走线](file:///E:/HomeProject/free-router/runs/vl822-input-20261212/route-linked/tracks.json) · [搜索记录](file:///E:/HomeProject/free-router/runs/vl822-input-20261212/route-linked/report.json) · [独立复核](file:///E:/HomeProject/free-router/runs/vl822-input-20261212/review-linked.json) |
| CTX9 和 CTX10 沿 Y 负方向偏移 12 mil | 三轮固定布局失败后，自动选中这两颗器件并沿 Y 正方向移动 8 mil。保留 4 mil 偏移 | [候选工程](file:///E:/HomeProject/free-router/runs/vl822-input-20261212/route-linked-shift/) · [独立复核](file:///E:/HomeProject/free-router/runs/vl822-input-20261212/review-linked-shift.json) |
| 原布局强制 18/8 mil 通孔 | 不提供更小孔径，仍生成完全相同的走线文件 | [复跑记录](file:///E:/HomeProject/free-router/runs/vl822-input-20261212/route-fixed/report.json) · [独立复核](file:///E:/HomeProject/free-router/runs/vl822-input-20261212/audit-fixed.json) |

## 试验边界

[删线清单](file:///E:/HomeProject/free-router/runs/vl822-input-20261212/input-103/withheld.json)记录了 1,356 段线、111 个过孔、106 条预布线、39 个预布孔和 DSN 中 1,665 条重复布线记录的移除。保留封装、布局、板框、层叠、电容归属、设计规则、地网及原有平面开窗。保留的地网可在回流与间距约束下局部移孔、补孔。

基准使用两项显式线宽授权。第一项沿用[102 网基线](file:///E:/HomeProject/free-router/docs/rail-routing.md)中 12 个 IC 引脚到首孔的 7 mil 出线规则。第二项仅保留 USB-C 四个电源触点的引脚名和 10 或 20 mil 线宽。没有保留搭配关系、出线方向、路径和孔位。未授权时不会自动缩窄主干以通过密脚。此版本的输入电源识别要求两枚表贴触点、两枚通孔触点、可用内层和多组同面去耦负载。

## 框架改动和失败复盘

1. [电源入口寻路](file:///E:/HomeProject/free-router/free_router/input_routes.py)按几何距离配对表贴与通孔触点，先在非平面内层汇接。两个 10 mil 表层桥各约 1.23 mm，两个 20 mil 通孔出口各 0.5842 mm，其余均为 30 mil。逐组建立同面局部连接，尝试不同接入点。若出现同网非局部搭接、孔压焊盘或意外换层则回滚尝试。5 V 网覆盖 29 个焊盘、13 个过孔和 406 条端点路径。
2. [镜像差分寻路](file:///E:/HomeProject/free-router/free_router/branch_route.py)增加从通孔出发、在背面绕行的选择，并在短支路加入 45 度折线。搜索同时给顶层、底层、总长度和局部支路的失配计分。原先 144 个候选都因分层长度差被拒绝。新方案的 DP20 使用默认 18/8 mil 孔，通孔端差由上轮的 1.0730 mm 降至 0.8967 mm，表贴端差从 0.2175 mm 变为 0.2192 mm。
3. [端口供电](file:///E:/HomeProject/free-router/free_router/feed_routes.py)在镜像差分寻路前预留开关输出与同侧电容的短路径。第 4 口曾需要 3 个孔，恢复到原有的 2 孔限制内。随后先接输入去耦，再布输出。构建 3.3 V 树时，[普通信号寻路](file:///E:/HomeProject/free-router/free_router/signal_maze.py)临时预留 IC 到上拉电阻的同面路径，解决 3.3 V 走线挡住信号出口的问题。所有占位都会释放。
4. [布局重试](file:///E:/HomeProject/free-router/free_router/layout_relief.py)追加一类证据。若前一对差分在交叉搜索中碰到上游铜线，后一对又同时被这两者阻挡，就将该上游通道加入候选。偏移测试中 DP14 受 DP16 和 DP19 阻挡。工具因此选择 DP18/DP19 间的 CTX9 和 CTX10，同时只保留有效的 DP8 延后策略。没有读取原位置来还原偏移。
5. [供电路径改善](file:///E:/HomeProject/free-router/free_router/rail_routes.py)用现有过孔给 5 V 树增加一条 19.33 mm 的 Inner3 连接。与[补线前同轮候选](file:///E:/HomeProject/free-router/runs/vl822-input-20261212/audit-bias.json)相比，CBP2.1 到 CPSW2.1 从 129.57 降至 27.12 mm。406 条路径中 80 条缩短，326 条不变。总线长由 219.83 增至 239.16 mm。补线前后均使用 13 枚孔。

## 独立读盘结果

[复核程序](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)重新读取导出的铜线，核对每个触点的宽度授权、每条非差分路径和三种冻结检查。偏移组使用移动后的封装和 DSN。

| 指标 | 两种布局 |
| --- | --- |
| 显式非地铜连通 | 103 网均连通，20 对差分和 63 条非差分网。复核 1,137 条非差分端点路径 |
| 几何 | 1,359 段线、191 个通孔，全部 18/8 mil。新增或移动的 108 处钻孔与其他钻孔最小间距 16.18 mil |
| SSRX0 / DP17 | 两侧各两孔，计入实际层间距离各 36.72060 mm。自动移开一枚地孔 2 mil |
| 差分 | 19 对点到点最大差 0.02356 mm，5 路跨串联器件 TX 最大差 0.00102 mm。镜像 DP20 分层失配 0.56 mm，两个端点差均小于 1.27 mm |
| 参考层与回流 | 22 条回流记录无缺失，模型内未耦合中段为 0，差分线到无关非地过孔最小间距 9.399 mil |
| 电源 | 1 V 入口 60 mil、4 枚并联过孔。1 V 和 3.3 V 去耦路径最大分别为 4.904 和 5.857 mm |
| Freerouting 冻结导入 | 线距与孔距违规均为 0。原始与登记接触模式分别提示 7 和 4 个悬空线端。按铜体接触重建后悬端为 0。三种模式均只报 GND 一组未连 |

原布局和强制孔径复跑的走线文件 SHA-256 均为 `d22a247df8791f424c84a9df628fc8862669df54f2d55150d3ca311dff196eef`。

## 尚待验证

- [平面模型](file:///E:/HomeProject/free-router/free_router/plane_access.py)检查 93 组显式地网铜，全部有通孔或地孔接入。保留 Inner1 和 Inner4 各 114 个 DSN 开窗，按现有异网铜避让。1 mil 和 2 mil 两种四邻接网格中，87 枚地孔和 22 枚接地通孔焊盘的中心在两层都落入最大连通区。仍有少量不含这些接点的孤立网格。模型使用实心焊盘，未包含钻孔内腔、热焊盘和编辑器实际重铺结果。Freerouting 的 GND 告警原因尚未查明。
- 25 处贴片焊盘与钻孔重叠均在地网。候选未送入立创 EDA 重铺、运行原生 DRC 或保存。仍需检查地网、加工规则、阻抗、载流、压降和实物信号质量。
- 补线和路径长度只用于几何筛选。相对原保存板，PW2.4 到 USB5.B9 从 71.63 增至 80.72 mm。CPSW4.1 到 PSW4.6 从 37.04 降至 25.74 mm，仍有两次换层，值得优先优化电容位置。原保存板 CBP2.1 到 CPSW2.1 是 23.12 mm。

## 复现

在仓库根目录使用 PowerShell。测试输入和输出均独立建目录。

```powershell
$src = 'runs/vl822-joint-20261212/junctionverified-audit'
$base = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$z = "$base/p4-3313-z.json"
$jar = "$base/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$case = 'runs/input-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
foreach ($name in 'original','shift','fixed') {
    $offset = @()
    $size = @()
    if ($name -eq 'shift') { $offset = @('--shift-components','0','-12','CTX9','CTX10') }
    if ($name -eq 'fixed') { $size = @('--via-size','18','8') }
    $inputDir = "$case/input-$name"
    $out = "$case/route-$name"
    python -B -m bench.withhold_pairs --work $src --out $inputDir --strip-route-hints --all-routable --preserve-pin-widths --preserve-connector-widths @offset
    if ($LASTEXITCODE -ne 0) { throw 'Fixture failed' }
    python -B -m free_router route-pairs --work $inputDir --reference-gap 9.35 --budget 120000 --relief-limit 5 --backtracks 0 --layer-z $z --check-clearance $jar $prep --supply-array 4 @size --out $out
    if ($LASTEXITCODE -ne 0) { throw 'Routing failed' }
    python -B -m bench.audit_pair_trial --source $src --fixture $inputDir --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out "$case/review-$name.json" --plane-cells 2 1
    if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
}
```

本机运行 `python -B -m unittest discover -s tests`，397 项测试通过。[输入配电与平面回归](file:///E:/HomeProject/free-router/tests/test_input_routes.py)含合成板、受保护网络、非法缩线、平面分割以及本机保存的两套布局回放。缺少本地试验数据时跳过对应回放。
